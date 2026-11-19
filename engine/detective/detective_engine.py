# Файл: engine/detective/detective_engine.py
# -*- coding: utf-8 -*-
"""
Ядро Детерминированного Сыщика (Detective Engine v5.2):
- Поддерживает все 4 режима расследования (включая 4-й статический режим без данных DetectiveStaticMixin).
- Полная материализация CTE с переиспользованием TEMP TABLE и отрезанием WITH у таблиц-владельцев (без зависания на 105+ узлах).
- Проброс условий фильтрации и ключей PK через все ветки UNION ALL и переименования SELECT (AS).
- Принцип Fail-Fast: ошибки парсинга и материализации узлов не проглатываются молча, а сохраняются в _last_prep_errors.
"""

import re
import sys
from typing import Any, Dict, List, Optional, Set, Tuple
import sqlglot
from sqlglot import exp

from engine.detective.detective_dups_and_present import DetectiveDupsAndPresentMixin
from engine.detective.detective_no_data import DetectiveNoDataMixin
from engine.detective.detective_static import DetectiveStaticMixin
from engine.core.predicate_rules import build_projection_maps, extract_alias_map, has_aggregate
from engine.core.dialect_adapter import to_duckdb_sql

try:
    import duckdb
    HAS_DUCKDB = True
    DUCKDB_ERRORS: Tuple[Any, ...] = (duckdb.Error, RuntimeError, ValueError, sqlglot.errors.SqlglotError)
except ImportError:
    HAS_DUCKDB = False
    DUCKDB_ERRORS = (RuntimeError, ValueError, sqlglot.errors.SqlglotError)


class SQLDetectiveEngine(DetectiveNoDataMixin, DetectiveDupsAndPresentMixin, DetectiveStaticMixin):
    def __init__(self, graph_engine: Any) -> None:
        self.eng = graph_engine
        self.dialect = graph_engine.dialect
        self._last_prep_errors: Dict[str, str] = {}

    def run_tool(self, tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
        state = self.eng.build_graph_state()
        inner_p = params.get("params") if isinstance(params.get("params"), dict) else params
        target_node = (
            inner_p.get("target_node") or params.get("target_node") or ""
        ).strip().lower()
        cond_or_pk = (
            inner_p.get("condition")
            or inner_p.get("row_filter")
            or inner_p.get("pk_cols")
            or params.get("condition")
            or params.get("row_filter")
            or params.get("pk_cols")
            or ""
        ).strip()

        if tool_name in ("why_no_data", "trace_why_row_dropped"):
            return self.investigate_why_no_data(state, target_node, cond_or_pk)
        if tool_name in ("why_duplicates", "detect_join_fanout"):
            return self.investigate_why_duplicates(state, target_node, cond_or_pk)
        if tool_name == "why_row_present":
            return self.investigate_why_row_present(state, target_node, cond_or_pk)
        if tool_name == "static_bottlenecks":
            return self.investigate_static_bottlenecks(state, target_node, cond_or_pk)
        raise ValueError(f"Неизвестный режим диагностики: {tool_name}")

    @staticmethod
    def _get_upstream_subgraph(target_nid: str, edges: List[Dict[str, str]]) -> Set[str]:
        visited: Set[str] = {target_nid}
        queue = [target_nid]
        while queue:
            curr = queue.pop(0)
            for e in edges:
                if e["to"] == curr and e["from"] not in visited:
                    visited.add(e["from"])
                    queue.append(e["from"])
        return visited

    def parse_condition_ast(self, condition_sql: str) -> exp.Expression:
        cleaned = (condition_sql or "").strip()
        cleaned = re.sub(r"^(?:where|and|on)\b\s*", "", cleaned, flags=re.IGNORECASE).strip()
        cleaned = cleaned.rstrip(";").strip()
        if not cleaned:
            raise ValueError("Введите условие фильтрации (например: order_id = 102)!")

        if re.search(r"(?:=|<>|!=|>=|<=|>|<|\b(?:in|is|like|ilike)\b)\s*$", cleaned, flags=re.IGNORECASE):
            raise ValueError(
                f"Условие «{condition_sql}» не завершено: после оператора сравнения не указано значение "
                f"(например: {cleaned} 101)."
            )

        try:
            ast = sqlglot.parse_one(cleaned, read=self.dialect)
        except sqlglot.errors.SqlglotError as ex:
            raise ValueError(
                f"Некорректный синтаксис условия «{condition_sql}» (ожидается SQL-выражение, например: id = 101 или status = 'OK'). "
                f"Детали парсера: {ex}"
            ) from ex

        if isinstance(ast, exp.Column):
            col_s = ast.sql(self.dialect)
            raise ValueError(
                f"Вместо условия сравнения введено только имя поля «{col_s}». "
                f"Для Режима №1/№3 укажите значение (например: {col_s} = 1 или {col_s} IS NOT NULL), "
                f"либо переключитесь на Режим №2 (дубли по PK) или Режим №4 (статический анализ)."
            )
        return ast

    @staticmethod
    def _extract_select_branches_from_ast(node_ast: exp.Expression) -> List[exp.Select]:
        if isinstance(node_ast, exp.Select):
            return [node_ast]
        if isinstance(node_ast, exp.Union):
            res: List[exp.Select] = []
            for s in ast_node_selects(node_ast):
                res.append(s)
            return res if res else ([node_ast.find(exp.Select)] if node_ast.find(exp.Select) else [])
        sel = node_ast.find(exp.Select)
        return [sel] if sel else []

    def _get_node_select_branches(self, owner_table: str, sub_cte: Optional[str] = None) -> List[exp.Select]:
        raw_sql = self.eng.queries.get(owner_table, "")
        if not raw_sql:
            return []
        try:
            root_ast = sqlglot.parse_one(raw_sql, read=self.dialect)
            if sub_cte:
                for cte in root_ast.find_all(exp.CTE):
                    if cte.alias_or_name.lower() == sub_cte.lower():
                        return self._extract_select_branches_from_ast(cte.this)
                return []
            m_copy = root_ast.copy()
            m_copy.set("with_", None)
            m_copy.set("with", None)
            return self._extract_select_branches_from_ast(m_copy)
        except sqlglot.errors.SqlglotError as ex:
            self._last_prep_errors[owner_table] = f"Ошибка разбора AST узла '{owner_table}': {ex}"
            return []

    def _prepare_duckdb_con(
        self, state: Dict[str, Any], upstream_ids: Optional[Set[str]] = None
    ) -> "duckdb.DuckDBPyConnection":
        con = duckdb.connect(":memory:")
        self._last_prep_errors = {}
        nodes = state.get("nodes") or {}
        edges = state.get("edges") or []

        for tn in set(self.eng.staging_ddl.keys()) | set(nodes.keys()):
            if "." in tn and "::cte::" not in tn:
                con.execute(f"CREATE SCHEMA IF NOT EXISTS {tn.split('.')[0]}")

        for tbl_k, ddl in self.eng.staging_ddl.items():
            try:
                con.execute(to_duckdb_sql(ddl, self.dialect))
            except DUCKDB_ERRORS as ddl_ex:
                self._last_prep_errors[tbl_k] = f"Ошибка DDL '{tbl_k}': {ddl_ex}"

        for tbl_k, ins_list in self.eng.staging_inserts.items():
            for ins in ins_list:
                try:
                    con.execute(to_duckdb_sql(ins, self.dialect))
                except DUCKDB_ERRORS as ins_ex:
                    self._last_prep_errors[tbl_k] = f"Ошибка INSERT '{tbl_k}': {ins_ex}"

        self.eng._ensure_missing_staging_tables(
            con, nodes, self.eng.queries, self.eng.staging_ddl, self.dialect
        )

        for stg_tbl in list(self.eng.staging_ddl.keys()):
            safe_stg = stg_tbl.replace(".", "__")
            try:
                con.execute(
                    f"CREATE OR REPLACE TEMP TABLE __raw_stg_{safe_stg} AS SELECT * FROM {stg_tbl}"
                )
            except DUCKDB_ERRORS as raw_ex:
                self._last_prep_errors[stg_tbl] = f"Не удалось создать снимок стейджинга '{stg_tbl}': {raw_ex}"

        for stg_tbl, cond_list in self.eng.staging_filters.items():
            active_conds = [
                c for c in cond_list if f"{stg_tbl}|WHERE|{c}" not in self.eng.disabled_preds
            ]
            if active_conds:
                try:
                    comb = " AND ".join(
                        sqlglot.parse_one(c, read=self.dialect).sql("duckdb")
                        for c in active_conds
                    )
                    con.execute(
                        f"DELETE FROM {stg_tbl} WHERE NOT COALESCE(({comb}), FALSE)"
                    )
                except DUCKDB_ERRORS as flt_ex:
                    self._last_prep_errors[stg_tbl] = f"Ошибка фильтра стейджинга '{stg_tbl}': {flt_ex}"

        eff_queries = self.eng._get_effective_queries(self.eng.queries, apply_disabled=True)
        parsed_owners: Dict[str, exp.Expression] = {}
        cte_map_by_owner: Dict[str, Dict[str, exp.CTE]] = {}
        for owner_k, raw_q in eff_queries.items():
            try:
                o_ast = sqlglot.parse_one(raw_q, read=self.dialect)
                parsed_owners[owner_k] = o_ast
                cte_map_by_owner[owner_k] = {
                    c.alias_or_name.lower(): c for c in o_ast.find_all(exp.CTE)
                }
            except sqlglot.errors.SqlglotError as p_ex:
                self._last_prep_errors[owner_k] = f"Ошибка парсинга '{owner_k}': {p_ex}"

        materialized_ctes_by_owner: Dict[str, Set[str]] = {}
        active_temp_cte_sql: Dict[str, str] = {}

        ordered_nodes = (
            self.eng._owner_grouped_topological_order(nodes, edges)
            if hasattr(self.eng, "_owner_grouped_topological_order")
            else self.eng._topological_node_order(nodes, edges)
        )

        for n in ordered_nodes:
            nid, ntype = n["node_id"], n["node_type"]
            if upstream_ids is not None and nid not in upstream_ids:
                continue
            if ntype == "staging":
                continue
            try:
                owner = n["owner_table"]
                root_ast = parsed_owners.get(owner)
                if root_ast is None:
                    continue
                if ntype == "cte":
                    c_name = n["sub_cte"]
                    c_low = c_name.lower()
                    cte = (cte_map_by_owner.get(owner) or {}).get(c_low)
                    if cte is not None:
                        if n.get("is_recursive"):
                            d_sql = (
                                f"WITH RECURSIVE {c_name} AS ({to_duckdb_sql(cte.this, self.dialect)}) "
                                f"SELECT * FROM {c_name}"
                            )
                        else:
                            d_sql = to_duckdb_sql(cte.this, self.dialect)

                        if active_temp_cte_sql.get(c_low) != d_sql:
                            con.execute(f"CREATE OR REPLACE TEMP TABLE {c_name} AS {d_sql}")
                            active_temp_cte_sql[c_low] = d_sql
                        materialized_ctes_by_owner.setdefault(owner, set()).add(c_low)
                else:
                    owner_ctes = cte_map_by_owner.get(owner) or {}
                    mat_ctes = materialized_ctes_by_owner.get(owner, set())
                    if owner_ctes and mat_ctes and not n.get("is_recursive"):
                        body_only = root_ast.copy()
                        if len(mat_ctes) == len(owner_ctes):
                            body_only.set("with_", None)
                            body_only.set("with", None)
                        try:
                            con.execute(f"CREATE OR REPLACE TABLE {owner} AS {to_duckdb_sql(body_only, self.dialect)}")
                        except DUCKDB_ERRORS:
                            con.execute(f"CREATE OR REPLACE TABLE {owner} AS {to_duckdb_sql(root_ast, self.dialect)}")
                    else:
                        con.execute(f"CREATE OR REPLACE TABLE {owner} AS {to_duckdb_sql(root_ast, self.dialect)}")
                    active_temp_cte_sql.pop(owner.lower(), None)
            except DUCKDB_ERRORS as mat_ex:
                err_msg = f"Ошибка материализации узла '{nid}' в Сыщике: {mat_ex}"
                self._last_prep_errors[nid] = err_msg
                sys.stderr.write(f"[DetectiveEngine] {err_msg}\n")
        return con

    def _get_table_cols_in_duck(
        self, con: "duckdb.DuckDBPyConnection", tbl_name: str
    ) -> Set[str]:
        try:
            rel = con.execute(f"SELECT * FROM {tbl_name} LIMIT 0")
            return {d[0].lower() for d in rel.description}
        except DUCKDB_ERRORS:
            return set()

    def _map_cond_to_select_scope(
        self, cond: exp.Expression, sel: exp.Select, con: "duckdb.DuckDBPyConnection"
    ) -> Optional[exp.Expression]:
        out_to_in, _ = build_projection_maps(sel)
        alias_map = extract_alias_map(sel)
        table_cols_by_alias: Dict[str, Set[str]] = {
            al: self._get_table_cols_in_duck(con, meta["table"])
            for al, meta in alias_map.items()
        }

        mapped = cond.copy()
        for col in list(mapped.find_all(exp.Column)):
            c_low = col.name.lower()
            if c_low in out_to_in:
                inner_expr = out_to_in[c_low].copy()
                if has_aggregate(inner_expr) or list(inner_expr.find_all(exp.Window)):
                    return None
                if not isinstance(inner_expr, exp.Column):
                    inner_expr = exp.Paren(this=inner_expr)
                col.replace(inner_expr)
            else:
                matched_al = next(
                    (al for al, cols_set in table_cols_by_alias.items() if c_low in cols_set),
                    None,
                )
                if matched_al:
                    col.set("table", exp.to_identifier(matched_al))
                else:
                    return None
        return mapped

    def _build_edge_specific_conditions(
        self,
        target_node: str,
        base_cond: exp.Expression,
        ordered_nodes: List[Dict[str, Any]],
        edges: List[Dict[str, str]],
        con: "duckdb.DuckDBPyConnection",
    ) -> Dict[str, exp.Expression]:
        clean_start = base_cond.copy()
        for c in clean_start.find_all(exp.Column):
            c.set("table", None)

        cond_by_node: Dict[str, exp.Expression] = {target_node: clean_start}

        for n in reversed(ordered_nodes):
            nid = n["node_id"]
            if nid not in cond_by_node or n["node_type"] == "staging":
                continue

            curr_cond = cond_by_node[nid]
            owner, sub_cte = self.eng.parse_node_id(nid)
            branches = self._get_node_select_branches(owner, sub_cte)
            if not branches:
                continue

            incoming_sources = {e["from"] for e in edges if e["to"] == nid}
            for src_nid in incoming_sources:
                src_short = src_nid.split("::cte::")[-1]
                src_cols = self._get_table_cols_in_duck(con, src_short)

                for sel in branches:
                    out_to_in, _ = build_projection_maps(sel)
                    alias_map = extract_alias_map(sel)
                    matching_aliases = {
                        al for al, m in alias_map.items() if m["table"] == src_short
                    } | {src_short, src_short.split(".")[-1]}

                    if len(branches) > 1 and not (
                        set(alias_map.keys()) & matching_aliases
                        or any(m["table"] == src_short for m in alias_map.values())
                    ):
                        continue

                    eq_col_pairs: List[Tuple[str, str, str, str]] = []
                    for jn in sel.args.get("joins") or []:
                        for eq in (jn.args.get("on") or exp.true()).find_all(exp.EQ):
                            if isinstance(eq.left, exp.Column) and isinstance(eq.right, exp.Column):
                                l_al = (eq.left.table or "").lower()
                                r_al = (eq.right.table or "").lower()
                                if l_al and r_al:
                                    eq_col_pairs.append((l_al, eq.left.name.lower(), r_al, eq.right.name.lower()))
                                    eq_col_pairs.append((r_al, eq.right.name.lower(), l_al, eq.left.name.lower()))

                    mapped_cond = curr_cond.copy()
                    belongs_to_this_src = True

                    for col in list(mapped_cond.find_all(exp.Column)):
                        c_low = col.name.lower()
                        if c_low in out_to_in:
                            inner_expr = out_to_in[c_low].copy()
                            if isinstance(inner_expr, exp.Column):
                                in_al = (inner_expr.table or "").lower()
                                in_name = inner_expr.name.lower()
                                if in_al and in_al not in matching_aliases and len(alias_map) > 1:
                                    eq_match = next(
                                        (
                                            dst_c
                                            for s_al, s_c, dst_al, dst_c in eq_col_pairs
                                            if s_al == in_al and s_c == in_name and dst_al in matching_aliases
                                        ),
                                        None,
                                    )
                                    if eq_match:
                                        col.replace(exp.column(eq_match))
                                    else:
                                        belongs_to_this_src = False
                                        break
                                else:
                                    inner_expr.set("table", None)
                                    col.replace(inner_expr)
                            else:
                                expr_als = {
                                    c.table.lower()
                                    for c in inner_expr.find_all(exp.Column)
                                    if c.table
                                }
                                if (expr_als and expr_als.issubset(matching_aliases)) or (
                                    not expr_als and len(alias_map) == 1 and not has_aggregate(inner_expr)
                                ):
                                    for sub_c in inner_expr.find_all(exp.Column):
                                        sub_c.set("table", None)
                                    col.replace(exp.Paren(this=inner_expr))
                                else:
                                    belongs_to_this_src = False
                                    break
                        elif c_low in src_cols:
                            col.set("table", None)
                        else:
                            belongs_to_this_src = False
                            break

                    if belongs_to_this_src:
                        cond_by_node[src_nid] = mapped_cond
                        break

        return cond_by_node


def ast_node_selects(node_ast: exp.Expression) -> List[exp.Select]:
    res: List[exp.Select] = []
    for s in node_ast.find_all(exp.Select):
        p = s.parent
        if p is None or isinstance(p, (exp.Union, exp.CTE, exp.Create, exp.Subquery)):
            res.append(s)
    return res