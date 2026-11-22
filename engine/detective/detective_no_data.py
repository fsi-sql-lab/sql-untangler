# Файл: engine/detective/detective_no_data.py
# -*- coding: utf-8 -*-
"""
Миксин Сыщика для Режима №1 («Почему нет данных в таблице X для условия Y»):
- Шаг 0: Прямая быстрая проверка SELECT COUNT(*) в самой целевой таблице до старта поиска по графу.
- Исключение ложных срабатываний на чистом LEFT JOIN (LEFT JOIN без WHERE не может отсечь строки левой таблицы).
- Точное разделение полной потери на JOIN (cnt_after_joins == 0) и потери выживших после JOIN строк на WHERE
  (при широком условии поиска не обвиняет INNER JOIN в полном отсечении и не прыгает по выжившему ключу).
- Вывод фактических значений полей погибшей строки рядом с виновным WHERE (включая явную диагностику ловушки NULL).
- Двусторонний рекурсивный «Прыжок по ключу связки (Bidirectional Join Key Pivot)» с поддержкой выражений
  (CASE WHEN / COALESCE / функций) в условии JOIN ON!
- Заполнение структурированных метаданных culprit_details для поповера Quick Fix (в 2 клика).
"""

from decimal import Decimal
from typing import Any, Dict, List, Optional, Set, Tuple
import sqlglot
from sqlglot import exp

from engine.analysis.query_linter import _check_subquery_has_null
from engine.core.dialect_adapter import to_duckdb_sql
from engine.core.predicate_rules import (
    build_projection_maps,
    extract_alias_map,
    find_cols_in_current_scope,
    split_and,
)
from engine.core.script_parser import get_full_table_name
from engine.detective.detective_window_and_subq import (
    explain_subquery_filter_loss,
    explain_window_filter_loss,
)


class DetectiveNoDataMixin:
    @staticmethod
    def _is_pure_left_join(jn: exp.Join) -> bool:
        """Возвращает True для обычного LEFT [OUTER] JOIN (который сохраняет все строки левой таблицы)."""
        side = (jn.side or "").upper()
        kind = (jn.kind or "").upper()
        return side == "LEFT" and "SEMI" not in kind and "ANTI" not in kind

    @staticmethod
    def _unwrap_parens(expr: Optional[exp.Expression]) -> Optional[exp.Expression]:
        curr = expr
        while isinstance(curr, exp.Paren) and curr.this is not None:
            curr = curr.this
        return curr

    def investigate_why_no_data(
        self, state: Dict[str, Any], target_node: str, condition_sql: str
    ) -> Dict[str, Any]:
        nodes = state.get("nodes") or {}
        if not target_node or target_node not in nodes:
            raise ValueError("Выберите целевую таблицу из списка!")
        if not condition_sql:
            raise ValueError("Введите валидное условие фильтрации (например: order_id = 102)!")

        cond_ast = self.parse_condition_ast(condition_sql)

        edges = state.get("edges") or []
        upstream_ids = self._get_upstream_subgraph(target_node, edges)
        con = self._prepare_duckdb_con(state, upstream_ids=upstream_ids)
        try:
            return self._trace_no_data_on_con(
                con, state, target_node, condition_sql, cond_ast, depth=0
            )
        finally:
            con.close()

    def _direct_check_node_count(
        self, con: Any, node: Dict[str, Any], cond_expr: exp.Expression
    ) -> Optional[int]:
        tbl_ref = node["sub_cte"] if node["node_type"] == "cte" else node["owner_table"]
        clean_c = cond_expr.copy()
        for col in clean_c.find_all(exp.Column):
            col.set("table", None)

        try:
            cnt = con.execute(
                f"SELECT COUNT(*) FROM {tbl_ref} WHERE {clean_c.sql('duckdb')}"
            ).fetchone()[0]
            return int(cnt)
        except Exception:
            pass

        if node["node_type"] != "staging":
            pre_cnt = self._eval_cond_inside_node_pre_group(con, node, clean_c)
            if pre_cnt is not None:
                return int(pre_cnt)

        return None

    def _get_total_rows_in_duck(self, con: Any, node: Dict[str, Any]) -> int:
        tbl_ref = node["sub_cte"] if node["node_type"] == "cte" else node["owner_table"]
        try:
            return int(con.execute(f"SELECT COUNT(*) FROM {tbl_ref}").fetchone()[0])
        except Exception:
            return 0

    def _trace_no_data_on_con(
        self,
        con: Any,
        state: Dict[str, Any],
        target_node: str,
        condition_sql: str,
        cond_ast: exp.Expression,
        depth: int = 0,
    ) -> Dict[str, Any]:
        nodes = state.get("nodes") or {}
        edges = state.get("edges") or []
        upstream_ids = self._get_upstream_subgraph(target_node, edges)
        ordered = [
            n for n in self.eng._topological_node_order(nodes, edges)
            if n["node_id"] in upstream_ids
        ]

        clean_base_cond = cond_ast.copy()
        for c in clean_base_cond.find_all(exp.Column):
            c.set("table", None)

        # ШАГ 0: Прямая проверка целевой таблицы до старта обхода
        direct_target_cnt = self._direct_check_node_count(
            con, nodes[target_node], clean_base_cond
        )

        cond_by_node = self._build_edge_specific_conditions(
            target_node, cond_ast, ordered, edges, con
        )

        base_req_cols = {c.name.lower() for c in find_cols_in_current_scope(clean_base_cond)}
        for n in ordered:
            nid = n["node_id"]
            if nid in cond_by_node:
                continue
            tbl_ref = n["sub_cte"] if n["node_type"] == "cte" else n["owner_table"]
            tbl_cols = self._get_table_cols_in_duck(con, tbl_ref)
            if base_req_cols and base_req_cols.issubset(tbl_cols):
                cond_by_node[nid] = clean_base_cond.copy()
            elif n["node_type"] != "staging":
                owner, sub_cte = self.eng.parse_node_id(nid)
                branches = self._get_node_select_branches(owner, sub_cte)
                if branches and self._map_cond_to_select_scope(clean_base_cond, branches[0], con) is not None:
                    cond_by_node[nid] = clean_base_cond.copy()

        node_badges: Dict[str, Dict[str, Any]] = {}
        culprit_preds: List[str] = []
        culprit_joins: List[str] = []
        culprit_details: Dict[str, Dict[str, Any]] = {}
        row_counts: Dict[str, int] = {}
        drop_events: List[Tuple[str, str]] = []
        partial_events: List[Tuple[str, str]] = []

        for n in ordered:
            nid = n["node_id"]
            if nid not in cond_by_node:
                continue
            adapted_cond = cond_by_node[nid]
            req_cols = {c.name.lower() for c in find_cols_in_current_scope(adapted_cond)}
            tbl_ref = n["sub_cte"] if n["node_type"] == "cte" else n["owner_table"]
            tbl_cols = self._get_table_cols_in_duck(con, tbl_ref)

            cnt: Optional[int] = None
            unprojected_col_note = False

            if req_cols.issubset(tbl_cols):
                try:
                    cnt = int(
                        con.execute(
                            f"SELECT COUNT(*) FROM {tbl_ref} WHERE {adapted_cond.sql('duckdb')}"
                        ).fetchone()[0]
                    )
                except Exception:
                    cnt = self._direct_check_node_count(con, n, adapted_cond)
            elif n["node_type"] != "staging":
                cnt = self._eval_cond_inside_node_pre_group(con, n, adapted_cond)
                if cnt is not None:
                    unprojected_col_note = True

            if cnt is None and nid == target_node and direct_target_cnt is not None:
                cnt = direct_target_cnt

            if cnt is None:
                continue

            row_counts[nid] = cnt
            direct_parents = [e["from"] for e in edges if e["to"] == nid]
            evaluated_parents = [row_counts[p] for p in direct_parents if p in row_counts]
            max_parent_cnt = max(evaluated_parents, default=0)

            born_in_this_node = bool(direct_parents and not evaluated_parents)
            raw_parent_total = (
                max((self._get_total_rows_in_duck(con, nodes[p]) for p in direct_parents if p in nodes), default=0)
                if born_in_this_node
                else 0
            )

            if n["node_type"] == "staging" and cnt == 0:
                stg_reason, stg_k_preds = self._check_staging_filter_killer(con, nid, adapted_cond)
                if stg_k_preds:
                    culprit_preds.extend(stg_k_preds)
                    for skp in stg_k_preds:
                        culprit_details[skp] = {
                            "reason": stg_reason,
                            "kind": "staging_filter",
                            "culprit_table": nid,
                        }
                    node_badges[nid] = {
                        "status": "dropped_here",
                        "badge": "🔴 ОТСЕЧЕНО В СТЕЙДЖИНГЕ (0 стр.)",
                        "detail": stg_reason,
                    }
                    drop_events.append(
                        (
                            nid,
                            f"🎯 Данные по условию [{condition_sql}] отсечены фильтром песочницы на стейджинге «{n['title']}»! {stg_reason}",
                        )
                    )
                    continue

            if cnt > 0:
                has_group = bool(n.get("group_by"))
                is_union_node = (n.get("union_branches") or 0) > 1
                if n["node_type"] != "staging" and not has_group and not is_union_node and max_parent_cnt > cnt:
                    reason, k_preds, k_joins, _ = self._find_exact_killer_independent(
                        con,
                        n,
                        adapted_cond,
                        is_partial_loss=True,
                        culprit_details_out=culprit_details,
                    )
                    if k_preds or k_joins:
                        culprit_preds.extend(k_preds)
                        culprit_joins.extend(k_joins)
                        dropped_n = max_parent_cnt - cnt
                        node_badges[nid] = {
                            "status": "dup_propagated",
                            "badge": f"🟠 Урезано: {max_parent_cnt} ➔ {cnt} стр. (-{dropped_n})",
                            "detail": f"Часть записей ({dropped_n} из {max_parent_cnt}) отсечена здесь: {reason}",
                        }
                        partial_events.append(
                            (
                                nid,
                                f"⚠️ Частичная потеря данных: в узле «{n['title']}» отсечено "
                                f"{dropped_n} из {max_parent_cnt} стр. (осталось {cnt} стр.)! {reason}",
                            )
                        )
                        continue

                if unprojected_col_note:
                    missing_c = ", ".join(sorted(req_cols - tbl_cols))
                    node_badges[nid] = {
                        "status": "alive",
                        "badge": f"🟢 Участвует ({cnt} стр., агрегировано)",
                        "detail": (
                            f"Запись проходит фильтры узла ({cnt} стр.), но само поле [{missing_c}] "
                            f"свёрнуто в GROUP BY / не выведено в SELECT."
                        ),
                    }
                else:
                    node_badges[nid] = {
                        "status": "alive",
                        "badge": f"🟢 Найдено: {cnt} стр.",
                        "detail": f"В узле '{n['title']}' проходит {cnt} стр. (условие: {adapted_cond.sql(self.dialect)})",
                    }
            else:
                was_alive = (max_parent_cnt > 0) or (born_in_this_node and raw_parent_total > 0)
                if was_alive and n["node_type"] != "staging":
                    reason, k_preds, k_joins, from_was_empty = self._find_exact_killer_independent(
                        con,
                        n,
                        adapted_cond,
                        is_partial_loss=False,
                        culprit_details_out=culprit_details,
                    )
                    if from_was_empty and not k_preds and not k_joins and not born_in_this_node:
                        node_badges[nid] = {
                            "status": "absent",
                            "badge": "⚪ 0 стр. (нет в источнике FROM)",
                            "detail": reason or "Запись отсутствует в основной входной таблице FROM этого узла.",
                        }
                        continue

                    culprit_preds.extend(k_preds)
                    culprit_joins.extend(k_joins)
                    node_badges[nid] = {
                        "status": "dropped_here",
                        "badge": "🔴 ПОТЕРЯНО ЗДЕСЬ (0 стр.)",
                        "detail": reason,
                    }

                    ev_msg = (
                        f"🎯 Данные по условию [{condition_sql}] полностью отсечены "
                        f"в узле «{n['title']}»! {reason}"
                    )
                    if k_joins and depth < 3:
                        first_j_idx = int(k_joins[0].split("JOIN_")[1])
                        _, f_sel = self.eng.get_select_node(n["owner_table"], n["sub_cte"])
                        pivot_note = self._try_join_key_pivot(
                            con,
                            state,
                            nid,
                            f_sel,
                            first_j_idx,
                            adapted_cond,
                            node_badges,
                            culprit_preds,
                            culprit_joins,
                            culprit_details=culprit_details,
                            depth=depth,
                        )
                        if pivot_note:
                            ev_msg += pivot_note
                    drop_events.append((nid, ev_msg))
                else:
                    node_badges[nid] = {
                        "status": "absent",
                        "badge": "⚪ 0 стр.",
                        "detail": "Запись отсутствует на входе этого узла.",
                    }

        final_target_cnt = (
            direct_target_cnt
            if (direct_target_cnt is not None and direct_target_cnt > 0)
            else row_counts.get(target_node, 0)
        )

        if final_target_cnt > 0:
            if target_node not in node_badges or node_badges[target_node].get("status") == "absent":
                node_badges[target_node] = {
                    "status": "alive",
                    "badge": f"🟢 Найдено: {final_target_cnt} стр.",
                    "detail": f"Прямая проверка SELECT по '{nodes[target_node]['title']}' вернула {final_target_cnt} стр.",
                }
            if partial_events:
                verdict_text = partial_events[0][1]
            elif drop_events:
                verdict_text = (
                    f"✅ В целевой таблице «{nodes[target_node]['title']}» записи по условию [{condition_sql}] ЕСТЬ "
                    f"(найдено: {final_target_cnt} стр.)! (Примечание по параллельной ветке: {drop_events[0][1]})"
                )
            else:
                verdict_text = (
                    f"✅ В целевой таблице «{nodes[target_node]['title']}» записи по условию [{condition_sql}] ЕСТЬ "
                    f"(найдено: {final_target_cnt} стр., потерь не обнаружено)!"
                )
        else:
            if drop_events:
                verdict_text = drop_events[0][1]
            elif partial_events:
                verdict_text = partial_events[0][1]
            else:
                if not row_counts and depth == 0:
                    t_ref = (
                        nodes[target_node]["sub_cte"]
                        if nodes[target_node]["node_type"] == "cte"
                        else nodes[target_node]["owner_table"]
                    )
                    avail_c = sorted(self._get_table_cols_in_duck(con, t_ref))
                    raise ValueError(
                        f"Колонки из условия [{condition_sql}] не найдены в таблице «{nodes[target_node]['title']}».\n"
                        f"Доступные поля: {', '.join(avail_c)}"
                    )
                verdict_text = (
                    f"⚠️ Записи с условием [{condition_sql}] изначально отсутствуют "
                    f"во входных таблицах-источниках (0 строк)."
                )

        return {
            "mode": "why_no_data",
            "target_node": target_node,
            "verdict": verdict_text,
            "node_badges": node_badges,
            "culprit_preds": culprit_preds,
            "culprit_joins": culprit_joins,
            "culprit_details": culprit_details,
        }

    def _try_join_key_pivot(
        self,
        con: Any,
        state: Dict[str, Any],
        failed_nid: str,
        failed_sel: exp.Select,
        failed_join_idx: int,
        adapted_cond: exp.Expression,
        node_badges: Dict[str, Dict[str, Any]],
        culprit_preds: List[str],
        culprit_joins: List[str],
        culprit_details: Optional[Dict[str, Dict[str, Any]]] = None,
        depth: int = 0,
    ) -> Optional[str]:
        """
        Двусторонний прыжок по ключу связки (Bidirectional Join Key Pivot):
        - Поддерживает как простые колонки, так и выражения (CASE WHEN / COALESCE / функции) в условии ON!
        - Направление 1 (Left ➔ Right): вычисляет выражение или колонку левой стороны в DuckDB
          на строках, не сджойнившихся с правой таблицей target_j, и ищет полученный ключ в правой ветке.
        - Направление 2 (Right ➔ Left): запись есть в правой таблице target_j,
          но для её ключа нет строк в левой таблице FROM.
        """
        nodes = state.get("nodes") or {}
        joins = failed_sel.args.get("joins") or []
        if not (0 <= failed_join_idx < len(joins)):
            return None

        target_j = joins[failed_join_idx]
        if not isinstance(target_j.this, exp.Table):
            return None

        right_tbl_short = get_full_table_name(target_j.this)
        right_alias = (target_j.this.alias or target_j.this.name).lower()
        owner = nodes[failed_nid]["owner_table"]
        right_nid = (
            f"{owner}::cte::{right_tbl_short}"
            if f"{owner}::cte::{right_tbl_short}" in nodes
            else right_tbl_short
        )
        if right_nid not in nodes:
            return None

        # Собираем верхнеуровневые равенства из ON (не заходя внутрь CASE WHEN):
        # кортеж: (left_expr, right_col_name, right_col_expr, left_label, left_col_name_if_simple)
        pivots: List[Tuple[exp.Expression, str, exp.Column, str, str]] = []
        for top_pred in split_and(target_j.args.get("on")):
            unwrapped = self._unwrap_parens(top_pred)
            if not isinstance(unwrapped, exp.EQ):
                continue
            lhs = self._unwrap_parens(unwrapped.left)
            rhs = self._unwrap_parens(unwrapped.right)
            if lhs is None or rhs is None:
                continue

            lhs_cols = list(find_cols_in_current_scope(lhs))
            rhs_cols = list(find_cols_in_current_scope(rhs))
            lhs_als = {(c.table or "").lower() for c in lhs_cols if c.table}
            rhs_als = {(c.table or "").lower() for c in rhs_cols if c.table}

            if (
                isinstance(rhs, exp.Column)
                and (rhs.table or "").lower() == right_alias
                and lhs_cols
                and right_alias not in lhs_als
            ):
                l_expr = lhs.copy()
                r_col = rhs.copy()
                l_lbl = l_expr.name.lower() if isinstance(l_expr, exp.Column) else l_expr.sql(self.dialect)
                l_simple = l_expr.name.lower() if isinstance(l_expr, exp.Column) else ""
                pivots.append((l_expr, r_col.name.lower(), r_col, l_lbl, l_simple))
            elif (
                isinstance(lhs, exp.Column)
                and (lhs.table or "").lower() == right_alias
                and rhs_cols
                and right_alias not in rhs_als
            ):
                l_expr = rhs.copy()
                r_col = lhs.copy()
                l_lbl = l_expr.name.lower() if isinstance(l_expr, exp.Column) else l_expr.sql(self.dialect)
                l_simple = l_expr.name.lower() if isinstance(l_expr, exp.Column) else ""
                pivots.append((l_expr, r_col.name.lower(), r_col, l_lbl, l_simple))

        if not pivots:
            return None

        probe_left_sel = exp.Select().from_(
            failed_sel.args.get("from_") or failed_sel.args.get("from")
        )
        for prev_j in joins[:failed_join_idx]:
            j_copy = prev_j.copy()
            # Не ослабляем чистый LEFT JOIN до FULL JOIN
            if "CROSS" not in (j_copy.kind or "").upper() and not self._is_pure_left_join(j_copy):
                j_copy.set("side", "FULL")
                j_copy.set("kind", None)
            probe_left_sel.append("joins", j_copy)

        probe_alias_map = extract_alias_map(probe_left_sel)
        inner_cond = self._map_cond_to_select_scope(adapted_cond, failed_sel, con)
        if inner_cond is None:
            inner_cond = adapted_cond.copy()

        first_l_expr = pivots[0][0]
        first_l_cols = list(find_cols_in_current_scope(first_l_expr))
        l_al = next(
            ((c.table or "").lower() for c in first_l_cols if c.table and (c.table or "").lower() in probe_alias_map),
            (first_l_cols[0].table or "").lower() if first_l_cols else "",
        )
        left_src_short = (
            probe_alias_map[l_al]["table"]
            if l_al in probe_alias_map
            else (next(iter(probe_alias_map.values()))["table"] if len(probe_alias_map) == 1 else "")
        )
        left_src_nid = (
            f"{owner}::cte::{left_src_short}"
            if f"{owner}::cte::{left_src_short}" in nodes
            else left_src_short
        )

        cond_aliases = {c.table.lower() for c in find_cols_in_current_scope(inner_cond) if c.table}
        cond_uses_right = right_alias in cond_aliases

        row = None
        pivot_direction = "L2R"

        if not cond_uses_right:
            proj_exprs = [
                exp.alias_(l_e.copy(), f"__piv_{i}")
                for i, (l_e, _, _, _, _) in enumerate(pivots)
            ]
            # Сначала ищем именно ту строку левой таблицы, которая НЕ сджойнилась с target_j
            probe_unmatched = probe_left_sel.copy()
            j_left_check = target_j.copy()
            j_left_check.set("side", "LEFT")
            j_left_check.set("kind", None)
            probe_unmatched.append("joins", j_left_check)
            probe_unmatched.set("expressions", [p.copy() for p in proj_exprs])
            unmatched_w = exp.and_(
                inner_cond.copy(),
                exp.Is(this=pivots[0][2].copy(), expression=exp.Null()),
            )
            probe_unmatched.set("where", exp.Where(this=unmatched_w))
            probe_unmatched.set("limit", exp.Limit(expression=exp.Literal.number(1)))
            try:
                row = con.execute(to_duckdb_sql(probe_unmatched, self.dialect)).fetchone()
            except Exception:
                row = None

            if not row:
                probe_fallback = probe_left_sel.copy()
                probe_fallback.set("expressions", proj_exprs)
                probe_fallback.set("where", exp.Where(this=inner_cond.copy()))
                probe_fallback.set("limit", exp.Limit(expression=exp.Literal.number(1)))
                try:
                    row = con.execute(to_duckdb_sql(probe_fallback, self.dialect)).fetchone()
                except Exception:
                    row = None

        # Реверсивный прыжок Right ➔ Left (если условие задано на правую таблицу и левая сторона — простые колонки)
        if not row and left_src_nid in nodes and all(bool(p[4]) for p in pivots):
            probe_right_sel = exp.Select().from_(target_j.this.copy())
            probe_right_sel.set("expressions", [r_col.copy() for _, _, r_col, _, _ in pivots])
            probe_right_sel.set("where", exp.Where(this=inner_cond.copy()))
            probe_right_sel.set("limit", exp.Limit(expression=exp.Literal.number(1)))
            try:
                row = con.execute(to_duckdb_sql(probe_right_sel, self.dialect)).fetchone()
                if row:
                    pivot_direction = "R2L"
            except Exception:
                row = None

        if not row:
            return None

        if pivot_direction == "L2R":
            provider_nid = left_src_nid
            provider_title = nodes[left_src_nid]["title"] if left_src_nid in nodes else left_src_short
            missing_nid = right_nid
            missing_title = nodes[right_nid]["title"]
            key_pairs = [(l_lbl, r_col_n) for _, r_col_n, _, l_lbl, _ in pivots]
        else:
            provider_nid = right_nid
            provider_title = nodes[right_nid]["title"]
            missing_nid = left_src_nid
            missing_title = nodes[left_src_nid]["title"] if left_src_nid in nodes else left_src_short
            key_pairs = [(r_c.name.lower(), l_simple) for _, _, r_c, _, l_simple in pivots]

        # Случай А: Ключ связки (или результат вычисления выражения CASE WHEN) равен NULL
        if any(v is None for v in row):
            null_cols = [
                f"{src_k} = NULL"
                for idx, (src_k, _) in enumerate(key_pairs)
                if row[idx] is None
            ]
            null_str = ", ".join(null_cols)
            if provider_nid in nodes:
                node_badges[provider_nid] = {
                    "status": "dup_propagated",
                    "badge": f"⚠️ Пустой ключ JOIN: {null_str}",
                    "detail": (
                        f"В таблице '{provider_title}' для этой записи [{null_str}], "
                        f"поэтому INNER JOIN с '{missing_title}' отсекает строку!"
                    ),
                }
            node_badges[missing_nid] = {
                "status": "absent",
                "badge": "⚪ Не сджойнилось (ключ NULL)",
                "detail": f"Из '{provider_title}' пришёл [{null_str}] — сравнение с NULL в ON всегда ложно.",
            }
            if culprit_details is not None:
                j_key = f"{failed_nid}|JOIN_{failed_join_idx}"
                culprit_details[j_key] = {
                    "reason": f"Поле связки [{null_str}] в «{provider_title}» равно NULL — INNER JOIN с «{missing_title}» отсекает строку.",
                    "kind": "join_null_key",
                    "culprit_table": provider_nid if provider_nid in nodes else missing_nid,
                }
            return (
                f" ➔ 🔗 Причина в «{provider_title}»: поле связки [{null_str}] "
                f"(пустой ключ NULL не соединяется с «{missing_title}»)"
            )

        # Случай Б: Ключ вычислен (например acc_id = 888), ищем его в противоположной ветке!
        target_cond_parts: List[str] = []
        provider_kv_parts: List[str] = []
        for idx, (src_k, dst_k) in enumerate(key_pairs):
            val = row[idx]
            val_sql = (
                str(val)
                if isinstance(val, (int, float, Decimal))
                else f"'{str(val).replace(chr(39), chr(39) * 2)}'"
            )
            target_cond_parts.append(f"{dst_k} = {val_sql}")
            if src_k == dst_k:
                provider_kv_parts.append(f"{dst_k} = {val_sql}")
            else:
                provider_kv_parts.append(f"{dst_k} ({src_k}) = {val_sql}")

        pivoted_cond_str = " AND ".join(target_cond_parts)
        provider_kv_str = ", ".join(provider_kv_parts)

        if provider_nid in nodes:
            node_badges[provider_nid] = {
                "status": "dup_propagated",
                "badge": f"🔗 Ключ для JOIN: {pivoted_cond_str}",
                "detail": f"В '{provider_title}' вычислен ключ [{provider_kv_str}], ищем [{pivoted_cond_str}] в '{missing_title}'.",
            }

        try:
            pivoted_expr = sqlglot.parse_one(pivoted_cond_str, read=self.dialect)
        except Exception:
            return None

        sub_res = self._trace_no_data_on_con(
            con, state, missing_nid, pivoted_cond_str, pivoted_expr, depth=depth + 1
        )
        for s_nid, s_badge in (sub_res.get("node_badges") or {}).items():
            s_copy = dict(s_badge)
            if s_copy.get("status") == "dropped_here":
                s_copy["badge"] = f"🔗 Ключ JOIN [{pivoted_cond_str}] отсечён здесь!"
            elif s_nid == missing_nid and s_copy.get("status") == "absent":
                s_copy["status"] = "dropped_here"
                s_copy["badge"] = f"🔴 Нет ключа [{pivoted_cond_str}] (0 стр.)"
                s_copy["detail"] = (
                    f"В узле '{missing_title}' отсутствует запись со значением [{pivoted_cond_str}], "
                    f"пришедшим из '{provider_title}'!"
                )
            node_badges[s_nid] = s_copy

        for cp in sub_res.get("culprit_preds") or []:
            if cp not in culprit_preds:
                culprit_preds.append(cp)
        for cj in sub_res.get("culprit_joins") or []:
            if cj not in culprit_joins:
                culprit_joins.append(cj)
        if culprit_details is not None:
            for ck, cv in (sub_res.get("culprit_details") or {}).items():
                culprit_details.setdefault(ck, cv)
            j_key = f"{failed_nid}|JOIN_{failed_join_idx}"
            culprit_details[j_key] = {
                "reason": f"В «{missing_title}» нет пары для ключа [{pivoted_cond_str}] из «{provider_title}».",
                "kind": "join_no_match",
                "culprit_table": missing_nid,
            }

        return (
            f" ➔ 🔗 Прыжок по ключу из «{provider_title}» [{provider_kv_str}] "
            f"в ветку «{missing_title}»: {sub_res.get('verdict', '')}"
        )

    def _format_killed_row_values_for_where(
        self,
        con: Any,
        raw_sel: exp.Select,
        source_sel: exp.Select,
        inner_cond: Optional[exp.Expression],
        where_pred: exp.Expression,
    ) -> str:
        """
        Извлекает из входной выборки узла (до срабатывания WHERE) фактические значения колонок,
        участвующих в убившем предикате where_pred.
        Если значение равно NULL, добавляет явное предупреждение про UNKNOWN/FALSE.
        """
        raw_cols = list(find_cols_in_current_scope(where_pred))
        if not raw_cols:
            return ""

        out_to_in, _ = build_projection_maps(raw_sel)
        alias_map = extract_alias_map(source_sel)
        all_phys_cols: Set[str] = set()
        for meta in alias_map.values():
            all_phys_cols |= self._get_table_cols_in_duck(con, meta["table"])

        uniq_cols: List[Tuple[str, exp.Expression]] = []
        seen_keys: Set[str] = set()
        for c in raw_cols:
            c_name = (c.name or "").lower()
            if not c_name:
                continue
            t_al = (c.table or "").lower()
            k = f"{t_al}.{c_name}" if t_al else c_name
            if k in seen_keys:
                continue
            seen_keys.add(k)

            if not t_al and c_name in out_to_in and c_name not in all_phys_cols:
                expr_to_eval = out_to_in[c_name].copy()
            else:
                expr_to_eval = c.copy()
            uniq_cols.append((c_name, expr_to_eval))

        if not uniq_cols:
            return ""

        projs = [
            exp.alias_(expr_e, f"__kval_{idx}")
            for idx, (_, expr_e) in enumerate(uniq_cols)
        ]

        not_p = exp.Not(
            this=exp.Coalesce(
                this=exp.Paren(this=where_pred.copy()),
                expressions=[exp.false()],
            )
        )
        killed_where = exp.and_(inner_cond.copy(), not_p) if inner_cond is not None else not_p

        row = None
        for cand_w in (killed_where, inner_cond):
            if cand_w is None:
                continue
            q = source_sel.copy()
            q.set("expressions", [p.copy() for p in projs])
            q.set("where", exp.Where(this=cand_w.copy()))
            q.set("limit", exp.Limit(expression=exp.Literal.number(1)))
            try:
                row = con.execute(to_duckdb_sql(q, self.dialect)).fetchone()
                if row:
                    break
            except Exception:
                row = None

        if not row:
            return ""

        pairs: List[str] = []
        has_null = False
        for idx, (c_name, _) in enumerate(uniq_cols):
            v = row[idx]
            if v is None:
                has_null = True
                pairs.append(f"{c_name} = NULL")
            elif isinstance(v, bool):
                pairs.append(f"{c_name} = {v}")
            elif isinstance(v, (int, float, Decimal)):
                pairs.append(f"{c_name} = {v}")
            else:
                pairs.append(f"{c_name} = '{v}'")

        lbl = "фактическое значение" if len(pairs) == 1 else "фактические значения"
        null_warn = " ⚠️ сравнение с NULL в SQL даёт UNKNOWN/FALSE" if has_null else ""
        return f" ({lbl}: {', '.join(pairs)}{null_warn})"

    def _check_staging_filter_killer(
        self, con: Any, stg_nid: str, cond: exp.Expression
    ) -> Tuple[str, List[str]]:
        stg_conds = self.eng.staging_filters.get(stg_nid, [])
        if not stg_conds:
            return "", []
        safe_stg = stg_nid.replace(".", "__")
        try:
            raw_cnt = con.execute(
                f"SELECT COUNT(*) FROM __raw_stg_{safe_stg} WHERE {cond.sql('duckdb')}"
            ).fetchone()[0]
        except Exception:
            return "", []

        if raw_cnt == 0:
            return "", []

        k_preds: List[str] = []
        reasons: List[str] = []
        for idx, c_sql in enumerate(stg_conds):
            if f"{stg_nid}|WHERE|{c_sql}" in self.eng.disabled_preds:
                continue
            try:
                p_ast = sqlglot.parse_one(c_sql, read=self.dialect)
                p_duck = p_ast.sql("duckdb")
                c_after = con.execute(
                    f"SELECT COUNT(*) FROM __raw_stg_{safe_stg} WHERE ({cond.sql('duckdb')}) AND ({p_duck})"
                ).fetchone()[0]
                if c_after < raw_cnt:
                    k_preds.append(f"{stg_nid}|WHERE|{idx}")
                    reasons.append(f"Отсечено фильтром стейджинга WHERE [{c_sql}]")
            except Exception:
                pass
        return "; ".join(reasons), k_preds

    def _eval_cond_inside_node_pre_group(
        self, con: Any, node: Dict[str, Any], cond: exp.Expression
    ) -> Optional[int]:
        nid = node["node_id"]
        owner, sub_cte = self.eng.parse_node_id(nid)
        eff_queries = self.eng._get_effective_queries(self.eng.queries, apply_disabled=True)
        root_ast = sqlglot.parse_one(eff_queries[owner], read=self.dialect)
        sel = self.eng._find_select_in_ast(root_ast, sub_cte)

        inner_cond = self._map_cond_to_select_scope(cond, sel, con)
        if inner_cond is None:
            return None

        test_sel = sel.copy()
        test_sel.set("expressions", [exp.Literal.number(1)])
        test_sel.set("group", None)
        test_sel.set("having", None)
        test_sel.set("order", None)
        test_sel.set("limit", None)
        test_sel.set("distinct", None)

        wc = test_sel.args.get("where")
        combined_w = exp.and_(wc.this.copy(), inner_cond) if (wc and wc.this) else inner_cond
        test_sel.set("where", exp.Where(this=combined_w))

        try:
            return int(
                con.execute(
                    f"SELECT COUNT(*) FROM ({to_duckdb_sql(test_sel, self.dialect)}) AS __pre_g"
                ).fetchone()[0]
            )
        except Exception:
            return None

    def _find_exact_killer_independent(
        self,
        con: Any,
        node: Dict[str, Any],
        clean_cond: exp.Expression,
        is_partial_loss: bool = False,
        culprit_details_out: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Tuple[str, List[str], List[str], bool]:
        nid = node["node_id"]
        owner, sub_cte = self.eng.parse_node_id(nid)
        _, raw_sel = self.eng.get_select_node(owner, sub_cte)

        alias_map = extract_alias_map(raw_sel)
        left_join_aliases: Dict[str, int] = {
            al: meta["join_idx"]
            for al, meta in alias_map.items()
            if meta.get("join_kind") == "LEFT"
        }

        inner_cond = self._map_cond_to_select_scope(clean_cond, raw_sel, con)
        can_eval_pre_group = inner_cond is not None
        if inner_cond is None:
            inner_cond = clean_cond.copy()

        k_preds: List[str] = []
        k_joins: List[str] = []
        reasons: List[str] = []
        failed_join_aliases: Set[str] = set()

        base_sel = raw_sel.copy()
        self.eng._strip_disabled_in_select(base_sel, nid)
        base_sel.set("expressions", [exp.Literal.number(1)])
        base_sel.set("where", None)
        base_sel.set("group", None)
        base_sel.set("having", None)
        base_sel.set("order", None)
        base_sel.set("limit", None)
        base_sel.set("distinct", None)

        def _count_matching(
            candidate_sel: exp.Select, extra_where: Optional[exp.Expression] = None
        ) -> Optional[int]:
            q = candidate_sel.copy()
            w_expr = inner_cond.copy()
            if extra_where is not None:
                w_expr = exp.and_(extra_where.copy(), w_expr)
            q.set("where", exp.Where(this=w_expr))
            try:
                return int(
                    con.execute(
                        f"SELECT COUNT(*) FROM ({to_duckdb_sql(q, self.dialect)}) AS __cnt_q"
                    ).fetchone()[0]
                )
            except Exception:
                return None

        # Ослабляем до FULL JOIN только INNER / RIGHT JOIN (НЕ трогаем чистый LEFT JOIN,
        # так как LEFT JOIN сохраняет все строки левой таблицы и не может их отсечь!).
        all_full_sel = base_sel.copy()
        for jn in all_full_sel.args.get("joins") or []:
            if "CROSS" not in (jn.kind or "").upper() and not self._is_pure_left_join(jn):
                jn.set("side", "FULL")
                jn.set("kind", None)

        cnt_all_full = _count_matching(all_full_sel) if can_eval_pre_group else None
        if cnt_all_full == 0:
            from_tbl = (node.get("from_source") or {}).get("table") or "FROM"
            return (
                f"Запись отсутствует во входной таблице FROM «{from_tbl}» (0 строк до фильтрации и GROUP BY).",
                [],
                [],
                True,
            )

        if cnt_all_full is None:
            try:
                raw_in_cnt = int(
                    con.execute(
                        f"SELECT COUNT(*) FROM ({to_duckdb_sql(all_full_sel, self.dialect)}) AS __raw_in"
                    ).fetchone()[0]
                )
            except Exception:
                raw_in_cnt = 1
            if raw_in_cnt == 0:
                from_tbl = (node.get("from_source") or {}).get("table") or "FROM"
                return (
                    f"Входная таблица FROM «{from_tbl}» пуста (0 строк).",
                    [],
                    [],
                    True,
                )
            cnt_all_full = raw_in_cnt

        cnt_after_joins = _count_matching(base_sel) if can_eval_pre_group else cnt_all_full
        if cnt_after_joins is None:
            cnt_after_joins = 0

        # Шаг 1: Проверяем только отсекающие JOIN (исключая чистый LEFT JOIN!)
        partial_join_notes: List[str] = []
        partial_join_keys: List[str] = []
        partial_join_tables: Dict[str, str] = {}
        if can_eval_pre_group and cnt_after_joins < cnt_all_full:
            for j_idx, j_ast in enumerate(base_sel.args.get("joins") or []):
                j_info = node["joins"][j_idx]
                if j_info.get("is_left") or self._is_pure_left_join(j_ast):
                    continue
                test_sel = base_sel.copy()
                t_joins = list(test_sel.args.get("joins") or [])
                t_joins[j_idx].set("side", "FULL")
                t_joins[j_idx].set("kind", None)
                c_relax = _count_matching(test_sel)
                if c_relax is not None and c_relax > cnt_after_joins:
                    j_key = f"{nid}|JOIN_{j_idx}"
                    if cnt_after_joins == 0 or is_partial_loss:
                        k_joins.append(j_key)
                        if j_info.get("alias"):
                            failed_join_aliases.add(j_info["alias"].lower())
                        j_reason_txt = (
                            f"Отсечено на {j_info['join_type']} {j_info['table']} (нет совпадения по ON)"
                        )
                        reasons.append(j_reason_txt)
                        if culprit_details_out is not None:
                            culprit_details_out[j_key] = {
                                "reason": j_reason_txt,
                                "kind": "join_no_match",
                                "culprit_table": j_info["table"],
                            }
                    else:
                        dropped_on_j = c_relax - cnt_after_joins
                        partial_join_keys.append(j_key)
                        partial_join_tables[j_key] = j_info["table"]
                        partial_join_notes.append(
                            f"на {j_info['join_type']} {j_info['table']} отсечено {dropped_on_j} из {cnt_all_full} стр. "
                            f"(прошло в WHERE: {cnt_after_joins} стр.)"
                        )

        # Шаг 2: Проверяем каждое активное условие WHERE
        # Если после всех JOIN остались выжившие строки (cnt_after_joins > 0), проверяем WHERE именно на них (base_sel)!
        where_probe_sel = base_sel if (can_eval_pre_group and cnt_after_joins > 0) else all_full_sel
        baseline_for_where = cnt_after_joins if (can_eval_pre_group and cnt_after_joins > 0) else max(cnt_all_full, 1)

        where_c = raw_sel.args.get("where")
        w_preds = split_and(where_c.this if where_c else None)

        for idx, p in enumerate(w_preds):
            p_sql = p.sql(self.dialect)
            if f"{nid}|WHERE|{p_sql}" in self.eng.disabled_preds:
                continue
            p_refs = {c.table.lower() for c in find_cols_in_current_scope(p) if c.table}
            if p_refs and p_refs.issubset(failed_join_aliases):
                continue
            if can_eval_pre_group:
                cnt_p = _count_matching(where_probe_sel, extra_where=p)
            else:
                q_w = where_probe_sel.copy()
                q_w.set("where", exp.Where(this=p.copy()))
                try:
                    cnt_p = int(
                        con.execute(
                            f"SELECT COUNT(*) FROM ({to_duckdb_sql(q_w, self.dialect)}) AS __cnt_w"
                        ).fetchone()[0]
                    )
                except Exception:
                    cnt_p = None
            if cnt_p is not None and cnt_p < baseline_for_where:
                p_key = f"{nid}|WHERE|{idx}"
                k_preds.append(p_key)
                val_note = self._format_killed_row_values_for_where(
                    con,
                    raw_sel,
                    where_probe_sel,
                    inner_cond if can_eval_pre_group else None,
                    p,
                )
                extra_detail = (
                    explain_window_filter_loss(self, con, self.eng.build_graph_state(), node, raw_sel, p, inner_cond)
                    or explain_subquery_filter_loss(self, con, raw_sel, p, inner_cond)
                    or ""
                )
                p_reason_txt = f"Отсечено условием WHERE [{p_sql}]{val_note}{extra_detail}"
                reasons.append(p_reason_txt)

                if culprit_details_out is not None:
                    d_entry: Dict[str, Any] = {
                        "reason": p_reason_txt,
                        "kind": "where_filter",
                        "culprit_table": nid,
                    }
                    if len(p_refs) == 1:
                        only_al = next(iter(p_refs))
                        if only_al in left_join_aliases:
                            has_null_guard = any(
                                isinstance(sub, (exp.Is, exp.Coalesce, exp.If, exp.Or))
                                for sub in p.walk()
                            )
                            if not has_null_guard:
                                d_entry["fix_kind"] = "move_to_left_join_on"
                                d_entry["fix_target"] = f"{nid}|JOIN_{left_join_aliases[only_al]}"
                                d_entry["culprit_table"] = alias_map[only_al]["table"]
                    if "fix_kind" not in d_entry:
                        for not_n in p.find_all(exp.Not):
                            if isinstance(not_n.this, exp.In):
                                sq = not_n.this.args.get("query")
                                inner_q = sq.this if isinstance(sq, exp.Subquery) else sq
                                sub_sels: List[exp.Select] = []
                                if isinstance(inner_q, exp.Select):
                                    sub_sels = [inner_q]
                                elif isinstance(inner_q, exp.Union):
                                    sub_sels = [
                                        s for s in inner_q.find_all(exp.Select)
                                        if s.parent is None or isinstance(s.parent, (exp.Union, exp.Subquery))
                                    ]
                                if sub_sels and any(_check_subquery_has_null(con, s) for s in sub_sels):
                                    d_entry["fix_kind"] = "add_not_in_not_null"
                                    d_entry["fix_target"] = p_key
                                    break
                    culprit_details_out[p_key] = d_entry

        if partial_join_notes:
            if k_preds:
                reasons.insert(
                    0,
                    f"Частичный отсев до фильтрации: {'; '.join(partial_join_notes)}, а выжившие после JOIN строки ({cnt_after_joins} стр.) полностью отсечены в WHERE",
                )
            else:
                k_joins.extend(partial_join_keys)
                reasons.extend(partial_join_notes)
                if culprit_details_out is not None:
                    for pj_key, pj_note in zip(partial_join_keys, partial_join_notes):
                        culprit_details_out[pj_key] = {
                            "reason": pj_note,
                            "kind": "join_no_match",
                            "culprit_table": partial_join_tables.get(pj_key, nid),
                        }

        # Шаг 3: Проверяем HAVING
        if not k_preds and not k_joins:
            having_c = raw_sel.args.get("having")
            h_preds = split_and(having_c.this if having_c else None)
            for idx, hp in enumerate(h_preds):
                hp_sql = hp.sql(self.dialect)
                if f"{nid}|HAVING|{hp_sql}" in self.eng.disabled_preds:
                    continue
                h_key = f"{nid}|HAVING|{idx}"
                k_preds.append(h_key)
                h_reason_txt = f"Отсечено условием HAVING [{hp_sql}] после GROUP BY"
                reasons.append(h_reason_txt)
                if culprit_details_out is not None:
                    culprit_details_out[h_key] = {
                        "reason": h_reason_txt,
                        "kind": "having_filter",
                        "culprit_table": nid,
                    }

        # Шаг 4: Проверяем LIMIT / FETCH / OFFSET, DISTINCT, GROUP BY и формулы SELECT
        if not k_preds and not k_joins:
            limit_c = raw_sel.args.get("limit") or raw_sel.args.get("fetch")
            offset_c = raw_sel.args.get("offset")
            order_c = raw_sel.args.get("order")
            group_c = raw_sel.args.get("group")
            dist_c = raw_sel.args.get("distinct")

            if limit_c is not None or offset_c is not None:
                lim_sql = limit_c.sql(self.dialect) if limit_c else ""
                off_sql = f" {offset_c.sql(self.dialect)}" if offset_c else ""
                ord_sql = (
                    f" при сортировке {order_c.sql(self.dialect)}"
                    if order_c
                    else " (без ORDER BY)"
                )
                reasons.append(
                    f"Запись прошла фильтры, но не вошла в срез {lim_sql}{off_sql}{ord_sql}"
                )
            elif not can_eval_pre_group:
                out_to_in, _ = build_projection_maps(raw_sel)
                calc_formulas = [
                    f"{c.name.lower()} = {out_to_in[c.name.lower()].sql(self.dialect)}"
                    for c in find_cols_in_current_scope(clean_cond)
                    if c.name.lower() in out_to_in
                ]
                f_note = f" (формула: {'; '.join(calc_formulas)})" if calc_formulas else ""
                reasons.append(
                    f"На входе узла данные есть ({cnt_all_full} стр.), но после расчёта в SELECT{f_note} "
                    f"нет ни одной строки со значением [{clean_cond.sql(self.dialect)}]."
                )
            elif dist_c is not None:
                reasons.append("Схлопнуто при дедупликации SELECT DISTINCT.")
            elif group_c is not None:
                reasons.append(
                    "После агрегации GROUP BY вычисленное значение не удовлетворяет условию поиска."
                )
            else:
                reasons.append("Отсечено трансформацией внутри узла.")

        return "; ".join(reasons), k_preds, k_joins, False