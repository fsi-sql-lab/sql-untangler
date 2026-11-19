# Файл: engine/mock/reverse_agg_window_helper.py
# -*- coding: utf-8 -*-
"""
Вспомогательный модуль обратного синтеза для структур JOIN, пивот-агрегатов и оконных функций:
- Извлечение пар ключей из JOIN ... ON, JOIN ... USING (...) и NATURAL JOIN.
- Пивот-агрегаты SUM(CASE WHEN ...) / COUNT(CASE WHEN ...) в GROUP BY.
- Генерация точного числа недостающих строк-конкурентов для окон ROW_NUMBER() / RANK() OVER (...).
- Многострочные вариации групп GROUP BY выделены в engine/mock/reverse_group_solver.py.
"""

from datetime import date, timedelta
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
import re
from sqlglot import exp

from engine.core.predicate_rules import split_and
from engine.mock.reverse_expr_solver import (
    _apply_predicate_truth,
    _fmt_num,
    _lit_to_py,
    _resolve_col_target,
    _solve_projection_expr,
    _to_number,
    _unwrap,
)
from engine.mock.reverse_group_solver import (
    apply_group_row_variations,
    emit_hierarchical_group_rows,
    interpolate_min_max_value,
)


def extract_join_structures(
    sel: exp.Select,
    alias_map: Dict[str, Dict[str, Any]],
    local_cols: Dict[str, Set[str]],
    default_slot: str,
) -> Tuple[List[Tuple[str, str, str, str]], Set[str], List[exp.Expression]]:
    join_eq_pairs: List[Tuple[str, str, str, str]] = []
    left_joined_slots: Set[str] = set()
    non_eq_join_preds: List[exp.Expression] = []

    for jn in sel.args.get("joins") or []:
        j_side = (jn.side or "").upper()
        j_kind = (jn.kind or "").upper()
        j_slot: Optional[str] = None

        if isinstance(jn.this, exp.Table):
            j_al = (jn.this.alias or jn.this.name or "").lower()
            if j_al in alias_map:
                j_slot = alias_map[j_al]["table"]
                if "LEFT" in j_side:
                    left_joined_slots.add(j_slot)

        using_exprs = jn.args.get("using") or []
        if using_exprs and j_slot and j_slot != default_slot:
            for u_item in using_exprs:
                u_col = (u_item.name or u_item.sql() or "").strip().lower()
                if u_col:
                    join_eq_pairs.append((default_slot, u_col, j_slot, u_col))

        if "NATURAL" in j_kind and j_slot and j_slot != default_slot:
            common_cols = sorted(local_cols.get(default_slot, set()) & local_cols.get(j_slot, set()))
            for c_shared in common_cols:
                join_eq_pairs.append((default_slot, c_shared, j_slot, c_shared))

        on_e = jn.args.get("on")
        for sub_p in split_and(on_e):
            u_p = _unwrap(sub_p)
            if isinstance(u_p, exp.EQ) and isinstance(u_p.left, exp.Column) and isinstance(u_p.right, exp.Column):
                lt, lc = _resolve_col_target(u_p.left, alias_map, local_cols, default_slot)
                rt, rc = _resolve_col_target(u_p.right, alias_map, local_cols, default_slot)
                if lt != rt:
                    join_eq_pairs.append((lt, lc, rt, rc))
                else:
                    non_eq_join_preds.append(u_p)
            elif u_p is not None:
                non_eq_join_preds.append(u_p)

    return join_eq_pairs, left_joined_slots, non_eq_join_preds


def adjust_rival_order_value(cur_val: Any, is_desc: bool, step: int) -> Any:
    """Сдвигает значение колонки сортировки ORDER BY у строки-конкурента в окне ROW_NUMBER() / RANK()."""
    n_val = _to_number(cur_val)
    if n_val is not None:
        delta = 10 * step if is_desc else -10 * step
        return _fmt_num(n_val + delta)
    s_val = str(cur_val or "").strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}", s_val):
        try:
            d_obj = date.fromisoformat(s_val[:10])
            d_shifted = d_obj + timedelta(days=5 * step if is_desc else -5 * step)
            return d_shifted.isoformat() + s_val[10:]
        except Exception:
            pass
    return f"zzzz_{s_val}_{step}" if is_desc else f"0000_{step}_{s_val}"


def emit_pivot_agg_rows(
    active_pivots: List[Tuple[str, str, exp.Case, Any]],
    involved_slots: List[str],
    default_slot: str,
    skipped_right_slots: Set[str],
    reused_shared_slots: Set[str],
    base_row_by_tbl: Dict[str, Dict[str, Any]],
    locked_by_tbl: Dict[str, Set[str]],
    alias_map: Dict[str, Dict[str, Any]],
    local_cols: Dict[str, Set[str]],
    seq_counter: int,
    generated_by_slot: Dict[str, List[Dict[str, Any]]],
    log_fn: Callable[[str, str], None],
) -> None:
    log_fn(
        "rule",
        f"Пивот-агрегация SUM/COUNT(CASE WHEN ...): разделяем строку группы на {len(active_pivots)} независимых стр. детализации.",
    )
    for p_idx, (_, p_kind, p_case, p_val) in enumerate(active_pivots):
        piv_rows_map = {s: dict(base_row_by_tbl[s]) for s in involved_slots}
        piv_locked_map = {s: set(locked_by_tbl[s]) for s in involved_slots}
        ifs_list = list(p_case.args.get("ifs") or [])
        is_cond_cnt = False
        if ifs_list:
            first_ifs = ifs_list[0]
            true_u = _unwrap(first_ifs.args.get("true"))
            if p_kind == "COUNT" or (_lit_to_py(true_u) == 1):
                is_cond_cnt = True
            _apply_predicate_truth(
                first_ifs.this, True, piv_rows_map, piv_locked_map,
                alias_map, local_cols, default_slot, overwrite_locked=True,
            )
            if not is_cond_cnt:
                _solve_projection_expr(
                    first_ifs.args.get("true"), p_val, piv_rows_map, piv_locked_map,
                    alias_map, local_cols, default_slot,
                )
        repeat_cnt = max(1, min(int(_to_number(p_val) or 1), 10)) if is_cond_cnt else 1
        for r_i in range(repeat_cnt):
            for slot in involved_slots:
                if slot in skipped_right_slots or slot in reused_shared_slots:
                    continue
                if (p_idx > 0 or r_i > 0) and slot != default_slot:
                    continue
                r_copy = {k: v for k, v in piv_rows_map[slot].items() if not str(k).startswith("__")}
                s_locked = set(piv_locked_map.get(slot, set()))
                for c_k in list(r_copy.keys()):
                    if c_k not in s_locked and (c_k == "id" or c_k.endswith("_id")):
                        r_copy[c_k] = seq_counter * 100 + (p_idx + 1) * 20 + r_i + 1
                        s_locked.add(c_k)
                if s_locked:
                    r_copy["__locked_cols__"] = list(s_locked)
                r_copy["__no_key_merge__"] = True
                generated_by_slot[slot].append(r_copy)


def emit_window_rival_rows(
    active_win_node: exp.Window,
    win_target_rank: int,
    involved_slots: List[str],
    default_slot: str,
    base_row_by_tbl: Dict[str, Dict[str, Any]],
    locked_by_tbl: Dict[str, Set[str]],
    alias_map: Dict[str, Dict[str, Any]],
    local_cols: Dict[str, Set[str]],
    seq_counter: int,
    generated_by_slot: Dict[str, List[Dict[str, Any]]],
    log_fn: Callable[[str, str], None],
    missing_rivals_count: Optional[int] = None,
) -> None:
    rivals_to_emit = (
        missing_rivals_count
        if missing_rivals_count is not None
        else max(0, win_target_rank - 1)
    )
    if rivals_to_emit <= 0:
        log_fn(
            "rule",
            f"Оконная функция ROW_NUMBER/RANK (rn = {win_target_rank}): предшествующие строки более высокого ранга уже присутствуют в целевом наборе (дополнительные строки-конкуренты не требуются).",
        )
        return

    log_fn(
        "rule",
        f"Оконная функция ROW_NUMBER/RANK (требуется ранг rn = {win_target_rank}): создаём {rivals_to_emit} недостающих стр.-конкурентов в той же секции PARTITION BY с опережающей сортировкой ORDER BY.",
    )
    part_cols_by_slot: Dict[str, Set[str]] = {s: set() for s in involved_slots}
    for p_expr in active_win_node.args.get("partition_by") or []:
        for col_n in p_expr.find_all(exp.Column):
            p_s, p_c = _resolve_col_target(col_n, alias_map, local_cols, default_slot)
            part_cols_by_slot.setdefault(p_s, set()).add(p_c)
            locked_by_tbl.setdefault(p_s, set()).add(p_c)

    order_specs: List[Tuple[str, str, bool]] = []
    order_c = active_win_node.args.get("order")
    if order_c:
        for o_expr in order_c.expressions or []:
            is_desc = bool(isinstance(o_expr, exp.Ordered) and o_expr.args.get("desc"))
            col_n = o_expr.find(exp.Column)
            if col_n is not None:
                o_s, o_c = _resolve_col_target(col_n, alias_map, local_cols, default_slot)
                order_specs.append((o_s, o_c, is_desc))
                locked_by_tbl.setdefault(o_s, set()).add(o_c)

    for rival_idx in range(1, rivals_to_emit + 1):
        rival_row = {k: v for k, v in base_row_by_tbl[default_slot].items() if not str(k).startswith("__")}
        part_set = part_cols_by_slot.get(default_slot, set())
        for c_k in list(rival_row.keys()):
            if c_k not in part_set and (c_k == "id" or c_k.endswith("_id")):
                rival_row[c_k] = seq_counter + rival_idx * 200
        for o_s, o_c, is_desc in order_specs:
            if o_s == default_slot and o_c in rival_row:
                rival_row[o_c] = adjust_rival_order_value(rival_row[o_c], is_desc, rival_idx)
        rival_row["__locked_cols__"] = list(locked_by_tbl.get(default_slot, set()))
        rival_row["__no_key_merge__"] = True
        rival_row["__is_window_rival__"] = True
        generated_by_slot[default_slot].append(rival_row)


__all__ = [
    "extract_join_structures",
    "adjust_rival_order_value",
    "interpolate_min_max_value",
    "emit_pivot_agg_rows",
    "emit_window_rival_rows",
    "apply_group_row_variations",
    "emit_hierarchical_group_rows",
]