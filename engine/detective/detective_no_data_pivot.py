# Файл: engine/detective/detective_no_data_pivot.py
# -*- coding: utf-8 -*-
"""
Миксин-помощник для Режима №1 Сыщика (DetectiveNoDataPivotMixin):
- Двусторонний рекурсивный «Прыжок по ключу связки (Bidirectional Join Key Pivot)»
  с поддержкой выражений (CASE WHEN / COALESCE / функций) в условии JOIN ON.
- Извлечение фактических значений полей погибшей строки для виновного WHERE
  (включая диагностику сравнения с NULL -> UNKNOWN/FALSE).
"""

from decimal import Decimal
from typing import Any, Dict, List, Optional, Set, Tuple
import sqlglot
from sqlglot import exp

from engine.core.dialect_adapter import to_duckdb_sql
from engine.core.predicate_rules import (
    build_projection_maps,
    extract_alias_map,
    find_cols_in_current_scope,
    split_and,
)
from engine.core.script_parser import get_full_table_name


class DetectiveNoDataPivotMixin:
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