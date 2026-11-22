# Файл: engine/core/cte_mutator.py
# -*- coding: utf-8 -*-
"""
Миксин структурных трансформаций графа (CTEMutatorMixin):
- Мемоизация форматирования AST (_FORMAT_AST_CACHE, ensure_engine_format_ast_cached)
- Разделение веток UNION / UNION ALL в управляемые CTE (unroll_union_branches)
- Вынос подзапросов FROM / JOIN в CTE (unroll_subqueries)
- Точечная и пакетная скрутка/раскрутка CTE (unroll_cte, fold_table_into_cte, weave_all_into_root, unroll_all_ctes).
"""

from typing import Any, Dict, List, Optional, Set, Tuple
import sqlglot
from sqlglot import exp

from engine.core.script_parser import get_full_table_name

_FORMAT_AST_CACHE: Dict[Tuple[Any, ...], str] = {}


def ensure_engine_format_ast_cached(target: Any) -> None:
    """
    Оборачивает чистую функцию _format_ast детерминированным кэшем по (dialect, fmt_config, ast.sql(dialect)),
    чтобы неизменившиеся CTE и запросы не запускали CustomSqlFormatter и check_lossless_ast повторно.
    """
    cls = target if isinstance(target, type) else target.__class__
    if getattr(cls, "_has_fmt_cache_wrapper", False):
        return

    orig_fmt = getattr(cls, "_format_ast", None)
    if callable(orig_fmt):
        def _cached_format_ast(self_eng: Any, ast_node: exp.Expression) -> str:
            try:
                dialect = getattr(self_eng, "dialect", "postgres")
                cfg = getattr(self_eng, "fmt_config", None) or {}
                cfg_key = tuple(sorted((k, str(v)) for k, v in cfg.items()))
                raw_key = ast_node.sql(dialect)
                cache_key = (dialect, cfg_key, raw_key)
            except Exception:
                return orig_fmt(self_eng, ast_node)

            hit = _FORMAT_AST_CACHE.get(cache_key)
            if hit is not None:
                return hit

            formatted = orig_fmt(self_eng, ast_node)
            if len(_FORMAT_AST_CACHE) >= 4096:
                _FORMAT_AST_CACHE.clear()
            _FORMAT_AST_CACHE[cache_key] = formatted
            return formatted

        cls._format_ast = _cached_format_ast

    orig_eff = getattr(cls, "_get_effective_queries", None)
    if callable(orig_eff):
        def _fast_get_effective_queries(
            self_eng: Any, q_map: Dict[str, str], apply_disabled: bool = True
        ) -> Dict[str, str]:
            if not apply_disabled or not getattr(self_eng, "disabled_preds", None):
                return dict(q_map)
            return orig_eff(self_eng, q_map, apply_disabled=apply_disabled)

        cls._get_effective_queries = _fast_get_effective_queries

    cls._has_fmt_cache_wrapper = True


class CTEMutatorMixin:
    @staticmethod
    def _topological_sort_ctes(cte_nodes: List[exp.CTE]) -> List[exp.CTE]:
        by_name = {c.alias_or_name.lower(): c for c in cte_nodes}
        deps: Dict[str, Set[str]] = {}
        for name, cte in by_name.items():
            refs = {t.name.lower() for t in cte.this.find_all(exp.Table) if t.name}
            deps[name] = (refs & set(by_name.keys())) - {name}

        ordered: List[exp.CTE] = []
        ready = [n for n, d in deps.items() if not d]
        visited: Set[str] = set()
        while ready:
            curr = ready.pop(0)
            if curr in visited:
                continue
            visited.add(curr)
            ordered.append(by_name[curr])
            for other, d in deps.items():
                if curr in d:
                    d.remove(curr)
                    if not d and other not in visited:
                        ready.append(other)
        for name, cte in by_name.items():
            if name not in visited:
                ordered.append(cte)
        return ordered

    @staticmethod
    def _rename_table_refs_in_ast(
        expr_node: exp.Expression, old_name: str, new_name: str
    ) -> None:
        """
        Переименовывает ссылки на таблицу old_name -> new_name внутри AST.
        Если у таблицы не было явного алиаса, но в этом же SELECT есть квалифицированные
        колонки old_name.col, сохраняет явный алиас AS old_name, чтобы не сломать выражения.
        """
        old_low = old_name.lower()
        for tbl in expr_node.find_all(exp.Table):
            if tbl.db or getattr(tbl, "catalog", None):
                continue
            if (tbl.name or "").lower() != old_low:
                continue
            had_alias = bool(tbl.args.get("alias"))
            tbl.set("this", exp.to_identifier(new_name))
            if not had_alias:
                parent_sel = tbl.find_ancestor(exp.Select)
                if parent_sel is not None:
                    uses_old_qual = any(
                        (c.table or "").lower() == old_low
                        for c in parent_sel.find_all(exp.Column)
                    )
                    if uses_old_qual:
                        tbl.set("alias", exp.TableAlias(this=exp.to_identifier(old_name)))

    @staticmethod
    def _alloc_unique_cte_table_name(
        owner_prefix: str, base_name: str, occupied: Set[str]
    ) -> str:
        clean_owner = owner_prefix.split(".")[-1].lower()
        cand = f"{clean_owner}_{base_name.lower()}"
        if cand not in occupied:
            return cand
        seq = 2
        while f"{cand}_{seq}" in occupied:
            seq += 1
        return f"{cand}_{seq}"

    @staticmethod
    def _is_trivial_unrolled_union_branch(
        b_sel: exp.Select, existing_cte_names: Set[str], expected_prefix: str = ""
    ) -> bool:
        if (
            b_sel.args.get("where")
            or b_sel.args.get("joins")
            or b_sel.args.get("group")
            or b_sel.args.get("having")
            or b_sel.args.get("distinct")
            or b_sel.args.get("limit")
        ):
            return False
        from_c = b_sel.args.get("from_") or b_sel.args.get("from")
        if not from_c or not isinstance(from_c.this, exp.Table):
            return False
        tbl_name = (from_c.this.name or "").lower()
        if tbl_name not in existing_cte_names:
            return False
        if expected_prefix and not tbl_name.startswith(f"{expected_prefix.lower()}_union_"):
            return False

        for proj in b_sel.expressions:
            if isinstance(proj, exp.Star):
                continue
            if isinstance(proj, exp.Column):
                continue
            return False
        return True

    def unroll_union_branches(self, node_id: str) -> Dict[str, Any]:
        ensure_engine_format_ast_cached(self)
        snap = self._take_snapshot()
        owner, sub_cte = self.parse_node_id(node_id)
        root_ast = sqlglot.parse_one(self.queries[owner], read=self.dialect)

        target_expr = root_ast
        if sub_cte:
            for cte in root_ast.find_all(exp.CTE):
                if cte.alias_or_name.lower() == sub_cte.lower():
                    target_expr = cte.this
                    break

        branches: List[Tuple[exp.Select, bool]] = []

        def _collect_union(expr_node: exp.Expression) -> None:
            if isinstance(expr_node, exp.Union):
                _collect_union(expr_node.left)
                is_distinct = bool(expr_node.args.get("distinct"))
                if isinstance(expr_node.right, exp.Union):
                    _collect_union(expr_node.right)
                elif isinstance(expr_node.right, exp.Select):
                    branches.append((expr_node.right.copy(), is_distinct))
            elif isinstance(expr_node, exp.Select):
                branches.append((expr_node.copy(), False))

        body_without_with = target_expr.copy()
        body_without_with.set("with_", None)
        body_without_with.set("with", None)
        _collect_union(body_without_with)

        if len(branches) < 2:
            raise ValueError("В этом узле нет нескольких веток UNION для разделения.")

        old_w = root_ast.args.get("with_") or root_ast.args.get("with")
        collected_ctes: List[exp.CTE] = [c.copy() for c in old_w.expressions] if old_w else []
        existing_cte_names: Set[str] = {c.alias_or_name.lower() for c in collected_ctes}
        base_prefix = sub_cte if sub_cte else owner

        if all(
            self._is_trivial_unrolled_union_branch(b_sel, existing_cte_names, base_prefix)
            for b_sel, _ in branches
        ):
            raise ValueError("Все ветки UNION в этом узле уже вынесены в отдельные CTE.")

        is_rec = bool(old_w and old_w.args.get("recursive"))
        root_ast.set("with_", None)
        root_ast.set("with", None)

        first_branch_sel = branches[0][0]
        explicit_out_cols: List[str] = []
        has_star_in_first = False
        for p in first_branch_sel.expressions:
            if isinstance(p, exp.Star) or (isinstance(p, exp.Column) and isinstance(p.this, exp.Star)):
                has_star_in_first = True
                break
            c_alias = p.alias_or_name.lower()
            if c_alias and c_alias not in explicit_out_cols:
                explicit_out_cols.append(c_alias)

        branch_cte_names: List[Tuple[str, bool]] = []

        for idx, (b_sel, is_dist) in enumerate(branches):
            if self._is_trivial_unrolled_union_branch(b_sel, existing_cte_names, base_prefix):
                fc = b_sel.args.get("from_") or b_sel.args.get("from")
                existing_name = fc.this.name.lower()
                branch_cte_names.append((existing_name, is_dist))
                continue

            b_name = f"{base_prefix}_union_{idx + 1}"
            seq = idx + 1
            while b_name.lower() in existing_cte_names:
                seq += 1
                b_name = f"{base_prefix}_union_{seq}"
            existing_cte_names.add(b_name.lower())

            root_ast = root_ast.with_(b_name, as_=b_sel, copy=False)
            new_cte = (root_ast.args.get("with_") or root_ast.args.get("with")).expressions[-1]
            collected_ctes.append(new_cte.copy())
            branch_cte_names.append((b_name, is_dist))

        def _build_branch_select_sql(b_cte_name: str) -> str:
            if not has_star_in_first and explicit_out_cols:
                cols_sql = ", ".join(f"{b_cte_name}.{c}" for c in explicit_out_cols)
                return f"SELECT {cols_sql} FROM {b_cte_name}"
            return f"SELECT * FROM {b_cte_name}"

        union_sql_parts = [_build_branch_select_sql(branch_cte_names[0][0])]
        for b_name, is_dist in branch_cte_names[1:]:
            u_op = "UNION" if is_dist else "UNION ALL"
            union_sql_parts.append(f"{u_op}\n{_build_branch_select_sql(b_name)}")
        new_union_ast = sqlglot.parse_one("\n".join(union_sql_parts), read=self.dialect)

        if sub_cte:
            for cte in collected_ctes:
                if cte.alias_or_name.lower() == sub_cte.lower():
                    cte.set("this", new_union_ast)
                    break
        else:
            root_ast = new_union_ast

        root_ast.set("with_", None)
        root_ast.set("with", None)
        sorted_ctes = self._topological_sort_ctes(collected_ctes)
        for c_node in sorted_ctes:
            root_ast = root_ast.with_(c_node.alias_or_name, as_=c_node.this, copy=False)

        w_clause = root_ast.args.get("with_") or root_ast.args.get("with")
        if w_clause and is_rec:
            w_clause.set("recursive", True)

        self.queries[owner] = self._format_ast(root_ast)
        if has_star_in_first:
            self._expand_star_projections_in_queries(only_node_id=node_id)

        self._record_graph_action(f"Разложены {len(branches)} ветки UNION узла '{node_id}' в отдельные CTE", snap)
        self.last_action_log = f"🔀 {len(branches)} ветки UNION в '{node_id}' вынесены в отдельные управляемые CTE на графе!"
        return self.build_graph_state()

    def unroll_cte(self, owner_table: str, cte_name: str, record_undo: bool = True) -> Dict[str, Any]:
        ensure_engine_format_ast_cached(self)
        snap = self._take_snapshot() if record_undo else None
        ok, ck = owner_table.lower(), cte_name.lower()
        if ok not in self.queries:
            return self.build_graph_state() if record_undo else {}
        ast = sqlglot.parse_one(self.queries[ok], read=self.dialect)
        wc = ast.args.get("with_") or ast.args.get("with")
        if not wc:
            return self.build_graph_state() if record_undo else {}

        by_name = {c.alias_or_name.lower(): c for c in wc.expressions}
        if ck not in by_name:
            return self.build_graph_state() if record_undo else {}

        to_unroll: List[str] = []
        queue = [ck]
        while queue:
            curr = queue.pop(0)
            if curr in to_unroll:
                continue
            to_unroll.append(curr)
            c_node = by_name.get(curr)
            if c_node:
                for ref_t in self._get_direct_sources(c_node.this):
                    if ref_t in by_name and ref_t not in to_unroll:
                        queue.append(ref_t)

        unroll_set = set(to_unroll)
        renamed_map: Dict[str, str] = {}
        unrolled_sql_by_name: Dict[str, str] = {}

        for u_name in reversed(to_unroll):
            body_ast = by_name[u_name].this.copy()
            for old_n, new_n in renamed_map.items():
                self._rename_table_refs_in_ast(body_ast, old_n, new_n)
            fmt_sql = self._format_ast(body_ast)

            existing_sql = self.queries.get(u_name)
            if existing_sql is not None and existing_sql.strip() != fmt_sql.strip():
                occupied = set(self.queries.keys()) | set(by_name.keys())
                target_name = self._alloc_unique_cte_table_name(ok, u_name, occupied)
                renamed_map[u_name] = target_name
            else:
                target_name = u_name

            self.queries[target_name] = fmt_sql
            unrolled_sql_by_name[target_name] = fmt_sql

        rem_owner = [c for c in wc.expressions if c.alias_or_name.lower() not in unroll_set]
        if rem_owner:
            wc.set("expressions", self._topological_sort_ctes(rem_owner))
        else:
            ast.set("with_", None)
            ast.set("with", None)
        for old_n, new_n in renamed_map.items():
            self._rename_table_refs_in_ast(ast, old_n, new_n)
        self.queries[ok] = self._format_ast(ast)

        for q_owner in list(self.queries.keys()):
            if q_owner == ok or q_owner in unrolled_sql_by_name:
                continue
            q_ast = sqlglot.parse_one(self.queries[q_owner], read=self.dialect)
            q_wc = q_ast.args.get("with_") or q_ast.args.get("with")
            if not q_wc:
                continue
            rem = []
            removed_any = False
            for c in q_wc.expressions:
                c_low = c.alias_or_name.lower()
                if (
                    c_low in unroll_set
                    and c_low not in renamed_map
                    and self._format_ast(c.this).strip() == unrolled_sql_by_name.get(c_low, "").strip()
                ):
                    removed_any = True
                else:
                    rem.append(c)
            if removed_any:
                if rem:
                    q_wc.set("expressions", self._topological_sort_ctes(rem))
                else:
                    q_ast.set("with_", None)
                    q_ast.set("with", None)
                self.queries[q_owner] = self._format_ast(q_ast)

        for u_name in unroll_set:
            dst_name = renamed_map.get(u_name, u_name)
            old_prefix = f"{ok}::cte::{u_name}|"
            for k in list(self.pred_lineage.keys()):
                if k.startswith(old_prefix):
                    self.pred_lineage[f"{dst_name}|{k[len(old_prefix):]}"] = self.pred_lineage.pop(k)

        disp_names = [renamed_map.get(u, u) for u in to_unroll]
        if snap:
            self._record_graph_action(f"Вынесен CTE '{', '.join(disp_names)}' в отдельную таблицу", snap)
        self.last_action_log = f"📤 CTE '{', '.join(disp_names)}' вынесен в отдельную таблицу."
        return self.build_graph_state() if record_undo else {}

    def fold_table_into_cte(
        self,
        child_table: str,
        parent_table: str,
        record_undo: bool = True,
        _parsed_cache: Optional[Dict[str, exp.Expression]] = None,
        _defer_format: bool = False,
        _target_parents: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        ensure_engine_format_ast_cached(self)
        snap = self._take_snapshot() if record_undo else None
        ck = child_table.lower()
        active_map = _parsed_cache if _parsed_cache is not None else self.queries
        if ck not in active_map:
            return self.build_graph_state() if record_undo else {}

        if _target_parents is not None:
            target_parents = [p for p in _target_parents if p in active_map and p != ck]
        else:
            target_parents = []
            for q_name in list(active_map.keys()):
                if q_name == ck:
                    continue
                q_ast = (
                    _parsed_cache[q_name]
                    if _parsed_cache is not None
                    else sqlglot.parse_one(self.queries[q_name], read=self.dialect)
                )
                referenced = {get_full_table_name(t) for t in q_ast.find_all(exp.Table) if t.name}
                if ck in referenced:
                    target_parents.append(q_name)

        if not target_parents and parent_table:
            p_low = parent_table.lower()
            if p_low in active_map:
                target_parents = [p_low]

        if not target_parents:
            return self.build_graph_state() if record_undo else {}

        base_c_ast = (
            _parsed_cache[ck]
            if _parsed_cache is not None
            else sqlglot.parse_one(self.queries[ck], read=self.dialect)
        )

        for pk in target_parents:
            c_ast = base_c_ast.copy()
            p_ast = (
                _parsed_cache[pk]
                if _parsed_cache is not None
                else sqlglot.parse_one(self.queries[pk], read=self.dialect)
            )
            old_w = p_ast.args.get("with_") or p_ast.args.get("with")
            old_ctes = list(old_w.expressions) if old_w else []
            is_rec = bool(old_w and old_w.args.get("recursive"))
            p_ast.set("with_", None)
            p_ast.set("with", None)

            old_cte_sql_by_name = {
                ec.alias_or_name.lower(): ec.this.sql(self.dialect) for ec in old_ctes
            }
            occupied_names = set(old_cte_sql_by_name.keys()) | {ck}
            child_renamed: Dict[str, str] = {}

            collected_ctes: List[exp.CTE] = []
            c_w = c_ast.args.get("with_") or c_ast.args.get("with")
            if c_w:
                is_rec = is_rec or bool(c_w.args.get("recursive"))
                for sc in c_w.expressions:
                    sc_copy = sc.copy()
                    for old_n, new_n in child_renamed.items():
                        self._rename_table_refs_in_ast(sc_copy.this, old_n, new_n)
                    sc_low = sc_copy.alias_or_name.lower()
                    if (
                        sc_low in old_cte_sql_by_name
                        and sc_copy.this.sql(self.dialect) != old_cte_sql_by_name[sc_low]
                    ):
                        new_sc_name = self._alloc_unique_cte_table_name(ck, sc_low, occupied_names)
                        occupied_names.add(new_sc_name)
                        child_renamed[sc_low] = new_sc_name
                        sc_copy.set("alias", exp.TableAlias(this=exp.to_identifier(new_sc_name)))
                    else:
                        occupied_names.add(sc_low)
                    collected_ctes.append(sc_copy)
                c_ast.set("with_", None)
                c_ast.set("with", None)
                for old_n, new_n in child_renamed.items():
                    self._rename_table_refs_in_ast(c_ast, old_n, new_n)

            p_ast = p_ast.with_(ck, as_=c_ast, copy=False)
            new_cte_node = (p_ast.args.get("with_") or p_ast.args.get("with")).expressions[0]
            collected_ctes.append(new_cte_node)

            existing_names = {c.alias_or_name.lower() for c in collected_ctes}
            for ec in old_ctes:
                if ec.alias_or_name.lower() not in existing_names:
                    collected_ctes.append(ec)

            sorted_ctes = self._topological_sort_ctes(collected_ctes)
            w_clause = p_ast.args.get("with_") or p_ast.args.get("with")
            w_clause.set("expressions", sorted_ctes)
            if is_rec:
                w_clause.set("recursive", True)

            if _parsed_cache is not None:
                _parsed_cache[pk] = p_ast
            if not _defer_format:
                self.queries[pk] = self._format_ast(p_ast)

            for k in list(self.pred_lineage.keys()):
                if k.startswith(f"{ck}|"):
                    self.pred_lineage[f"{pk}::cte::{ck}|{k[len(ck) + 1:]}"] = list(self.pred_lineage[k])

        for k in list(self.pred_lineage.keys()):
            if k.startswith(f"{ck}|"):
                del self.pred_lineage[k]

        if _parsed_cache is not None:
            _parsed_cache.pop(ck, None)
        self.queries.pop(ck, None)

        parents_str = ", ".join(target_parents)
        if snap:
            self._record_graph_action(f"Вплетена таблица '{ck}' внутрь WITH ({parents_str})", snap)
        self.last_action_log = f"🧶 Таблица '{ck}' вплетена в секцию WITH ({parents_str})!"
        return self.build_graph_state() if record_undo else {}

    def weave_all_into_root(self) -> Dict[str, Any]:
        ensure_engine_format_ast_cached(self)
        snap = self._take_snapshot()
        parsed_cache: Dict[str, exp.Expression] = {}
        for q_name, q_sql in self.queries.items():
            parsed_cache[q_name] = sqlglot.parse_one(q_sql, read=self.dialect)

        changed = True
        while changed and len(parsed_cache) > 1:
            changed = False
            q_keys = set(parsed_cache.keys())
            consumers_by_table: Dict[str, List[str]] = {k: [] for k in q_keys}
            deps_by_table: Dict[str, Set[str]] = {k: set() for k in q_keys}

            for q_name, q_ast in parsed_cache.items():
                cte_names = {c.alias_or_name.lower() for c in q_ast.find_all(exp.CTE)}
                refs = {
                    get_full_table_name(t)
                    for t in q_ast.find_all(exp.Table)
                    if t.name and get_full_table_name(t) not in cte_names
                }
                for ref_t in refs:
                    if ref_t in q_keys and ref_t != q_name:
                        consumers_by_table[ref_t].append(q_name)
                        deps_by_table[q_name].add(ref_t)

            fold_candidates = [
                k for k in sorted(q_keys)
                if consumers_by_table[k]
                and not any(d in q_keys and consumers_by_table[d] for d in deps_by_table[k])
            ]
            if not fold_candidates:
                fold_candidates = [k for k in sorted(q_keys) if consumers_by_table[k]][:1]

            if fold_candidates:
                for ck in fold_candidates:
                    parents_list = consumers_by_table.get(ck) or []
                    if not parents_list or ck not in parsed_cache:
                        continue
                    self.fold_table_into_cte(
                        ck,
                        parents_list[0],
                        record_undo=False,
                        _parsed_cache=parsed_cache,
                        _defer_format=True,
                        _target_parents=parents_list,
                    )
                    changed = True

        self.queries = {
            q_name: self._format_ast(q_ast)
            for q_name, q_ast in parsed_cache.items()
        }
        marts_left = len(self.queries)
        self._record_graph_action(f"Граф сплетен в корневые витрины (осталось витрин: {marts_left})", snap)
        self.last_action_log = f"🧶 Все промежуточные таблицы вплетены в секции WITH (итоговых витрин: {marts_left})!"
        return self.build_graph_state()

    def unroll_all_ctes(self) -> Dict[str, Any]:
        ensure_engine_format_ast_cached(self)
        snap = self._take_snapshot()
        parsed_owners: Dict[str, exp.Expression] = {
            owner: sqlglot.parse_one(q_sql, read=self.dialect)
            for owner, q_sql in self.queries.items()
        }

        new_cte_tables: Dict[str, str] = {}
        owners_modified: Set[str] = set()
        occupied_names: Set[str] = set(self.queries.keys())

        for owner in list(parsed_owners.keys()):
            ast = parsed_owners[owner]
            wc = ast.args.get("with_") or ast.args.get("with")
            if not wc:
                continue

            sorted_ctes = self._topological_sort_ctes(list(wc.expressions))
            owner_renamed: Dict[str, str] = {}

            for cte in sorted_ctes:
                u_name = cte.alias_or_name.lower()
                cte_body = cte.this.copy()
                for old_n, new_n in owner_renamed.items():
                    self._rename_table_refs_in_ast(cte_body, old_n, new_n)
                fmt_sql = self._format_ast(cte_body)

                existing_sql = new_cte_tables.get(u_name) or self.queries.get(u_name)
                if existing_sql is None:
                    target_name = u_name
                    new_cte_tables[target_name] = fmt_sql
                    occupied_names.add(target_name)
                elif existing_sql.strip() == fmt_sql.strip():
                    target_name = u_name
                else:
                    target_name = self._alloc_unique_cte_table_name(owner, u_name, occupied_names)
                    new_cte_tables[target_name] = fmt_sql
                    occupied_names.add(target_name)
                    owner_renamed[u_name] = target_name

                old_prefix = f"{owner}::cte::{u_name}|"
                for k in list(self.pred_lineage.keys()):
                    if k.startswith(old_prefix):
                        self.pred_lineage[f"{target_name}|{k[len(old_prefix):]}"] = self.pred_lineage.pop(k)

            ast.set("with_", None)
            ast.set("with", None)
            for old_n, new_n in owner_renamed.items():
                self._rename_table_refs_in_ast(ast, old_n, new_n)
            owners_modified.add(owner)

        if new_cte_tables or owners_modified:
            updated_queries: Dict[str, str] = dict(new_cte_tables)
            for owner, ast in parsed_owners.items():
                if owner in owners_modified:
                    updated_queries[owner] = self._format_ast(ast)
                else:
                    updated_queries[owner] = self.queries[owner]
            self.queries = updated_queries

        self._record_graph_action("Все CTE вынесены в отдельные таблицы на графе", snap)
        self.last_action_log = "✂️ Все CTE вынесены в отдельные таблицы!"
        return self.build_graph_state()

    def unroll_subqueries(self, node_id: str) -> Dict[str, Any]:
        ensure_engine_format_ast_cached(self)
        snap = self._take_snapshot()
        owner, sub_cte = self.parse_node_id(node_id)
        root_ast = sqlglot.parse_one(self.queries[owner], read=self.dialect)
        sel = self._find_select_in_ast(root_ast, sub_cte)

        existing_cte_names = {c.alias_or_name.lower() for c in root_ast.find_all(exp.CTE)}
        extracted: List[Tuple[str, exp.Expression]] = []

        def _extract_from_target(target_expr: Optional[exp.Expression], fallback_idx: int) -> Optional[exp.Table]:
            if not isinstance(target_expr, exp.Subquery):
                return None
            inner_q = target_expr.this
            if not isinstance(inner_q, (exp.Select, exp.Union)):
                return None
            raw_alias = (target_expr.alias or f"sub_{fallback_idx}").lower()
            base_cte_name = f"cte_{raw_alias}" if raw_alias in (owner, sub_cte) else raw_alias
            cte_name = base_cte_name
            seq = 2
            while cte_name in existing_cte_names:
                cte_name = f"{base_cte_name}_{seq}"
                seq += 1
            existing_cte_names.add(cte_name)
            extracted.append((cte_name, inner_q.copy()))
            return exp.table_(cte_name, alias=raw_alias)

        from_c = sel.args.get("from_") or sel.args.get("from")
        if from_c and isinstance(from_c.this, exp.Subquery):
            rep_tbl = _extract_from_target(from_c.this, 1)
            if rep_tbl is not None:
                from_c.set("this", rep_tbl)

        for j_idx, j_node in enumerate(sel.args.get("joins") or []):
            if isinstance(j_node.this, exp.Subquery):
                rep_tbl = _extract_from_target(j_node.this, j_idx + 2)
                if rep_tbl is not None:
                    j_node.set("this", rep_tbl)

        if not extracted:
            raise ValueError("В секциях FROM / JOIN этого узла нет табличных подзапросов для выноса в CTE.")

        old_w = root_ast.args.get("with_") or root_ast.args.get("with")
        old_ctes = list(old_w.expressions) if old_w else []
        is_rec = bool(old_w and old_w.args.get("recursive"))
        root_ast.set("with_", None)
        root_ast.set("with", None)

        collected_ctes: List[exp.CTE] = list(old_ctes)
        for c_name, c_query in extracted:
            root_ast = root_ast.with_(c_name, as_=c_query, copy=False)
            new_cte = (root_ast.args.get("with_") or root_ast.args.get("with")).expressions[-1]
            collected_ctes.append(new_cte)

        w_clause = root_ast.args.get("with_") or root_ast.args.get("with")
        w_clause.set("expressions", self._topological_sort_ctes(collected_ctes))
        if is_rec:
            w_clause.set("recursive", True)

        self.queries[owner] = self._format_ast(root_ast)
        names_str = ", ".join(n for n, _ in extracted)
        self._record_graph_action(f"Вынесены подзапросы [{names_str}] из '{node_id}' в CTE", snap)
        self.last_action_log = f"📦 Подзапросы [{names_str}] вынесены в отдельные CTE на графе!"
        return self.build_graph_state()