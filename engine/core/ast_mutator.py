# Файл: engine/core/ast_mutator.py
# -*- coding: utf-8 -*-
"""
Модуль мутаций AST для SQLUntangler (ASTMutatorMixin):
- Ручная правка кода узла, добавление/удаление/редактирование предикатов WHERE/JOIN/HAVING и полей SELECT
- Межузловой перенос и копирование условий (Pushdown / Pullup / Фильтры стейджинга / Ctrl+Drag)
- Страховка эквивалентности в DuckDB при Drag & Drop предикатов и Quick Fix (NOT IN -> IS NOT NULL)
- Наследует структурные операции над CTE / UNION / Subquery из CTEMutatorMixin.
"""

from typing import Any, Dict, List, Optional, Tuple
import sqlglot
from sqlglot import exp

from engine.core.cte_mutator import (
    CTEMutatorMixin,
    _FORMAT_AST_CACHE,
    ensure_engine_format_ast_cached,
)
from engine.core.predicate_rules import (
    combine_and,
    evaluate_drop_zones_for_predicate,
    extract_alias_map,
    rewrite_for_pullup,
    rewrite_for_pushdown,
    split_and,
)

__all__ = [
    "ASTMutatorMixin",
    "CTEMutatorMixin",
    "_FORMAT_AST_CACHE",
    "ensure_engine_format_ast_cached",
]


class ASTMutatorMixin(CTEMutatorMixin):
    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        ensure_engine_format_ast_cached(cls)

    def update_node_sql(self, node_id: str, new_sql: str) -> Dict[str, Any]:
        ensure_engine_format_ast_cached(self)
        snap = self._take_snapshot()
        owner, sub_cte = self.parse_node_id(node_id)

        try:
            parsed_new = sqlglot.parse_one(new_sql, read=self.dialect)
        except sqlglot.errors.SqlglotError as ex:
            raise ValueError(f"Синтаксическая ошибка SQL:\n{ex}")

        if isinstance(parsed_new, exp.Create) and parsed_new.expression:
            parsed_new = parsed_new.expression

        has_with = bool(parsed_new.args.get("with_") or parsed_new.args.get("with"))
        if sub_cte and not has_with:
            root_ast = sqlglot.parse_one(self.queries[owner], read=self.dialect)
            for cte in root_ast.find_all(exp.CTE):
                if cte.alias_or_name.lower() == sub_cte.lower():
                    cte.set("this", parsed_new)
                    break
            self.queries[owner] = self._format_ast(root_ast)
        else:
            self.queries[owner] = self._format_ast(parsed_new)

        self._record_graph_action(f"Ручная правка SQL-кода узла '{node_id}'", snap)
        state = self.build_graph_state()
        err = (state["execution"].get(node_id) or state["execution"].get(owner) or {}).get("error")
        if err:
            self.last_action_log = f"⚠️ Граф и стрелки обновлены, но DuckDB сообщил об ошибке данных: {err.splitlines()[0]}"
        else:
            self.last_action_log = f"✅ Код узла '{node_id}' применён, граф и стрелки перестроены!"
        state["last_log"] = self.last_action_log
        return state

    def add_predicate(self, node_id: str, zone: str, cond_sql: str) -> Dict[str, Any]:
        ensure_engine_format_ast_cached(self)
        snap = self._take_snapshot()
        parsed = sqlglot.parse_one(cond_sql, read=self.dialect)
        if node_id not in self.queries and "::cte::" not in node_id:
            for col in parsed.find_all(exp.Column):
                col.set("table", None)
            clean_sql = parsed.sql(self.dialect)
            self.staging_filters.setdefault(node_id, []).append(clean_sql)
            try:
                self._validate_queries_or_rollback(node_id, self.queries)
            except ValueError:
                self.staging_filters[node_id].pop()
                raise
            self._record_graph_action(f"Добавлен фильтр стейджинга [{clean_sql}] в '{node_id}'", snap)
            self.last_action_log = f"🧪 Фильтр [{clean_sql}] добавлен на стейджинг '{node_id}' (в финальный скрипт не идёт)."
            return self.build_graph_state()

        old_queries = dict(self.queries)
        owner, sub_cte = self.parse_node_id(node_id)
        root_ast, sel = self.get_select_node(owner, sub_cte)
        new_sql = parsed.sql(self.dialect)
        self._append_predicate_expr(sel, zone, parsed)
        self.queries[owner] = self._format_ast(root_ast)
        self._validate_queries_or_rollback(node_id, old_queries)
        self.pred_lineage[f"{node_id}|{new_sql}"] = [f"➕ Добавлено вручную в {node_id} ({zone}): {new_sql}"]
        self._record_graph_action(f"Добавлено условие [{new_sql}] в {node_id} ({zone})", snap)
        self.last_action_log = f"➕ Добавлено условие [{new_sql}] в {node_id} ({zone})."
        return self.build_graph_state()

    def update_predicate(self, pred_id: str, new_cond_sql: str) -> Dict[str, Any]:
        ensure_engine_format_ast_cached(self)
        snap = self._take_snapshot()
        nid, zone, idx_s = pred_id.split("|")
        idx = int(idx_s)
        parsed = sqlglot.parse_one(new_cond_sql, read=self.dialect)

        if nid not in self.queries and "::cte::" not in nid:
            for col in parsed.find_all(exp.Column):
                col.set("table", None)
            clean_sql = parsed.sql(self.dialect)
            old_sql = self.staging_filters[nid][idx]
            self.staging_filters[nid][idx] = clean_sql
            try:
                self._validate_queries_or_rollback(nid, self.queries)
            except ValueError:
                self.staging_filters[nid][idx] = old_sql
                raise
            self._record_graph_action(f"Изменён фильтр стейджинга '{nid}': [{old_sql}] ➔ [{clean_sql}]", snap)
            self.last_action_log = f"🧪 Фильтр стейджинга '{nid}' изменён на [{clean_sql}]."
            return self.build_graph_state()

        old_queries = dict(self.queries)
        owner, sub_cte = self.parse_node_id(nid)
        root_ast, sel = self.get_select_node(owner, sub_cte)
        old_expr = self.get_predicate_expr(sel, zone, idx)
        old_sql = old_expr.sql(self.dialect) if old_expr else ""
        new_sql = parsed.sql(self.dialect)
        self._replace_predicate_expr(sel, zone, idx, parsed)
        self.queries[owner] = self._format_ast(root_ast)
        self._validate_queries_or_rollback(nid, old_queries)

        prev_hist = list(self.pred_lineage.pop(f"{nid}|{old_sql}", []))
        if not prev_hist and old_sql:
            prev_hist.append(f"Исходно в {nid} ({zone}): {old_sql}")
        prev_hist.append(f"✏️ Изменено вручную в {nid} ({zone}): {new_sql}")
        self.pred_lineage[f"{nid}|{new_sql}"] = prev_hist

        self._record_graph_action(f"Изменено условие в {nid} ({zone}): [{old_sql}] ➔ [{new_sql}]", snap)
        self.last_action_log = f"✏️ Условие в {nid} ({zone}) изменено на [{new_sql}]."
        return self.build_graph_state()

    def delete_predicate(self, pred_id: str) -> Dict[str, Any]:
        ensure_engine_format_ast_cached(self)
        snap = self._take_snapshot()
        nid, zone, idx_s = pred_id.split("|")
        idx = int(idx_s)
        if nid not in self.queries and "::cte::" not in nid:
            removed_sql = self.staging_filters.get(nid, []).pop(idx)
            self._record_graph_action(f"Удалён фильтр стейджинга [{removed_sql}] из '{nid}'", snap)
            self.last_action_log = f"🗑️ Фильтр стейджинга [{removed_sql}] удалён из '{nid}'."
            return self.build_graph_state()

        owner, sub_cte = self.parse_node_id(nid)
        root_ast, sel = self.get_select_node(owner, sub_cte)
        removed = self._pop_predicate_expr(sel, zone, idx)
        self.queries[owner] = self._format_ast(root_ast)
        self._record_graph_action(f"Удалено условие [{removed.sql(self.dialect)}] из {nid} ({zone})", snap)
        self.last_action_log = f"🗑️ Условие [{removed.sql(self.dialect)}] удалено из {nid} ({zone})."
        return self.build_graph_state()

    def _replace_predicate_expr(self, sel: exp.Select, zone: str, idx: int, new_expr: exp.Expression) -> None:
        if zone in ("WHERE", "HAVING"):
            ck = zone.lower()
            preds = split_and(sel.args.get(ck).this if sel.args.get(ck) else None)
            preds[idx] = new_expr
            cls = exp.Where if zone == "WHERE" else exp.Having
            sel.set(ck, cls(this=combine_and(preds)))
            return
        j_node = (sel.args.get("joins") or [])[int(zone.split("_")[1])]
        preds = split_and(j_node.args.get("on"))
        preds[idx] = new_expr
        j_node.set("on", combine_and(preds))

    def update_projection(self, node_id: str, proj_idx: int, expr_sql: str) -> Dict[str, Any]:
        ensure_engine_format_ast_cached(self)
        snap = self._take_snapshot()
        old_queries = dict(self.queries)
        owner, sub_cte = self.parse_node_id(node_id)
        root_ast, sel = self.get_select_node(owner, sub_cte)
        exprs = list(sel.expressions)
        exprs[proj_idx] = sqlglot.parse_one(expr_sql, read=self.dialect)
        sel.set("expressions", exprs)
        self.queries[owner] = self._format_ast(root_ast)
        self._validate_queries_or_rollback(node_id, old_queries)
        self._record_graph_action(f"Изменено поле SELECT #{proj_idx + 1} в '{node_id}' на [{expr_sql}]", snap)
        self.last_action_log = f"✏️ Поле #{proj_idx + 1} в '{node_id}' проверено и обновлено."
        return self.build_graph_state()

    def delete_projection(self, node_id: str, proj_idx: int) -> Dict[str, Any]:
        ensure_engine_format_ast_cached(self)
        snap = self._take_snapshot()
        owner, sub_cte = self.parse_node_id(node_id)
        root_ast, sel = self.get_select_node(owner, sub_cte)
        exprs = list(sel.expressions)
        if len(exprs) <= 1:
            raise ValueError("В SELECT должна оставаться хотя бы одна колонка!")
        removed = exprs.pop(proj_idx)
        sel.set("expressions", exprs)
        self.queries[owner] = self._format_ast(root_ast)
        self._record_graph_action(f"Удалено поле [{removed.sql(self.dialect)}] из SELECT '{node_id}'", snap)
        self.last_action_log = f"🗑️ Поле [{removed.sql(self.dialect)}] удалено из '{node_id}'."
        return self.build_graph_state()

    def add_projection(self, node_id: str, expr_sql: str) -> Dict[str, Any]:
        ensure_engine_format_ast_cached(self)
        snap = self._take_snapshot()
        old_queries = dict(self.queries)
        owner, sub_cte = self.parse_node_id(node_id)
        root_ast, sel = self.get_select_node(owner, sub_cte)
        parsed = sqlglot.parse_one(expr_sql, read=self.dialect)
        sel.append("expressions", parsed)
        self.queries[owner] = self._format_ast(root_ast)
        self._validate_queries_or_rollback(node_id, old_queries)
        self._record_graph_action(f"Добавлено поле [{parsed.sql(self.dialect)}] в SELECT '{node_id}'", snap)
        self.last_action_log = f"➕ Поле [{parsed.sql(self.dialect)}] проверено и добавлено в '{node_id}'."
        return self.build_graph_state()

    def change_join_type(self, node_id: str, join_idx: int, new_join_type: str) -> Dict[str, Any]:
        ensure_engine_format_ast_cached(self)
        snap = self._take_snapshot()
        owner, sub_cte = self.parse_node_id(node_id)
        root_ast, sel = self.get_select_node(owner, sub_cte)
        j_node = (sel.args.get("joins") or [])[join_idx]
        j_up = new_join_type.upper().strip()
        if j_up == "CROSS JOIN":
            j_node.set("side", None)
            j_node.set("kind", "CROSS")
            if j_node.args.get("on"):
                for p in split_and(j_node.args.get("on")):
                    if not isinstance(p, exp.Boolean):
                        self._append_predicate_expr(sel, "WHERE", p)
                j_node.set("on", None)
        elif j_up in ("LEFT JOIN", "RIGHT JOIN", "FULL JOIN"):
            j_node.set("side", j_up.split()[0])
            j_node.set("kind", None)
            if not j_node.args.get("on"):
                j_node.set("on", exp.true())
        else:
            j_node.set("side", None)
            j_node.set("kind", "INNER")
            if not j_node.args.get("on"):
                j_node.set("on", exp.true())
        self.queries[owner] = self._format_ast(root_ast)
        self._record_graph_action(f"Изменён тип JOIN #{join_idx + 1} в '{node_id}' на {j_up}", snap)
        self.last_action_log = f"🔄 Тип JOIN в '{node_id}' изменён на {j_up}."
        return self.build_graph_state()

    def evaluate_all_drop_zones(self, pred_id: str) -> Dict[str, Dict[str, str]]:
        return evaluate_drop_zones_for_predicate(self, pred_id, self.build_graph_state())

    @staticmethod
    def _pred_exists_in_expr_list(
        existing_preds: List[exp.Expression], candidate: exp.Expression, dialect: str
    ) -> bool:
        from engine.formatter.ast_guard import _compare_ast_nodes

        for ex_p in existing_preds:
            if _compare_ast_nodes(ex_p, candidate, dialect) is None:
                return True
        return False

    def _get_select_zone_preds(self, sel: exp.Select, zone: str) -> List[exp.Expression]:
        if zone in ("WHERE", "HAVING"):
            clause = sel.args.get(zone.lower())
            return split_and(clause.this if clause else None)
        if zone.startswith("JOIN_"):
            j_idx = int(zone.split("_")[1])
            joins = sel.args.get("joins") or []
            if 0 <= j_idx < len(joins):
                return [p for p in split_and(joins[j_idx].args.get("on")) if not isinstance(p, exp.Boolean)]
        return []

    def _make_duplicate_pred_response(
        self, state_before: Dict[str, Any], pred_sql: str, dst_nid: str, dst_z: str
    ) -> Dict[str, Any]:
        msg = f"ℹ️ Условие [{pred_sql}] уже присутствует в {dst_nid} ({dst_z}) — дубликат не добавлен."
        self.last_action_log = msg
        state_before["last_log"] = msg
        state_before["duplicate_skipped"] = True
        return state_before

    def _compute_duckdb_diff_warnings(
        self, exec_before: Dict[str, Any], exec_after: Dict[str, Any]
    ) -> List[str]:
        diff_warnings: List[str] = []
        for m_tbl in self.queries.keys():
            b_ex = exec_before.get(m_tbl) or {}
            a_ex = exec_after.get(m_tbl) or {}
            b_cnt, a_cnt = b_ex.get("count"), a_ex.get("count")
            if b_cnt is not None and a_cnt is not None and b_cnt != a_cnt:
                diff_warnings.append(f"в '{m_tbl}' число строк изменилось ({b_cnt} ➔ {a_cnt} стр.)")
            elif b_cnt and a_cnt and b_ex.get("rows") != a_ex.get("rows"):
                b_rows, a_rows = b_ex.get("rows") or [], a_ex.get("rows") or []
                if b_rows and a_rows:
                    common_k = sorted(set(b_rows[0].keys()) & set(a_rows[0].keys()))
                    row_sort_key = lambda d: tuple(str(d.get(k)) for k in common_k)
                    b_proj = sorted([{k: r.get(k) for k in common_k} for r in b_rows], key=row_sort_key)
                    a_proj = sorted([{k: r.get(k) for k in common_k} for r in a_rows], key=row_sort_key)
                    if b_proj != a_proj:
                        diff_warnings.append(f"в '{m_tbl}' изменился состав строк при том же количестве ({a_cnt} стр.)")
        return diff_warnings

    def move_predicate(
        self, pred_id: str, target_zone_key: str, copy_mode: bool = False
    ) -> Dict[str, Any]:
        ensure_engine_format_ast_cached(self)
        state_before = self.build_graph_state()
        verdict = evaluate_drop_zones_for_predicate(self, pred_id, state_before).get(target_zone_key)
        if not verdict or verdict["status"] in ("FORBIDDEN", "SAME"):
            raise ValueError(verdict["reason"] if verdict else "Недопустимая зона сброса")

        exec_before = state_before.get("execution") or {}
        snap = self._take_snapshot()
        src_nid, src_z, src_i = pred_id.split("|")
        dst_nid, dst_z = target_zone_key.split("|")
        src_is_stg = src_nid not in self.queries and "::cte::" not in src_nid
        dst_is_stg = dst_nid not in self.queries and "::cte::" not in dst_nid

        if src_is_stg:
            stg_list = self.staging_filters.get(src_nid, [])
            idx_i = int(src_i)
            if not (0 <= idx_i < len(stg_list)):
                raise ValueError("Фильтр стейджинга не найден.")
            old_sql = stg_list[idx_i]
            moved = sqlglot.parse_one(old_sql, read=self.dialect)
            dst_o, dst_c = self.parse_node_id(dst_nid)
            dst_root = sqlglot.parse_one(self.queries[dst_o], read=self.dialect)
            dst_sel = self._find_select_in_ast(dst_root, dst_c)
            d_als = extract_alias_map(dst_sel)
            p_al = next((al for al, m in d_als.items() if m["table"] == src_nid), src_nid)
            for col in moved.find_all(exp.Column):
                col.set("table", exp.to_identifier(p_al))
            new_sql = moved.sql(self.dialect)

            is_dup = self._pred_exists_in_expr_list(
                self._get_select_zone_preds(dst_sel, dst_z), moved, self.dialect
            )
            if is_dup and copy_mode:
                return self._make_duplicate_pred_response(state_before, new_sql, dst_nid, dst_z)

            if not copy_mode:
                stg_list.pop(idx_i)
            if not is_dup:
                self._append_predicate_expr(dst_sel, dst_z, moved)
                self.queries[dst_o] = self._format_ast(dst_root)

            step_verb = "📋 Скопировано в" if copy_mode else "➔ В"
            self.pred_lineage[f"{dst_nid}|{new_sql}"] = [
                f"Из стейджинга {src_nid}: {old_sql}",
                f"{step_verb} {dst_nid} ({dst_z}): {new_sql}",
            ]
            action_prefix = "Копирование фильтра из стейджинга" if copy_mode else "Вынос фильтра из стейджинга"
            self._record_graph_action(f"{action_prefix} {src_nid} в {dst_nid}: [{new_sql}]", snap)
            self.last_action_log = (
                f"📋 Фильтр скопирован из стейджинга в '{dst_nid}': [{new_sql}]"
                if copy_mode
                else f"✨ Фильтр вынесен из стейджинга в '{dst_nid}': [{new_sql}]"
            )
            return self.build_graph_state()

        src_o, src_c = self.parse_node_id(src_nid)
        root_ast = sqlglot.parse_one(self.queries[src_o], read=self.dialect)
        src_sel = self._find_select_in_ast(root_ast, src_c)
        if copy_mode:
            found_expr = self.get_predicate_expr(src_sel, src_z, int(src_i))
            if found_expr is None:
                raise ValueError("Условие не найдено.")
            moved = found_expr.copy()
        else:
            moved = self._pop_predicate_expr(src_sel, src_z, int(src_i))

        old_sql = moved.sql(self.dialect)
        prev_hist = list(
            self.pred_lineage.get(f"{src_nid}|{old_sql}", [])
            if copy_mode
            else self.pred_lineage.pop(f"{src_nid}|{old_sql}", [])
        )
        if not prev_hist:
            prev_hist.append(f"Исходно в {src_nid} ({src_z}): {old_sql}")

        if dst_is_stg:
            clean_moved = moved.copy()
            for col in clean_moved.find_all(exp.Column):
                col.set("table", None)
            new_sql = clean_moved.sql(self.dialect)

            existing_stg_exprs: List[exp.Expression] = []
            for raw_s in self.staging_filters.get(dst_nid, []):
                try:
                    existing_stg_exprs.append(sqlglot.parse_one(raw_s, read=self.dialect))
                except Exception:
                    continue
            is_dup = self._pred_exists_in_expr_list(existing_stg_exprs, clean_moved, self.dialect)
            if is_dup and copy_mode:
                return self._make_duplicate_pred_response(state_before, new_sql, dst_nid, dst_z)

            if not copy_mode:
                self.queries[src_o] = self._format_ast(root_ast)
            if not is_dup:
                self.staging_filters.setdefault(dst_nid, []).append(new_sql)

            step_verb = "📋 Скопировано в стейджинг" if copy_mode else "➔ В стейджинг"
            prev_hist.append(f"{step_verb} {dst_nid} (только песочница): {new_sql}")
            self.pred_lineage[f"{dst_nid}|{new_sql}"] = prev_hist

            action_msg = (
                f"Копирование в стейджинг {dst_nid}: [{new_sql}]"
                if copy_mode
                else f"Перенос в стейджинг {dst_nid}: [{new_sql}]"
            )
            state_after = self.build_graph_state()
            diff_warnings = self._compute_duckdb_diff_warnings(exec_before, state_after.get("execution") or {})
            if diff_warnings:
                action_msg += f" ⚠️ ВНИМАНИЕ (проверка DuckDB): {', '.join(diff_warnings)}!"
                op_lbl = "Копирование" if copy_mode else "Перенос"
                self.last_action_log = (
                    f"⚠️ {op_lbl} в стейджинг '{dst_nid}' изменило результат на данных: "
                    f"{', '.join(diff_warnings)}! (Нажмите ↩️ Undo для отката)"
                )
            else:
                self.last_action_log = (
                    f"🧪 Условие скопировано на стейджинг '{dst_nid}' (в финальный скрипт не идёт)."
                    if copy_mode
                    else f"🧪 Условие перенесено на стейджинг '{dst_nid}' (в финальный скрипт не идёт)."
                )
            self._record_graph_action(action_msg, snap)
            state_after["graph_history"] = [
                {"step": h["step"], "time": h["time"], "description": h["description"]}
                for h in reversed(self.graph_history)
            ]
            state_after["last_log"] = self.last_action_log
            return state_after

        dst_o, dst_c = self.parse_node_id(dst_nid)
        if src_nid == dst_nid:
            new_sql = moved.sql(self.dialect)
            is_dup = self._pred_exists_in_expr_list(
                self._get_select_zone_preds(src_sel, dst_z), moved, self.dialect
            )
            if is_dup and copy_mode:
                return self._make_duplicate_pred_response(state_before, new_sql, dst_nid, dst_z)
            if not is_dup:
                self._append_predicate_expr(src_sel, dst_z, moved)
            self.queries[src_o] = self._format_ast(root_ast)
        elif dst_o == src_o:
            dst_sel = self._find_select_in_ast(root_ast, dst_c)
            new_sql, is_dup, _ = self._apply_cross_node_rewrite(
                src_nid, src_sel, dst_nid, dst_sel, dst_z, moved, copy_mode=copy_mode
            )
            if is_dup and copy_mode:
                return self._make_duplicate_pred_response(state_before, new_sql, dst_nid, dst_z)
            self.queries[src_o] = self._format_ast(root_ast)
        else:
            dst_root = sqlglot.parse_one(self.queries[dst_o], read=self.dialect)
            dst_sel = self._find_select_in_ast(dst_root, dst_c)
            new_sql, is_dup, src_mutated = self._apply_cross_node_rewrite(
                src_nid, src_sel, dst_nid, dst_sel, dst_z, moved, copy_mode=copy_mode
            )
            if is_dup and copy_mode:
                return self._make_duplicate_pred_response(state_before, new_sql, dst_nid, dst_z)
            if not copy_mode or src_mutated:
                self.queries[src_o] = self._format_ast(root_ast)
            if not is_dup:
                self.queries[dst_o] = self._format_ast(dst_root)

        step_verb = "📋 Скопировано в" if copy_mode else "➔ В"
        prev_hist.append(f"{step_verb} {dst_nid} ({dst_z}): {new_sql}")
        self.pred_lineage[f"{dst_nid}|{new_sql}"] = prev_hist
        action_verb = "Копирование из" if copy_mode else "Перенос из"
        action_msg = f"{action_verb} {src_nid} ({src_z}): [{old_sql}] ➔ в {dst_nid} ({dst_z}): [{new_sql}]"

        state_after = self.build_graph_state()
        diff_warnings = self._compute_duckdb_diff_warnings(exec_before, state_after.get("execution") or {})

        if diff_warnings:
            warn_note = f" ⚠️ ВНИМАНИЕ (проверка DuckDB): {', '.join(diff_warnings)}!"
            action_msg += warn_note
            self.last_action_log = (
                f"⚠️ Копирование изменило результат на данных: {', '.join(diff_warnings)}! (Нажмите ↩️ Undo для отката)"
                if copy_mode
                else f"⚠️ Перенос изменил результат на данных: {', '.join(diff_warnings)}! (Нажмите ↩️ Undo для отката)"
            )
        else:
            self.last_action_log = (
                f"📋 Эквивалентное копирование (данные 1 в 1): {action_msg}"
                if copy_mode
                else f"✅ Эквивалентный перенос (данные 1 в 1): {action_msg}"
            )

        self._record_graph_action(action_msg, snap)
        state_after["graph_history"] = [
            {"step": h["step"], "time": h["time"], "description": h["description"]}
            for h in reversed(self.graph_history)
        ]
        state_after["last_log"] = self.last_action_log
        return state_after

    def _apply_cross_node_rewrite(
        self,
        s_nid: str,
        s_sel: exp.Select,
        d_nid: str,
        d_sel: exp.Select,
        d_z: str,
        moved: exp.Expression,
        copy_mode: bool = False,
    ) -> Tuple[str, bool, bool]:
        s_als = extract_alias_map(s_sel)
        d_short = d_nid.split("::cte::")[-1]
        if any(m["table"] == d_short for m in s_als.values()):
            rewritten, auto_c = rewrite_for_pushdown(moved, d_sel)
            target_z = d_z or auto_c
            new_sql = rewritten.sql(self.dialect)
            if self._pred_exists_in_expr_list(
                self._get_select_zone_preds(d_sel, target_z), rewritten, self.dialect
            ):
                return new_sql, True, False
            self._append_predicate_expr(d_sel, target_z, rewritten)
            if not copy_mode:
                still_used = {c.name.lower() for c in s_sel.find_all(exp.Column)}
                moved_cols = {c.name.lower() for c in moved.find_all(exp.Column)}
                auto_set = self.auto_added_cols.get(d_nid, set())
                to_clean = (moved_cols & auto_set) - still_used
                if to_clean:
                    kept = [p for p in d_sel.expressions if p.alias_or_name.lower() not in to_clean]
                    if kept:
                        d_sel.set("expressions", kept)
                    auto_set -= to_clean
            return new_sql, False, False
        else:
            d_als = extract_alias_map(d_sel)
            s_short = s_nid.split("::cte::")[-1]
            p_al = next((al for al, m in d_als.items() if m["table"] == s_short), s_short)
            preview_rewritten, _ = rewrite_for_pullup(moved, s_sel, p_al, mutate_child_select=False)
            if self._pred_exists_in_expr_list(
                self._get_select_zone_preds(d_sel, d_z), preview_rewritten, self.dialect
            ):
                return preview_rewritten.sql(self.dialect), True, False
            rewritten, added = rewrite_for_pullup(moved, s_sel, p_al, mutate_child_select=True)
            if added:
                self.auto_added_cols.setdefault(s_nid, set()).update(c.lower() for c in added)
            self._append_predicate_expr(d_sel, d_z, rewritten)
            return rewritten.sql(self.dialect), False, bool(added)

    def get_predicate_expr(self, sel: exp.Select, zone: str, idx: int) -> Optional[exp.Expression]:
        if zone in ("WHERE", "HAVING"):
            c = sel.args.get(zone.lower())
            preds = split_and(c.this if c else None)
            return preds[idx] if 0 <= idx < len(preds) else None
        j_idx = int(zone.split("_")[1])
        joins = sel.args.get("joins") or []
        return split_and(joins[j_idx].args.get("on"))[idx] if 0 <= j_idx < len(joins) else None

    def _pop_predicate_expr(self, sel: exp.Select, zone: str, idx: int) -> exp.Expression:
        if zone in ("WHERE", "HAVING"):
            ck = zone.lower()
            preds = split_and(sel.args.get(ck).this if sel.args.get(ck) else None)
            popped = preds.pop(idx)
            cls = exp.Where if zone == "WHERE" else exp.Having
            sel.set(ck, cls(this=combine_and(preds)) if preds else None)
            return popped
        jn = (sel.args.get("joins") or [])[int(zone.split("_")[1])]
        preds = split_and(jn.args.get("on"))
        popped = preds.pop(idx)
        jn.set("on", combine_and(preds) or exp.true())
        return popped

    def _append_predicate_expr(self, sel: exp.Select, zone: str, new_pred: exp.Expression) -> None:
        if zone in ("WHERE", "HAVING"):
            ck = zone.lower()
            preds = split_and(sel.args.get(ck).this if sel.args.get(ck) else None) + [new_pred]
            cls = exp.Where if zone == "WHERE" else exp.Having
            sel.set(ck, cls(this=combine_and(preds)))
            return
        jn = (sel.args.get("joins") or [])[int(zone.split("_")[1])]
        preds = [p for p in split_and(jn.args.get("on")) if not isinstance(p, exp.Boolean)] + [new_pred]
        jn.set("on", combine_and(preds))

    def toggle_predicate(self, pred_id: str) -> Dict[str, Any]:
        ensure_engine_format_ast_cached(self)
        snap = self._take_snapshot()
        nid, zone, idx_s = pred_id.split("|")
        idx = int(idx_s)

        if nid not in self.queries and "::cte::" not in nid:
            conds = self.staging_filters.get(nid, [])
            if not (0 <= idx < len(conds)):
                raise ValueError("Фильтр стейджинга не найден.")
            p_sql = conds[idx]
        else:
            owner, sub_cte = self.parse_node_id(nid)
            _, sel = self.get_select_node(owner, sub_cte)
            p_expr = self.get_predicate_expr(sel, zone, idx)
            if p_expr is None:
                raise ValueError("Условие не найдено.")
            p_sql = p_expr.sql(self.dialect)

        d_key = f"{nid}|{zone}|{p_sql}"
        if d_key in self.disabled_preds:
            self.disabled_preds.remove(d_key)
            action = f"Включено условие [{p_sql}] в {nid} ({zone})"
            self.last_action_log = f"☑️ {action}"
        else:
            self.disabled_preds.add(d_key)
            action = f"Временно отключено условие [{p_sql}] в {nid} ({zone})"
            self.last_action_log = f"⬜ {action}"

        self._record_graph_action(action, snap)
        return self.build_graph_state()

    def fix_not_in_null_trap(self, pred_id: str) -> Dict[str, Any]:
        """
        Quick Fix для ловушки NOT IN (SELECT col FROM ...):
        добавляет защиту `col IS NOT NULL` в WHERE подзапроса (и всех веток UNION внутри него),
        проверяет изменение результата в DuckDB и записывает шаг в историю Undo.
        """
        ensure_engine_format_ast_cached(self)
        state_before = self.build_graph_state()
        exec_before = state_before.get("execution") or {}
        snap = self._take_snapshot()

        parts = (pred_id or "").split("|")
        if len(parts) != 3:
            raise ValueError("Условие не найдено.")
        nid, zone, idx_s = parts
        idx = int(idx_s)
        if nid not in self.queries and "::cte::" not in nid:
            raise ValueError("Quick Fix NOT IN применим только к расчётным узлам и CTE.")

        owner, sub_cte = self.parse_node_id(nid)
        root_ast, sel = self.get_select_node(owner, sub_cte)
        p_expr = self.get_predicate_expr(sel, zone, idx)
        if p_expr is None:
            raise ValueError("Условие не найдено.")

        old_sql = p_expr.sql(self.dialect)
        modified = False
        added_guards: List[str] = []

        for not_node in list(p_expr.find_all(exp.Not)):
            if not isinstance(not_node.this, exp.In):
                continue
            sq = not_node.this.args.get("query")
            inner_q = sq.this if isinstance(sq, exp.Subquery) else sq
            if inner_q is None:
                continue

            sub_selects: List[exp.Select] = []
            if isinstance(inner_q, exp.Select):
                sub_selects = [inner_q]
            elif isinstance(inner_q, exp.Union):
                for s in inner_q.find_all(exp.Select):
                    if s.parent is None or isinstance(s.parent, (exp.Union, exp.Subquery)):
                        sub_selects.append(s)

            for sub_sel in sub_selects:
                if not sub_sel.expressions:
                    continue
                first_proj = sub_sel.expressions[0]
                col_expr = first_proj.this if isinstance(first_proj, exp.Alias) else first_proj
                if isinstance(col_expr, exp.Star) or (
                    isinstance(col_expr, exp.Column) and isinstance(col_expr.this, exp.Star)
                ):
                    continue

                guard_expr = sqlglot.parse_one(
                    f"{col_expr.sql(self.dialect)} IS NOT NULL", read=self.dialect
                )
                wc = sub_sel.args.get("where")
                existing_w = split_and(wc.this if wc else None)
                if self._pred_exists_in_expr_list(existing_w, guard_expr, self.dialect):
                    continue
                sub_sel.set("where", exp.Where(this=combine_and(existing_w + [guard_expr])))
                modified = True
                added_guards.append(f"{col_expr.sql(self.dialect)} IS NOT NULL")

        if not modified:
            raise ValueError("В условии не найден подзапрос NOT IN (SELECT ...) без проверки IS NOT NULL.")

        new_sql = p_expr.sql(self.dialect)
        self.queries[owner] = self._format_ast(root_ast)

        prev_hist = list(self.pred_lineage.pop(f"{nid}|{old_sql}", []))
        if not prev_hist:
            prev_hist.append(f"Исходно в {nid} ({zone}): {old_sql}")
        guards_str = ", ".join(added_guards)
        prev_hist.append(f"🛡️ Quick Fix NOT IN (+{guards_str}): {new_sql}")
        self.pred_lineage[f"{nid}|{new_sql}"] = prev_hist

        state_after = self.build_graph_state()
        exec_after = state_after.get("execution") or {}

        delta_notes: List[str] = []
        for m_tbl in self.queries.keys():
            b_cnt = (exec_before.get(m_tbl) or {}).get("count")
            a_cnt = (exec_after.get(m_tbl) or {}).get("count")
            if b_cnt is not None and a_cnt is not None and b_cnt != a_cnt:
                delta_notes.append(f"в '{m_tbl}' {b_cnt} ➔ {a_cnt} стр.")

        delta_suffix = f" (проверка DuckDB: {', '.join(delta_notes)})" if delta_notes else " (данные проверены в DuckDB)"
        action_msg = f"Quick Fix: добавлено [{guards_str}] в подзапрос NOT IN узла '{nid}'{delta_suffix}"
        self._record_graph_action(action_msg, snap)
        self.last_action_log = f"🛡️ {action_msg}"
        state_after["graph_history"] = [
            {"step": h["step"], "time": h["time"], "description": h["description"]}
            for h in reversed(self.graph_history)
        ]
        state_after["last_log"] = self.last_action_log
        return state_after