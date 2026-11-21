# Файл: engine/core/duckdb_sandbox.py
# -*- coding: utf-8 -*-
"""
Миксин песочницы DuckDB (DuckDBSandboxMixin):
- Выполнение промежуточных узлов графа (стейджингов, CTE и таблиц) в in-memory DuckDB
  с мемоизацией полных состояний (_exec_cache).
- Группировка выполнения CTE по таблице-владельцу (owner_table), дедупликация TEMP TABLE
  в рамках одного прогона и переиспользование уже распарсенных AST в run_automatic_query_audit.
- Потабличная валидация CREATE TABLE / INSERT INTO внутри основного прогона без повторного открытия БД.
- Быстрый подсчёт строк через LIMIT (MAX_PREVIEW_ROWS + 1) без лишнего SELECT COUNT(*).
"""

import copy
import sys
from typing import Any, Dict, List, Optional, Set, Tuple
import sqlglot
from sqlglot import exp

from engine.core.ast_mutator import ensure_engine_format_ast_cached
from engine.core.dialect_adapter import (
    diagnose_duckdb_execution_error,
    to_duckdb_sql,
)
from engine.analysis.query_linter import run_automatic_query_audit
from engine.core.script_parser import get_full_table_name

try:
    import duckdb
    HAS_DUCKDB = True
    DUCKDB_ERRORS: Tuple[Any, ...] = (duckdb.Error, RuntimeError, ValueError, sqlglot.errors.SqlglotError)
except ImportError:
    HAS_DUCKDB = False
    DUCKDB_ERRORS = (RuntimeError, ValueError, sqlglot.errors.SqlglotError)

MAX_PREVIEW_ROWS = 100

_GLOBAL_EXEC_CACHE: Dict[Tuple[Any, ...], Tuple[Dict[str, Any], Dict[str, Any]]] = {}


def _close_duck_quietly(con: Any) -> None:
    if con is None:
        return
    try:
        con.close()
    except DUCKDB_ERRORS as close_ex:
        sys.stderr.write(f"[DuckDBSandbox] Не удалось закрыть соединение DuckDB: {close_ex}\n")


def _to_duckdb_sql_without_with(ast_node: exp.Expression, dialect: str) -> str:
    """Транспилирует тело запроса в DuckDB SQL, временно отсоединяя секцию WITH без copy() всех CTE."""
    old_w1 = ast_node.args.get("with_")
    old_w2 = ast_node.args.get("with")
    if old_w1 is None and old_w2 is None:
        return to_duckdb_sql(ast_node, dialect)
    try:
        ast_node.set("with_", None)
        ast_node.set("with", None)
        return to_duckdb_sql(ast_node, dialect)
    finally:
        if old_w1 is not None:
            ast_node.set("with_", old_w1)
        if old_w2 is not None:
            ast_node.set("with", old_w2)


class DuckDBSandboxMixin:
    def _make_exec_cache_key(
        self,
        nodes: Dict[str, Dict[str, Any]],
        q_map: Dict[str, str],
        apply_staging_filters: bool,
    ) -> Tuple[Any, ...]:
        ensure_engine_format_ast_cached(self)
        return (
            self.dialect,
            apply_staging_filters,
            tuple(sorted(q_map.items())),
            tuple(sorted(self.staging_ddl.items())),
            tuple((k, tuple(v)) for k, v in sorted(self.staging_inserts.items())),
            tuple((k, tuple(v)) for k, v in sorted(self.staging_filters.items())) if apply_staging_filters else (),
            tuple(sorted(self.disabled_preds)) if apply_staging_filters else (),
            tuple(sorted(nodes.keys())),
        )

    @staticmethod
    def _get_top_level_selects(ast_node: Optional[exp.Expression]) -> List[exp.Select]:
        """Возвращает верхнеуровневые SELECT внутри переданного узла (включая ветки UNION), не заходя внутрь CTE и подзапросов."""
        if ast_node is None:
            return []
        if isinstance(ast_node, exp.Select):
            return [ast_node]
        if isinstance(ast_node, exp.Subquery):
            return DuckDBSandboxMixin._get_top_level_selects(ast_node.this)
        if isinstance(ast_node, exp.Union):
            return (
                DuckDBSandboxMixin._get_top_level_selects(ast_node.left)
                + DuckDBSandboxMixin._get_top_level_selects(ast_node.right)
            )
        found: List[exp.Select] = []
        for s in ast_node.find_all(exp.Select):
            cte_anc = s.find_ancestor(exp.CTE)
            if cte_anc is not None and cte_anc not in (ast_node, getattr(ast_node, "parent", None)):
                if not (isinstance(ast_node, exp.Expression) and ast_node.find_ancestor(exp.CTE) is cte_anc):
                    continue
            sub_anc = s.find_ancestor(exp.Subquery)
            if sub_anc is not None and sub_anc is not ast_node:
                continue
            found.append(s)
        return found

    @classmethod
    def _owner_grouped_topological_order(
        cls,
        nodes: Dict[str, Dict[str, Any]],
        edges: List[Dict[str, str]],
    ) -> List[Dict[str, Any]]:
        base_order = cls._topological_node_order(nodes, edges)
        staging_nodes = [n for n in base_order if n["node_type"] == "staging"]
        ctes_by_owner: Dict[str, List[Dict[str, Any]]] = {}
        owner_table_nodes: List[Dict[str, Any]] = []

        for n in base_order:
            ntype = n["node_type"]
            if ntype == "staging":
                continue
            owner = n["owner_table"]
            if ntype == "cte":
                ctes_by_owner.setdefault(owner, []).append(n)
            else:
                owner_table_nodes.append(n)

        grouped: List[Dict[str, Any]] = list(staging_nodes)
        seen_owners: Set[str] = set()
        for t_node in owner_table_nodes:
            owner = t_node["owner_table"]
            seen_owners.add(owner)
            grouped.extend(ctes_by_owner.get(owner, []))
            grouped.append(t_node)

        for owner, rem_ctes in ctes_by_owner.items():
            if owner not in seen_owners:
                grouped.extend(rem_ctes)
        return grouped

    def _expand_star_projections_in_queries(self, only_node_id: Optional[str] = None) -> None:
        if not HAS_DUCKDB or not self.queries:
            return

        con = None
        expand_warnings: List[str] = []
        try:
            nodes, edges = self._build_nodes_and_edges(self.queries)
            con = duckdb.connect(":memory:")

            for tn in set(self.staging_ddl.keys()) | set(nodes.keys()):
                if "." in tn and "::cte::" not in tn:
                    con.execute(f"CREATE SCHEMA IF NOT EXISTS {tn.split('.')[0]}")

            for tbl_k, ddl in self.staging_ddl.items():
                try:
                    con.execute(to_duckdb_sql(ddl, self.dialect))
                except DUCKDB_ERRORS as ex:
                    expand_warnings.append(f"DDL '{tbl_k}': {ex}")

            for tbl_k, ins_list in self.staging_inserts.items():
                for ins in ins_list:
                    try:
                        con.execute(to_duckdb_sql(ins, self.dialect))
                    except DUCKDB_ERRORS as ex:
                        expand_warnings.append(f"INSERT '{tbl_k}': {ex}")

            self._ensure_missing_staging_tables(con, nodes, self.queries, self.staging_ddl, self.dialect)

            table_cols_cache: Dict[str, List[str]] = {}
            active_temp_cte_sql: Dict[str, str] = {}

            def _cache_table_cols(tbl_key: str) -> None:
                try:
                    rel = con.execute(f"SELECT * FROM {tbl_key} LIMIT 0")
                    cols_found = [d[0].lower() for d in rel.description]
                    if cols_found:
                        k_low = tbl_key.lower()
                        table_cols_cache[k_low] = cols_found
                        table_cols_cache[k_low.split(".")[-1]] = cols_found
                except DUCKDB_ERRORS:
                    n_meta = nodes.get(tbl_key) or nodes.get(tbl_key.lower())
                    if n_meta and n_meta.get("output_columns"):
                        cols_found = [
                            c["column"].lower()
                            for c in n_meta["output_columns"]
                            if c.get("column") and c["column"] != "*"
                        ]
                        if cols_found:
                            k_low = tbl_key.lower()
                            table_cols_cache[k_low] = cols_found
                            table_cols_cache[k_low.split(".")[-1]] = cols_found

            for stg_id, stg_n in nodes.items():
                if stg_n["node_type"] == "staging":
                    _cache_table_cols(stg_id)

            def _lookup_cols(t_name: str, local_cte_cols: Dict[str, List[str]], owner_low: str) -> List[str]:
                t_low = (t_name or "").lower()
                t_short = t_low.split(".")[-1]
                found = (
                    local_cte_cols.get(t_low)
                    or local_cte_cols.get(t_short)
                    or table_cols_cache.get(t_low)
                    or table_cols_cache.get(t_short)
                )
                if found:
                    return found
                for cand_id in (f"{owner_low}::cte::{t_short}", t_low, t_short):
                    n_meta = nodes.get(cand_id)
                    if n_meta and n_meta.get("output_columns"):
                        cols_meta = [
                            c["column"].lower()
                            for c in n_meta["output_columns"]
                            if c.get("column") and c["column"] != "*"
                        ]
                        if cols_meta:
                            return cols_meta
                return []

            def _extract_source_columns_for_from_or_join(
                src_expr: exp.Expression, local_cte_cols: Dict[str, List[str]], owner_low: str
            ) -> Tuple[str, List[str]]:
                alias_obj = src_expr.args.get("alias")
                explicit_alias_cols: List[str] = []
                if isinstance(alias_obj, exp.TableAlias):
                    for c_id in alias_obj.columns or []:
                        c_name = c_id.name if hasattr(c_id, "name") else str(c_id)
                        if c_name:
                            explicit_alias_cols.append(c_name.lower())

                al_name = (src_expr.alias_or_name or "").strip()

                if explicit_alias_cols:
                    return al_name, explicit_alias_cols

                if isinstance(src_expr, exp.Table):
                    t_name = src_expr.name
                    if src_expr.db:
                        t_name = f"{src_expr.db}.{t_name}"
                    return (al_name or src_expr.name), _lookup_cols(t_name, local_cte_cols, owner_low)

                try:
                    sub_sql = to_duckdb_sql(
                        src_expr.this if isinstance(src_expr, exp.Subquery) else src_expr, self.dialect
                    )
                    rel = con.execute(f"SELECT * FROM ({sub_sql}) AS __sub_q LIMIT 0")
                    return al_name, [d[0].lower() for d in rel.description]
                except DUCKDB_ERRORS as ex:
                    expand_warnings.append(f"Подзапрос '{al_name or 'sub'}': {ex}")
                    return al_name, []

            def _expand_select_node(
                sel: exp.Select, local_cte_cols: Dict[str, List[str]], owner_low: str
            ) -> bool:
                sources_in_order: List[Tuple[str, List[str]]] = []
                from_clause = sel.args.get("from_") or sel.args.get("from")
                if from_clause and from_clause.this is not None:
                    sources_in_order.append(
                        _extract_source_columns_for_from_or_join(from_clause.this, local_cte_cols, owner_low)
                    )
                for jn in sel.args.get("joins") or []:
                    if jn.this is not None:
                        sources_in_order.append(
                            _extract_source_columns_for_from_or_join(jn.this, local_cte_cols, owner_low)
                        )

                if not sources_in_order:
                    return False

                sources_by_alias_low: Dict[str, Tuple[str, List[str]]] = {
                    al.lower(): (al, cols) for al, cols in sources_in_order if al
                }
                new_projs: List[exp.Expression] = []
                changed = False

                for p in sel.expressions:
                    if isinstance(p, exp.Star):
                        expanded: List[exp.Expression] = []
                        for al, cols in sources_in_order:
                            for c_n in cols:
                                expanded.append(exp.column(c_n, table=al or None))
                        if expanded:
                            new_projs.extend(expanded)
                            changed = True
                        else:
                            new_projs.append(p)
                    elif isinstance(p, exp.Column) and isinstance(p.this, exp.Star):
                        al_raw = (p.table or "").lower()
                        orig_al, cols = sources_by_alias_low.get(al_raw, (p.table or "", []))
                        if cols:
                            for c_n in cols:
                                new_projs.append(exp.column(c_n, table=orig_al or None))
                            changed = True
                        else:
                            new_projs.append(p)
                    else:
                        new_projs.append(p)

                if changed:
                    sel.set("expressions", new_projs)
                return changed

            target_low = only_node_id.strip().lower() if only_node_id else None

            for n in self._topological_node_order(nodes, edges):
                if n["node_type"] != "table":
                    continue
                owner = n["owner_table"]
                owner_low = owner.lower()
                root_ast = sqlglot.parse_one(self.queries[owner], read=self.dialect)
                local_cte_cols: Dict[str, List[str]] = {}
                ast_modified = False
                all_ctes_ok = True

                for cte in root_ast.find_all(exp.CTE):
                    c_name = cte.alias_or_name.lower()
                    cte_full_id = f"{owner_low}::cte::{c_name}"
                    if target_low in (None, cte_full_id):
                        for c_sel in self._get_top_level_selects(cte.this):
                            if _expand_select_node(c_sel, local_cte_cols, owner_low):
                                ast_modified = True
                    try:
                        c_duck_sql = to_duckdb_sql(cte.this, self.dialect)
                        if active_temp_cte_sql.get(c_name) != c_duck_sql:
                            con.execute(f"CREATE OR REPLACE TEMP TABLE {c_name} AS {c_duck_sql}")
                            active_temp_cte_sql[c_name] = c_duck_sql
                        rel = con.execute(f"SELECT * FROM {c_name} LIMIT 0")
                        local_cte_cols[c_name] = [d[0].lower() for d in rel.description]
                    except DUCKDB_ERRORS as ex:
                        all_ctes_ok = False
                        expand_warnings.append(f"CTE '{c_name}': {ex}")

                if target_low in (None, owner_low):
                    for m_sel in self._get_top_level_selects(root_ast):
                        if _expand_select_node(m_sel, local_cte_cols, owner_low):
                            ast_modified = True

                try:
                    if all_ctes_ok and not n.get("is_recursive"):
                        d_body_sql = _to_duckdb_sql_without_with(root_ast, self.dialect)
                        con.execute(f"CREATE OR REPLACE TABLE {owner} AS {d_body_sql}")
                    else:
                        con.execute(f"CREATE OR REPLACE TABLE {owner} AS {to_duckdb_sql(root_ast, self.dialect)}")
                    _cache_table_cols(owner)
                except DUCKDB_ERRORS as ex:
                    expand_warnings.append(f"Таблица '{owner}': {ex}")

                if ast_modified:
                    from engine.formatter import CustomSqlFormatter
                    self._normalize_comma_joins(root_ast)
                    self.queries[owner] = CustomSqlFormatter(
                        dialect=self.dialect, config=self.fmt_config
                    ).format_statement(root_ast)
                    _GLOBAL_EXEC_CACHE.clear()
                    if hasattr(self, "_exec_cache"):
                        self._exec_cache.clear()
        finally:
            _close_duck_quietly(con)

        if expand_warnings and not self.last_action_log:
            self.last_action_log = f"⚠️ Замечания при развороте *: {expand_warnings[0]}"

    def expand_star_projections(self, target_node_id: Optional[str] = None) -> Dict[str, Any]:
        snap = self._take_snapshot()
        before_q = dict(self.queries)
        self._expand_star_projections_in_queries(only_node_id=target_node_id)
        label = f"в узле '{target_node_id}'" if target_node_id else "во всех узлах"
        if self.queries != before_q:
            self._record_graph_action(f"🌟 Развёрнут SELECT * в список колонок ({label})", snap)
            self.last_action_log = f"🌟 Звёздочка SELECT * развёрнута в явный список полей ({label})."
        else:
            self.last_action_log = (
                f"⚠️ Не удалось определить список колонок для разворота * ({label}). "
                f"Проверьте, что входные таблицы существуют."
            )
        return self.build_graph_state()

    def _validate_queries_or_rollback(self, target_node_id: str, old_queries: Dict[str, str]) -> None:
        if not HAS_DUCKDB:
            return
        nodes, edges = self._build_nodes_and_edges(self.queries)
        exec_res = self._execute_in_duckdb(nodes, edges, self.queries)
        node_exec = exec_res.get(target_node_id) or {}
        err = node_exec.get("error")
        if err and not node_exec.get("unsupported_sandbox"):
            self.queries = old_queries
            state_ok = self.build_graph_state()
            avail = [c["expr"] for c in (state_ok["nodes"].get(target_node_id, {}).get("available_columns") or [])]
            avail_hint = f"\nДоступные поля в этом узле: {', '.join(avail)}" if avail else ""
            raise ValueError(f"Ошибка валидации SQL в узле '{target_node_id}':\n{err}{avail_hint}")

    @staticmethod
    def _topological_node_order(
        nodes: Dict[str, Dict[str, Any]], edges: List[Dict[str, str]]
    ) -> List[Dict[str, Any]]:
        in_deg = {k: 0 for k in nodes}
        adj: Dict[str, List[str]] = {k: [] for k in nodes}
        for e in edges:
            u, v = e["from"], e["to"]
            if u in nodes and v in nodes and u != v:
                adj[u].append(v)
                in_deg[v] += 1
        q = [k for k, d in in_deg.items() if d == 0]
        ordered: List[Dict[str, Any]] = []
        visited: set = set()
        while q:
            curr = q.pop(0)
            if curr in visited:
                continue
            visited.add(curr)
            ordered.append(nodes[curr])
            for nxt in adj[curr]:
                in_deg[nxt] -= 1
                if in_deg[nxt] <= 0 and nxt not in visited:
                    q.append(nxt)
        for k, n in nodes.items():
            if k not in visited:
                ordered.append(n)
        return ordered

    @staticmethod
    def _ensure_missing_staging_tables(
        con: Any,
        nodes: Dict[str, Dict[str, Any]],
        q_map: Dict[str, str],
        staging_ddl: Dict[str, str],
        dialect: str,
        parsed_owners: Optional[Dict[str, exp.Expression]] = None,
    ) -> None:
        missing_stg = {
            nid for nid, ninfo in nodes.items()
            if ninfo["node_type"] == "staging" and nid not in staging_ddl
        }
        if not missing_stg:
            return

        cols_by_tbl: Dict[str, List[str]] = {t: [] for t in missing_stg}

        for owner_k, raw_sql in q_map.items():
            ast = (parsed_owners or {}).get(owner_k)
            if ast is None:
                try:
                    ast = sqlglot.parse_one(raw_sql, read=dialect)
                except sqlglot.errors.SqlglotError:
                    continue

            for sub_sel in ast.find_all(exp.Select):
                local_aliases: Dict[str, str] = {}
                fc = sub_sel.args.get("from_") or sub_sel.args.get("from")
                fc_t = fc.this.this if (fc and isinstance(fc.this, exp.Final)) else (fc.this if fc else None)
                if isinstance(fc_t, exp.Table) and fc_t.name:
                    tn = get_full_table_name(fc_t)
                    local_aliases[(fc_t.alias or fc_t.name).lower()] = tn
                for jn in sub_sel.args.get("joins") or []:
                    jn_t = jn.this.this if isinstance(jn.this, exp.Final) else jn.this
                    if isinstance(jn_t, exp.Table) and jn_t.name:
                        tn = get_full_table_name(jn_t)
                        local_aliases[(jn_t.alias or jn_t.name).lower()] = tn

                for node in sub_sel.walk(
                    bfs=False,
                    prune=lambda n: n is not sub_sel and isinstance(n, (exp.Select, exp.Subquery)),
                ):
                    if isinstance(node, exp.Column) and node.name:
                        c_name = node.name.lower()
                        t_al = (node.table or "").lower()
                        target_t = None
                        if t_al and t_al in local_aliases:
                            target_t = local_aliases[t_al]
                        elif not t_al and len(local_aliases) == 1:
                            target_t = next(iter(local_aliases.values()))
                        if target_t in cols_by_tbl and c_name not in cols_by_tbl[target_t]:
                            cols_by_tbl[target_t].append(c_name)

        def _guess_duck_type(col_n: str) -> str:
            if col_n.startswith(("is_", "has_", "can_")) or col_n.endswith("_flag"):
                return "BOOLEAN"
            if col_n.endswith(("_at", "_ts", "_timestamp")):
                return "TIMESTAMP"
            if col_n.endswith(("_dt", "_date", "_since")):
                return "DATE"
            if col_n == "id" or col_n.endswith(("_id", "_cnt", "_count", "_num", "_rn")):
                return "INTEGER"
            if col_n.endswith(
                ("_amount", "_sum", "_price", "_rate", "_pct", "_discount", "_total", "_val", "_qty")
            ) or col_n in (
                "amount", "price", "quantity", "unit_price", "gross_amount", "min_amount", "discount_pct", "val", "total"
            ):
                return "DOUBLE"
            return "VARCHAR"

        for nid in missing_stg:
            c_list = cols_by_tbl.get(nid) or ["id"]
            cols_ddl = ", ".join(f"{c} {_guess_duck_type(c)}" for c in c_list)
            try:
                con.execute(f"CREATE TABLE IF NOT EXISTS {nid} ({cols_ddl})")
            except DUCKDB_ERRORS as ex:
                sys.stderr.write(f"[DuckDBSandbox] Не удалось создать авто-стейджинг '{nid}': {ex}\n")

    def _run_audit_with_parsed_cache(
        self,
        nodes: Dict[str, Dict[str, Any]],
        res: Dict[str, Any],
        con: Any,
        parsed_owners: Dict[str, exp.Expression],
        cte_map_by_owner: Dict[str, Dict[str, exp.CTE]],
    ) -> Dict[str, Any]:
        orig_get_sel = getattr(self, "get_select_node", None)
        try:
            if callable(orig_get_sel):
                def _fast_audit_get_select_node(
                    owner_k: str, sub_cte_k: Optional[str] = None
                ) -> Tuple[exp.Expression, exp.Select]:
                    o_ast = parsed_owners.get(owner_k)
                    if o_ast is None:
                        return orig_get_sel(owner_k, sub_cte_k)
                    if sub_cte_k:
                        c_node = (cte_map_by_owner.get(owner_k) or {}).get(sub_cte_k.lower())
                        if c_node is not None:
                            sel = c_node.this if isinstance(c_node.this, exp.Select) else c_node.this.find(exp.Select)
                            if sel is not None:
                                return o_ast, sel
                    return o_ast, self._find_select_in_ast(o_ast, sub_cte_k)

                self.get_select_node = _fast_audit_get_select_node
            return run_automatic_query_audit(self, nodes, res, con=con)
        finally:
            if callable(orig_get_sel):
                self.get_select_node = orig_get_sel

    def _execute_in_duckdb_with_audit(
        self,
        nodes: Dict[str, Dict[str, Any]],
        edges: List[Dict[str, str]],
        q_map: Dict[str, str],
        apply_staging_filters: bool = True,
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        cache_key = self._make_exec_cache_key(nodes, q_map, apply_staging_filters)
        if cache_key in _GLOBAL_EXEC_CACHE:
            cached_res, cached_audit = _GLOBAL_EXEC_CACHE[cache_key]
            return copy.deepcopy(cached_res), copy.deepcopy(cached_audit)

        res: Dict[str, Any] = {}
        if not HAS_DUCKDB or not nodes:
            return res, run_automatic_query_audit(self, nodes, res, con=None)

        exec_cache = getattr(self, "_exec_cache", None)
        if exec_cache is not None and cache_key in exec_cache:
            cached_res, cached_audit = exec_cache[cache_key]
            return copy.deepcopy(cached_res), copy.deepcopy(cached_audit)

        con = None
        stg_errors: Dict[str, str] = {}
        unsupported_nodes: Dict[str, str] = {}
        incoming_by_node: Dict[str, List[str]] = {k: [] for k in nodes}
        for e in edges:
            if e["to"] in incoming_by_node and e["from"] != e["to"]:
                incoming_by_node[e["to"]].append(e["from"])

        try:
            con = duckdb.connect(":memory:")
            all_stg_tables = set(self.staging_ddl.keys()) | set(self.staging_inserts.keys())
            for tn in all_stg_tables | set(nodes.keys()):
                if "." in tn and "::cte::" not in tn:
                    con.execute(f"CREATE SCHEMA IF NOT EXISTS {tn.split('.')[0]}")

            for tbl in sorted(all_stg_tables):
                ddl_sql = self.staging_ddl.get(tbl)
                ins_list = self.staging_inserts.get(tbl) or []
                try:
                    if ddl_sql:
                        con.execute(to_duckdb_sql(ddl_sql, self.dialect))
                    for ins_sql in ins_list:
                        con.execute(to_duckdb_sql(ins_sql, self.dialect))
                except DUCKDB_ERRORS as stg_ex:
                    err_line = str(stg_ex).splitlines()[0] if str(stg_ex) else str(stg_ex)
                    stg_errors[tbl] = err_line
                    res[tbl] = {
                        "count": 0,
                        "rows": [],
                        "truncated": False,
                        "error": err_line,
                        "unsupported_sandbox": False,
                    }

            parsed_owners: Dict[str, exp.Expression] = {}
            cte_map_by_owner: Dict[str, Dict[str, exp.CTE]] = {}
            parse_errors_by_owner: Dict[str, str] = {}
            for owner_k, raw_q in q_map.items():
                try:
                    o_ast = sqlglot.parse_one(raw_q, read=self.dialect)
                    parsed_owners[owner_k] = o_ast
                    cte_map_by_owner[owner_k] = {
                        c.alias_or_name.lower(): c for c in o_ast.find_all(exp.CTE)
                    }
                except sqlglot.errors.SqlglotError as parse_ex:
                    parse_errors_by_owner[owner_k] = f"Ошибка парсинга AST запроса '{owner_k}': {parse_ex}"

            self._ensure_missing_staging_tables(
                con, nodes, q_map, self.staging_ddl, self.dialect, parsed_owners=parsed_owners
            )

            if apply_staging_filters:
                for stg_tbl, cond_list in self.staging_filters.items():
                    if stg_tbl in stg_errors:
                        continue
                    active_conds = [
                        c for c in cond_list if f"{stg_tbl}|WHERE|{c}" not in self.disabled_preds
                    ]
                    if active_conds:
                        try:
                            comb = " AND ".join(
                                to_duckdb_sql(c, self.dialect) for c in active_conds
                            )
                            con.execute(f"DELETE FROM {stg_tbl} WHERE NOT COALESCE(({comb}), FALSE)")
                        except DUCKDB_ERRORS as ex:
                            stg_errors[stg_tbl] = str(ex)

            materialized_ctes_by_owner: Dict[str, set] = {}
            active_temp_cte_cache: Dict[str, Tuple[str, Dict[str, Any]]] = {}

            for n in self._owner_grouped_topological_order(nodes, edges):
                nid, ntype = n["node_id"], n["node_type"]
                up_unsup = next((u for u in incoming_by_node.get(nid, []) if u in unsupported_nodes), None)
                if up_unsup is not None:
                    msg = unsupported_nodes[up_unsup]
                    unsupported_nodes[nid] = msg
                    res[nid] = {
                        "count": 0,
                        "rows": [],
                        "truncated": False,
                        "error": msg,
                        "unsupported_sandbox": True,
                    }
                    continue

                curr_node_ast: Optional[exp.Expression] = None
                try:
                    if ntype == "staging":
                        if nid in stg_errors:
                            raise RuntimeError(stg_errors[nid])
                        tbl_ref = nid
                    elif ntype == "cte":
                        owner = n["owner_table"]
                        if owner in parse_errors_by_owner:
                            raise ValueError(parse_errors_by_owner[owner])
                        c_name = n["sub_cte"]
                        c_low = c_name.lower()
                        cte_node = (cte_map_by_owner.get(owner) or {}).get(c_low)
                        if cte_node is None:
                            root_ast = parsed_owners.get(owner) or sqlglot.parse_one(q_map[owner], read=self.dialect)
                            curr_node_ast = self.eng_find_select_safe(root_ast, c_name)
                            d_sql = to_duckdb_sql(curr_node_ast, self.dialect)
                        elif n.get("is_recursive"):
                            curr_node_ast = cte_node.this
                            d_sql = f"WITH RECURSIVE {c_name} AS ({to_duckdb_sql(cte_node.this, self.dialect)}) SELECT * FROM {c_name}"
                        else:
                            curr_node_ast = cte_node.this
                            d_sql = to_duckdb_sql(cte_node.this, self.dialect)

                        cached_temp = active_temp_cte_cache.get(c_low)
                        if cached_temp is not None and cached_temp[0] == d_sql:
                            materialized_ctes_by_owner.setdefault(owner, set()).add(c_low)
                            res[nid] = copy.deepcopy(cached_temp[1])
                            continue

                        con.execute(f"CREATE OR REPLACE TEMP TABLE {c_name} AS {d_sql}")
                        materialized_ctes_by_owner.setdefault(owner, set()).add(c_low)
                        tbl_ref = c_name
                    else:
                        owner = n["owner_table"]
                        if owner in parse_errors_by_owner:
                            raise ValueError(parse_errors_by_owner[owner])
                        o_ast = parsed_owners.get(owner) or sqlglot.parse_one(q_map[owner], read=self.dialect)
                        curr_node_ast = o_ast
                        owner_ctes = cte_map_by_owner.get(owner) or {}
                        mat_ctes = materialized_ctes_by_owner.get(owner, set())
                        if owner_ctes and len(mat_ctes) == len(owner_ctes) and not n.get("is_recursive"):
                            try:
                                d_body = _to_duckdb_sql_without_with(o_ast, self.dialect)
                                con.execute(f"CREATE OR REPLACE TABLE {owner} AS {d_body}")
                            except DUCKDB_ERRORS:
                                con.execute(f"CREATE OR REPLACE TABLE {owner} AS {to_duckdb_sql(o_ast, self.dialect)}")
                        else:
                            con.execute(f"CREATE OR REPLACE TABLE {owner} AS {to_duckdb_sql(o_ast, self.dialect)}")
                        tbl_ref = owner
                        active_temp_cte_cache.pop(owner.lower(), None)

                    rel = con.execute(f"SELECT * FROM {tbl_ref} LIMIT {MAX_PREVIEW_ROWS + 1}")
                    cols = [d[0] for d in rel.description]
                    raw_rows = rel.fetchall()
                    if len(raw_rows) <= MAX_PREVIEW_ROWS:
                        total_cnt = len(raw_rows)
                    else:
                        total_cnt = con.execute(f"SELECT COUNT(*) FROM {tbl_ref}").fetchone()[0]
                        raw_rows = raw_rows[:MAX_PREVIEW_ROWS]
                    rows = [dict(zip(cols, r)) for r in raw_rows]

                    col_types: Dict[str, str] = {}
                    try:
                        for d_row in con.execute(f"DESCRIBE {tbl_ref}").fetchall():
                            if d_row and len(d_row) >= 2 and d_row[0]:
                                col_types[str(d_row[0])] = str(d_row[1])
                    except DUCKDB_ERRORS:
                        col_types = {}

                    entry_res = {
                        "count": total_cnt,
                        "rows": rows,
                        "column_types": col_types,
                        "truncated": total_cnt > MAX_PREVIEW_ROWS,
                        "preview_limit": MAX_PREVIEW_ROWS,
                        "error": None,
                        "unsupported_sandbox": False,
                    }
                    res[nid] = entry_res
                    if ntype == "cte":
                        active_temp_cte_cache[n["sub_cte"].lower()] = (d_sql, copy.deepcopy(entry_res))
                except DUCKDB_ERRORS as ex:
                    unsup_diag = diagnose_duckdb_execution_error(ex, curr_node_ast, self.dialect)
                    if unsup_diag is not None:
                        msg = str(unsup_diag)
                        unsupported_nodes[nid] = msg
                        res[nid] = {
                            "count": 0,
                            "rows": [],
                            "truncated": False,
                            "error": msg,
                            "unsupported_sandbox": True,
                        }
                    else:
                        res[nid] = {
                            "count": 0,
                            "rows": [],
                            "truncated": False,
                            "error": str(ex),
                            "unsupported_sandbox": False,
                        }

            audit_report = self._run_audit_with_parsed_cache(
                nodes, res, con, parsed_owners, cte_map_by_owner
            )
            _close_duck_quietly(con)

            if len(_GLOBAL_EXEC_CACHE) >= 256:
                _GLOBAL_EXEC_CACHE.clear()
            _GLOBAL_EXEC_CACHE[cache_key] = (copy.deepcopy(res), copy.deepcopy(audit_report))

            if not hasattr(self, "_exec_cache"):
                self._exec_cache = {}
            if len(self._exec_cache) >= 16:
                self._exec_cache.clear()
            self._exec_cache[cache_key] = (copy.deepcopy(res), copy.deepcopy(audit_report))

            return res, audit_report
        except DUCKDB_ERRORS as e:
            _close_duck_quietly(con)
            res["__global_error__"] = str(e)
            return res, run_automatic_query_audit(self, nodes, res, con=None)

    def _execute_in_duckdb(
        self,
        nodes: Dict[str, Dict[str, Any]],
        edges: List[Dict[str, str]],
        q_map: Dict[str, str],
        apply_staging_filters: bool = True,
    ) -> Dict[str, Any]:
        exec_res, _ = self._execute_in_duckdb_with_audit(
            nodes, edges, q_map, apply_staging_filters=apply_staging_filters
        )
        return exec_res