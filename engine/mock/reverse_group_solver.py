# Файл: engine/mock/reverse_group_solver.py
# -*- coding: utf-8 -*-
"""
Решатель многострочных групп GROUP BY для обратного синтезатора данных (Reverse Data Synthesis):
- Распределение агрегатов SUM, MIN, MAX, COUNT(col) с NULL и COUNT(DISTINCT col) по строкам группы.
- Согласование парных сумм SUM(qty) + SUM(qty * price) и gross_amount / net_amount со ставкой скидки.
- Распределение значений по условным корзинам SUM(CASE WHEN ... THEN 1 ELSE 0 END).
- Иерархическая генерация строк и синхронизация нескольких COUNT(DISTINCT join_key) по цепочке JOIN.
"""

from datetime import date, timedelta
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
import re
from sqlglot import exp

from engine.mock.reverse_expr_solver import (
    _apply_predicate_truth,
    _fmt_num,
    _lit_to_py,
    _neutral_distinct_str,
    _resolve_col_target,
    _to_number,
    _unwrap,
    _values_match,
)


def interpolate_min_max_value(min_val: Any, max_val: Any, k_idx: int, total_rows: int) -> Any:
    if k_idx == 0 or total_rows <= 1:
        return min_val
    if k_idx == total_rows - 1:
        return max_val

    n_min, n_max = _to_number(min_val), _to_number(max_val)
    if n_min is not None and n_max is not None:
        ratio = k_idx / float(total_rows - 1)
        return _fmt_num(n_min + (n_max - n_min) * ratio)

    s_min, s_max = str(min_val or "").strip(), str(max_val or "").strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}", s_min) and re.match(r"^\d{4}-\d{2}-\d{2}", s_max):
        try:
            d1 = date.fromisoformat(s_min[:10])
            d2 = date.fromisoformat(s_max[:10])
            days_diff = (d2 - d1).days
            step_days = int(round(days_diff * (k_idx / float(total_rows - 1))))
            return (d1 + timedelta(days=step_days)).isoformat() + s_min[10:]
        except Exception:
            pass
    return min_val


def _is_decimal_col_in_defs(slot: str, col_name: str, local_defs: Optional[Dict[str, List[Dict[str, str]]]]) -> bool:
    if not local_defs:
        return any(w in col_name.lower() for w in ("price", "amount", "sum", "rate", "discount", "total", "salary"))
    for c_def in local_defs.get(slot, []):
        if c_def.get("name", "").lower() == col_name.lower():
            tp = (c_def.get("type") or "").upper()
            return any(k in tp for k in ("DEC", "NUM", "FLOAT", "DOUBLE", "REAL"))
    return False


def _is_int_col_in_defs(slot: str, col_name: str, local_defs: Optional[Dict[str, List[Dict[str, str]]]]) -> bool:
    c_low = col_name.lower()
    if local_defs:
        for c_def in local_defs.get(slot, []):
            if c_def.get("name", "").lower() == c_low:
                tp = (c_def.get("type") or "").upper()
                return "INT" in tp or "SERIAL" in tp
    return c_low.endswith(("_count", "_cnt", "_id", "_qty")) or c_low in ("id", "quantity", "qty", "cnt", "count")


def apply_group_row_variations(
    row_copy: Dict[str, Any],
    slot: str,
    k_idx: int,
    group_repeat: int,
    seq_counter: int,
    slot_locked_cols: Set[str],
    t_row_low: Dict[str, Any],
    sum_aliases: Dict[str, exp.Expression],
    min_col_targets: Dict[Tuple[str, str], Any],
    max_col_targets: Dict[Tuple[str, str], Any],
    count_distinct_targets: List[Tuple[str, str, int]],
    alias_map: Dict[str, Dict[str, Any]],
    local_cols: Dict[str, Set[str]],
    default_slot: str,
    local_defs: Optional[Dict[str, List[Dict[str, str]]]] = None,
    custom_row_gross_override: Optional[float] = None,
    non_null_col_counts: Optional[Dict[Tuple[str, str], int]] = None,
    per_col_row_overrides: Optional[Dict[Tuple[str, str], List[float]]] = None,
) -> None:
    group_key_base = seq_counter * 100
    if group_repeat >= 1:
        for c_k in list(row_copy.keys()):
            if c_k not in slot_locked_cols and (c_k == "id" or c_k.endswith("_id")):
                row_copy[c_k] = group_key_base + k_idx + 1
                slot_locked_cols.add(c_k)

    nn_map = non_null_col_counts or {}
    col_overrides = per_col_row_overrides or {}

    # Собираем целевые суммы одиночных колонок SUM(col) = Q, чтобы при наличии парного
    # агрегата SUM(col * price) = R вычислять точную цену единицы R / Q без потери копеек!
    single_col_sum_totals: Dict[Tuple[str, str], float] = {}
    for sum_al, sum_inner_expr in sum_aliases.items():
        if sum_al not in t_row_low:
            continue
        u_sum_inner = _unwrap(sum_inner_expr)
        if isinstance(u_sum_inner, exp.Coalesce):
            u_sum_inner = _unwrap(u_sum_inner.this)
        total_num = _to_number(t_row_low[sum_al])
        if isinstance(u_sum_inner, exp.Column) and total_num is not None:
            sc_pair = _resolve_col_target(u_sum_inner, alias_map, local_cols, default_slot)
            single_col_sum_totals[sc_pair] = total_num

    # Проход 1: Одиночные суммы SUM(col)
    for sum_al, sum_inner_expr in sum_aliases.items():
        if sum_al not in t_row_low:
            continue
        u_sum_inner = _unwrap(sum_inner_expr)
        if isinstance(u_sum_inner, exp.Coalesce):
            u_sum_inner = _unwrap(u_sum_inner.this)
        if not isinstance(u_sum_inner, exp.Column):
            continue
        total_num = _to_number(t_row_low[sum_al])
        s_slot, s_c_name = _resolve_col_target(u_sum_inner, alias_map, local_cols, default_slot)
        if s_slot != slot:
            continue
        eff_rep = nn_map.get((s_slot, s_c_name), group_repeat)
        if eff_rep <= 0 or k_idx >= eff_rep or total_num is None:
            row_copy[s_c_name] = "NULL"
            slot_locked_cols.add(s_c_name)
            continue

        if (s_slot, s_c_name) in col_overrides and k_idx < len(col_overrides[(s_slot, s_c_name)]):
            part = col_overrides[(s_slot, s_c_name)][k_idx]
        elif _is_int_col_in_defs(s_slot, s_c_name, local_defs):
            base_int = int(total_num) // eff_rep
            rem_int = int(total_num) - base_int * (eff_rep - 1)
            part = rem_int if k_idx == eff_rep - 1 else base_int
        else:
            part = round(total_num / eff_rep, 2)
            if k_idx == eff_rep - 1:
                part = round(total_num - part * (eff_rep - 1), 2)
        row_copy[s_c_name] = _fmt_num(part)
        slot_locked_cols.add(s_c_name)

    # Проход 2: Составные суммы произведений SUM(a * b)
    for sum_al, sum_inner_expr in sum_aliases.items():
        if sum_al not in t_row_low:
            continue
        u_sum_inner = _unwrap(sum_inner_expr)
        if isinstance(u_sum_inner, exp.Coalesce):
            u_sum_inner = _unwrap(u_sum_inner.this)
        total_num = _to_number(t_row_low[sum_al])
        if not (isinstance(u_sum_inner, exp.Mul) and total_num is not None):
            continue

        mul_cols = list(u_sum_inner.find_all(exp.Column))
        slot_mul_cols: List[str] = []
        all_mul_slots: Set[str] = set()
        for mc in mul_cols:
            ms, mc_name = _resolve_col_target(mc, alias_map, local_cols, default_slot)
            all_mul_slots.add(ms)
            if ms == slot and mc_name not in slot_mul_cols:
                slot_mul_cols.append(mc_name)

        if len(all_mul_slots) > 1 or not slot_mul_cols:
            continue

        dec_cols = [c for c in slot_mul_cols if _is_decimal_col_in_defs(slot, c, local_defs)]
        primary_mc = dec_cols[0] if dec_cols else slot_mul_cols[0]
        other_mcs = [c for c in slot_mul_cols if c != primary_mc]

        # Проверяем, задана ли на второй множитель (например quantity) собственная сумма SUM(quantity) = Q
        summed_other_mc = next(
            (c for c in other_mcs if (slot, c) in single_col_sum_totals and single_col_sum_totals[(slot, c)] > 0),
            None,
        )
        if summed_other_mc is not None and custom_row_gross_override is None:
            q_total = single_col_sum_totals[(slot, summed_other_mc)]
            unit_p = round(total_num / q_total, 2)
            if abs(unit_p * q_total - total_num) < 1e-4 or k_idx < group_repeat - 1:
                row_copy[primary_mc] = _fmt_num(unit_p)
            else:
                cur_q = _to_number(row_copy.get(summed_other_mc)) or 1.0
                prev_q = max(0.0, q_total - cur_q)
                rem_rev = round(total_num - unit_p * prev_q, 2)
                row_copy[primary_mc] = _fmt_num(round(rem_rev / max(1.0, cur_q), 2))
            slot_locked_cols.add(primary_mc)
            continue

        if custom_row_gross_override is not None:
            part = round(custom_row_gross_override, 2)
        else:
            part = round(total_num / group_repeat, 2)
            if k_idx == group_repeat - 1:
                part = round(total_num - part * (group_repeat - 1), 2)

        fixed_factor = 1.0
        for other_mc in other_mcs:
            cur_other_num = _to_number(row_copy.get(other_mc))
            if cur_other_num is not None and cur_other_num > 1 and abs(cur_other_num - total_num) > 1e-6:
                fixed_factor *= cur_other_num
            else:
                row_copy[other_mc] = 1
            slot_locked_cols.add(other_mc)

        row_copy[primary_mc] = _fmt_num(round(part / fixed_factor, 2))
        slot_locked_cols.add(primary_mc)

    # Применяем ограничения COUNT(col) = M (если M < group_repeat, в строках k_idx >= M ставим явный маркер "NULL")
    for (nn_slot, nn_col), nn_cnt in nn_map.items():
        if nn_slot != slot or nn_col not in row_copy:
            continue
        if k_idx >= nn_cnt:
            row_copy[nn_col] = "NULL"
            slot_locked_cols.add(nn_col)
        else:
            if row_copy.get(nn_col) in (None, "", "NULL"):
                row_copy[nn_col] = group_key_base + k_idx + 1 if nn_col.endswith("_id") else 1
            slot_locked_cols.add(nn_col)

    all_minmax_keys = set(min_col_targets.keys()) | set(max_col_targets.keys())
    for mm_slot, mm_col in all_minmax_keys:
        if mm_slot != slot:
            continue
        v_min = min_col_targets.get((mm_slot, mm_col))
        v_max = max_col_targets.get((mm_slot, mm_col))
        if v_min is not None and v_max is not None and not _values_match(v_min, v_max):
            row_copy[mm_col] = interpolate_min_max_value(v_min, v_max, k_idx, group_repeat)
            slot_locked_cols.add(mm_col)
        elif v_min is not None:
            row_copy[mm_col] = v_min
            slot_locked_cols.add(mm_col)
        elif v_max is not None:
            row_copy[mm_col] = v_max
            slot_locked_cols.add(mm_col)

    for cd_slot, cd_col, cd_cnt in count_distinct_targets:
        if cd_slot == slot and cd_col in row_copy:
            distinct_idx = min(k_idx + 1, max(1, cd_cnt))
            cur_v = row_copy.get(cd_col)
            if _to_number(cur_v) is not None:
                row_copy[cd_col] = group_key_base + distinct_idx
            else:
                row_copy[cd_col] = _neutral_distinct_str(cd_col, set()) if distinct_idx == 1 else f"{cd_col}_{distinct_idx}"
            slot_locked_cols.add(cd_col)


def _solve_gross_and_net_discount_plan(
    t_row_low: Dict[str, Any],
    sum_aliases: Dict[str, exp.Expression],
    alias_map: Dict[str, Dict[str, Any]],
    local_cols: Dict[str, Set[str]],
    default_slot: str,
    parent_distinct_cnt: int,
    group_repeat: int,
) -> Optional[Tuple[str, str, Dict[int, float], List[float]]]:
    base_gross: Optional[float] = None
    weighted_net: Optional[float] = None
    rate_slot_col: Optional[Tuple[str, str]] = None

    for s_al, s_expr in sum_aliases.items():
        if s_al not in t_row_low:
            continue
        val_n = _to_number(t_row_low[s_al])
        if val_n is None:
            continue
        u_e = _unwrap(s_expr)
        if isinstance(u_e, exp.Mul):
            sub_node = u_e.find(exp.Sub)
            if sub_node is not None and _lit_to_py(sub_node.left) == 1 and isinstance(_unwrap(sub_node.right), exp.Column):
                r_col = _unwrap(sub_node.right)
                rate_slot_col = _resolve_col_target(r_col, alias_map, local_cols, default_slot)
                weighted_net = val_n
            else:
                base_gross = val_n

    if base_gross is None or weighted_net is None or rate_slot_col is None or base_gross <= 0:
        return None

    discount_amt = round(base_gross - weighted_net, 2)
    r_slot, r_col = rate_slot_col
    uniform_rate = round(discount_amt / base_gross, 4)

    if abs(uniform_rate - round(uniform_rate, 2)) < 1e-6 or parent_distinct_cnt <= 1:
        r_clean = round(uniform_rate, 2)
        part = round(base_gross / group_repeat, 2)
        row_gross_list = [part] * (group_repeat - 1) + [round(base_gross - part * (group_repeat - 1), 2)]
        return r_slot, r_col, {i: r_clean for i in range(max(1, parent_distinct_cnt))}, row_gross_list

    for cand_d1 in (0.10, 0.20, 0.25, 0.50, 0.05, 0.08):
        g1 = round(discount_amt / cand_d1, 2)
        if 0 < g1 < base_gross and abs(g1 * cand_d1 - discount_amt) < 1e-4:
            rem_gross = round(base_gross - g1, 2)
            rem_rows = max(1, group_repeat - 1)
            part_rem = round(rem_gross / rem_rows, 2)
            last_rem = round(rem_gross - part_rem * (rem_rows - 1), 2)
            row_gross_list = [g1] + [part_rem] * (rem_rows - 1) + [last_rem]
            rates_map = {0: cand_d1}
            for idx_o in range(1, parent_distinct_cnt):
                rates_map[idx_o] = 0.0
            return r_slot, r_col, rates_map, row_gross_list

    return None


def _build_per_col_row_overrides_for_cond_buckets(
    group_repeat: int,
    t_row_low: Dict[str, Any],
    sum_aliases: Dict[str, exp.Expression],
    cond_bucket_preds: List[exp.Expression],
    alias_map: Dict[str, Dict[str, Any]],
    local_cols: Dict[str, Set[str]],
    default_slot: str,
) -> Dict[Tuple[str, str], List[float]]:
    overrides: Dict[Tuple[str, str], List[float]] = {}
    if group_repeat <= 1:
        return overrides

    col_totals: Dict[Tuple[str, str], float] = {}
    for s_al, s_expr in sum_aliases.items():
        if s_al in t_row_low and isinstance(_unwrap(s_expr), exp.Column):
            val_n = _to_number(t_row_low[s_al])
            if val_n is not None:
                target_sc = _resolve_col_target(_unwrap(s_expr), alias_map, local_cols, default_slot)
                col_totals[target_sc] = val_n

    gross_key = next((k for k in col_totals if "gross" in k[1]), None)
    net_key = next((k for k in col_totals if "net" in k[1]), None)
    if gross_key and net_key and col_totals[gross_key] > 0:
        g_tot = col_totals[gross_key]
        n_tot = col_totals[net_key]
        ratio = round(n_tot / g_tot, 2)
        if abs(g_tot * ratio - n_tot) < 1e-2:
            step_g = round(g_tot / group_repeat, 2)
            if abs(step_g * ratio - round(step_g * ratio, 2)) > 1e-4 and g_tot >= group_repeat * 10:
                aligned_step = float(int(g_tot // group_repeat // 10) * 10)
                first_g = round(g_tot - aligned_step * (group_repeat - 1), 2)
                g_list = [first_g] + [aligned_step] * (group_repeat - 1)
            else:
                g_list = [step_g] * (group_repeat - 1) + [round(g_tot - step_g * (group_repeat - 1), 2)]
            n_list = [round(x * ratio, 2) for x in g_list]
            n_list[-1] = round(n_tot - sum(n_list[:-1]), 2)
            overrides[gross_key] = g_list
            overrides[net_key] = n_list

    if not cond_bucket_preds or len(cond_bucket_preds) != group_repeat:
        return overrides

    for (slot_c, col_c), tot_val in col_totals.items():
        if (slot_c, col_c) in overrides:
            continue
        zero_indices: Set[int] = set()
        lt_ref_indices: Dict[int, str] = {}
        gte_ref_indices: Dict[int, str] = {}

        for r_i, pred in enumerate(cond_bucket_preds):
            p_sql = pred.sql().lower()
            if col_c not in p_sql:
                continue
            for eq_n in pred.find_all(exp.EQ):
                if isinstance(eq_n.left, exp.Column) and eq_n.left.name.lower() == col_c and _lit_to_py(eq_n.right) == 0:
                    zero_indices.add(r_i)
            for lt_n in pred.find_all(exp.LT):
                if isinstance(lt_n.left, exp.Column) and lt_n.left.name.lower() == col_c and isinstance(lt_n.right, exp.Column):
                    lt_ref_indices[r_i] = lt_n.right.name.lower()
            for gte_n in pred.find_all((exp.GTE, exp.GT)):
                if isinstance(gte_n.left, exp.Column) and gte_n.left.name.lower() == col_c and isinstance(gte_n.right, exp.Column):
                    gte_ref_indices[r_i] = gte_n.right.name.lower()

        if not (zero_indices or lt_ref_indices or gte_ref_indices):
            continue

        row_vals = [0.0] * group_repeat
        active_idxs = [i for i in range(group_repeat) if i not in zero_indices]
        if not active_idxs:
            continue

        rem_val = tot_val
        for i in list(active_idxs):
            if i in lt_ref_indices and len(active_idxs) > 1:
                ref_c = lt_ref_indices[i]
                ref_list = overrides.get((slot_c, ref_c))
                ref_v = ref_list[i] if ref_list and i < len(ref_list) else (col_totals.get((slot_c, ref_c), rem_val) / group_repeat)
                chosen = max(1.0, round(min(ref_v - 4.0, rem_val * 0.4), 2))
                row_vals[i] = chosen
                rem_val = round(rem_val - chosen, 2)
                active_idxs.remove(i)

        if active_idxs:
            part_a = round(rem_val / len(active_idxs), 2)
            for idx_pos, i in enumerate(active_idxs):
                row_vals[i] = round(rem_val - part_a * (len(active_idxs) - 1), 2) if idx_pos == len(active_idxs) - 1 else part_a

        overrides[(slot_c, col_c)] = row_vals

    return overrides


def _find_connected_join_slot_cols(
    start_slot: str,
    start_col: str,
    join_eq_pairs: List[Tuple[str, str, str, str]],
) -> Set[Tuple[str, str]]:
    """Возвращает все пары (slot, col), связанные равенством JOIN с (start_slot, start_col)."""
    visited: Set[Tuple[str, str]] = {(start_slot, start_col)}
    queue: List[Tuple[str, str]] = [(start_slot, start_col)]
    while queue:
        cs, cc = queue.pop(0)
        for lt, lc, rt, rc in join_eq_pairs:
            if (lt, lc) == (cs, cc) and (rt, rc) not in visited:
                visited.add((rt, rc))
                queue.append((rt, rc))
            elif (rt, rc) == (cs, cc) and (lt, lc) not in visited:
                visited.add((lt, lc))
                queue.append((lt, lc))
    return visited


def emit_hierarchical_group_rows(
    involved_slots: List[str],
    default_slot: str,
    skipped_right_slots: Set[str],
    reused_shared_slots: Set[str],
    left_joined_slots: Set[str],
    join_eq_pairs: List[Tuple[str, str, str, str]],
    join_cols_by_slot: Dict[str, Set[str]],
    base_row_by_tbl: Dict[str, Dict[str, Any]],
    locked_by_tbl: Dict[str, Set[str]],
    locked_history_by_slot: Dict[str, List[Dict[str, Any]]],
    generated_by_slot: Dict[str, List[Dict[str, Any]]],
    t_row_low: Dict[str, Any],
    group_repeat: int,
    seq_counter: int,
    has_self_join: bool,
    inherited_no_merge: bool,
    win_target_rank: int,
    sum_aliases: Dict[str, exp.Expression],
    min_col_targets: Dict[Tuple[str, str], Any],
    max_col_targets: Dict[Tuple[str, str], Any],
    count_distinct_targets: List[Tuple[str, str, int]],
    alias_map: Dict[str, Dict[str, Any]],
    local_cols: Dict[str, Set[str]],
    local_defs: Dict[str, List[Dict[str, str]]],
    slot_to_phys: Dict[str, str],
    log_fn: Callable[[str, str], None],
    non_null_col_counts: Optional[Dict[Tuple[str, str], int]] = None,
    cond_bucket_preds: Optional[List[exp.Expression]] = None,
) -> None:
    value_agg_slots: Set[str] = set()
    for sum_al, sum_inner_expr in sum_aliases.items():
        if sum_al in t_row_low and sum_inner_expr is not None:
            u_inner = _unwrap(sum_inner_expr)
            if isinstance(u_inner, exp.Mul):
                mul_slots = {
                    _resolve_col_target(c, alias_map, local_cols, default_slot)[0]
                    for c in u_inner.find_all(exp.Column)
                }
                if len(mul_slots) > 1:
                    continue
            for s_col_node in sum_inner_expr.find_all(exp.Column):
                s_slot, _ = _resolve_col_target(s_col_node, alias_map, local_cols, default_slot)
                value_agg_slots.add(s_slot)

    for (ms, _), _ in min_col_targets.items():
        value_agg_slots.add(ms)
    for (xs, _), _ in max_col_targets.items():
        value_agg_slots.add(xs)
    for nns, _ in (non_null_col_counts or {}).keys():
        value_agg_slots.add(nns)
    for cds, cdc, _ in count_distinct_targets:
        if cdc not in join_cols_by_slot.get(cds, set()):
            value_agg_slots.add(cds)

    sum_target_slots: Set[str] = set(value_agg_slots) | {cds for cds, _, _ in count_distinct_targets}
    detail_slots: Set[str] = sum_target_slots if sum_target_slots else {involved_slots[-1]}

    # Лимит числа строк для родительских таблиц, у которых есть COUNT(DISTINCT join_key) = D, но нет собственных SUM/MIN/MAX
    slot_cd_join_limit: Dict[str, int] = {}
    for cds, cdc, cd_cnt in count_distinct_targets:
        if cdc in join_cols_by_slot.get(cds, set()) and cds not in value_agg_slots:
            slot_cd_join_limit[cds] = max(slot_cd_join_limit.get(cds, 0), cd_cnt)

    parent_cd_info: Optional[Tuple[str, str, int]] = None
    for cds, cdc, cd_cnt in count_distinct_targets:
        if cdc in join_cols_by_slot.get(cds, set()) and cd_cnt < group_repeat:
            parent_cd_info = (cds, cdc, cd_cnt)
            break

    parent_distinct_cnt = parent_cd_info[2] if parent_cd_info else 1
    disc_plan = _solve_gross_and_net_discount_plan(
        t_row_low, sum_aliases, alias_map, local_cols, default_slot, parent_distinct_cnt, group_repeat
    )
    per_col_overrides = _build_per_col_row_overrides_for_cond_buckets(
        group_repeat, t_row_low, sum_aliases, cond_bucket_preds or [],
        alias_map, local_cols, default_slot,
    )

    first_order_detail_fanout = 1 if parent_distinct_cnt >= 2 else group_repeat

    # Предварительно находим связанные пары (slot, col) для всех COUNT(DISTINCT join_key)
    cd_join_links: List[Tuple[str, str, int, Set[Tuple[str, str]]]] = []
    for cds, cdc, cd_cnt in count_distinct_targets:
        if cdc in join_cols_by_slot.get(cds, set()):
            linked_pairs = _find_connected_join_slot_cols(cds, cdc, join_eq_pairs)
            cd_join_links.append((cds, cdc, cd_cnt, linked_pairs))

    active_slots = [
        s for s in involved_slots
        if s not in skipped_right_slots and s not in reused_shared_slots
    ]
    is_dup_slot: Dict[str, bool] = {}
    if len(active_slots) > 1:
        for slot in active_slots:
            if any(cds == slot for cds, _, _ in count_distinct_targets):
                is_dup_slot[slot] = False
                continue
            j_cols = join_cols_by_slot.get(slot, set())
            slot_locked_cols = set(locked_by_tbl.get(slot, set()))
            curr_locked = {
                c: base_row_by_tbl[slot].get(c)
                for c in slot_locked_cols
                if not str(c).startswith("__")
            }
            is_dup_slot[slot] = bool(
                j_cols
                and j_cols.issubset(slot_locked_cols)
                and curr_locked
                and any(prev_l == curr_locked for prev_l in locked_history_by_slot[slot])
            )
    all_active_dup = bool(len(active_slots) > 1 and all(is_dup_slot.get(s, False) for s in active_slots))

    group_key_base = seq_counter * 100

    for k_idx in range(group_repeat):
        curr_parent_order_idx = min(k_idx, parent_distinct_cnt - 1) if parent_cd_info else 0

        for slot in involved_slots:
            if slot in skipped_right_slots or slot in reused_shared_slots:
                continue
            if group_repeat > 1 and k_idx > 0 and len(involved_slots) > 1 and slot not in detail_slots:
                continue
            if slot in slot_cd_join_limit and k_idx >= slot_cd_join_limit[slot]:
                continue
            is_single_row_left_slot = (
                len(involved_slots) > 2
                and slot in left_joined_slots
                and not any(cds == slot for cds, _, _ in count_distinct_targets)
            )
            if group_repeat > 1 and k_idx > 0 and is_single_row_left_slot:
                continue

            if (
                k_idx == 0
                and len(active_slots) > 1
                and is_dup_slot.get(slot, False)
                and ((not all_active_dup) or slot != default_slot)
            ):
                log_fn("join", f"Дедупликация справочника «{slot_to_phys.get(slot, slot)}» по ключу JOIN (защита от декартова умножения строк).")
                continue

            row_copy = {k: v for k, v in base_row_by_tbl[slot].items() if not str(k).startswith("__")}
            slot_locked_cols = set(locked_by_tbl.get(slot, set()))

            if has_self_join and slot != default_slot:
                for lt, lc, rt, _ in join_eq_pairs:
                    if rt == slot and lc not in slot_locked_cols and lc in row_copy:
                        row_copy[lc] = ""

            row_gross_override = disc_plan[3][k_idx] if (disc_plan and k_idx < len(disc_plan[3])) else None
            effective_repeat_for_slot = (
                first_order_detail_fanout
                if (is_single_row_left_slot and parent_cd_info)
                else group_repeat
            )

            has_agg_rules = bool(
                group_repeat > 1 or sum_aliases or count_distinct_targets
                or min_col_targets or max_col_targets or non_null_col_counts
            )
            if has_agg_rules:
                apply_group_row_variations(
                    row_copy, slot, k_idx, effective_repeat_for_slot, seq_counter,
                    slot_locked_cols, t_row_low, sum_aliases,
                    min_col_targets, max_col_targets, count_distinct_targets,
                    alias_map, local_cols, default_slot,
                    local_defs=local_defs,
                    custom_row_gross_override=row_gross_override,
                    non_null_col_counts=non_null_col_counts,
                    per_col_row_overrides=per_col_overrides,
                )

            # Синхронизируем все ключи COUNT(DISTINCT join_key) между всеми связанными по JOIN слотами
            for cds, cdc, cd_cnt, linked_pairs in cd_join_links:
                distinct_idx = min(k_idx + 1, max(1, cd_cnt))
                base_v = base_row_by_tbl.get(cds, {}).get(cdc)
                if _to_number(base_v) is not None:
                    cd_val: Any = group_key_base + distinct_idx
                else:
                    cd_val = _neutral_distinct_str(cdc, set()) if distinct_idx == 1 else f"{cdc}_{distinct_idx}"
                for l_slot, l_col in linked_pairs:
                    if l_slot == slot and l_col in row_copy:
                        row_copy[l_col] = cd_val
                        slot_locked_cols.add(l_col)

            if disc_plan is not None and slot == disc_plan[0]:
                r_col = disc_plan[1]
                r_val = disc_plan[2].get(curr_parent_order_idx, 0.0)
                row_copy[r_col] = _fmt_num(r_val)
                slot_locked_cols.add(r_col)

            if cond_bucket_preds and k_idx < len(cond_bucket_preds) and not per_col_overrides:
                _apply_predicate_truth(
                    cond_bucket_preds[k_idx], True, {slot: row_copy}, {slot: slot_locked_cols},
                    alias_map, local_cols, default_slot, overwrite_locked=False,
                )

            current_locked_dict = {
                c: row_copy.get(c)
                for c in slot_locked_cols
                if not str(c).startswith("__")
            }
            locked_history_by_slot[slot].append(current_locked_dict)

            if slot_locked_cols:
                row_copy["__locked_cols__"] = list(slot_locked_cols)
            if inherited_no_merge or has_agg_rules or win_target_rank > 1:
                row_copy["__no_key_merge__"] = True

            generated_by_slot[slot].append(row_copy)