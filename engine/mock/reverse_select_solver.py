# Файл: engine/mock/reverse_select_solver.py
# -*- coding: utf-8 -*-
"""
Решатель одиночного SELECT и узлов UNION для обратного синтезатора данных (Reverse Data Synthesis):
- Обращение одиночного SELECT (_solve_single_select) и подзапросов WHERE IN / EXISTS.
- Координация веток UNION / UNION ALL (_solve_query_node).
- Изоляция слотов при Self-Join, поддержка Anti-Join, JOIN USING / NATURAL JOIN и 1:N:1 GROUP BY.
- Функции анализа необратимых функций и скоринга UNION выделены в engine/mock/reverse_union_and_funcs.py.
"""

from collections import Counter
from typing import Any, Dict, List, Optional, Set, Tuple
from sqlglot import exp

from engine.core.predicate_rules import extract_alias_map, split_and
from engine.mock.reverse_agg_window_helper import (
    emit_hierarchical_group_rows,
    emit_pivot_agg_rows,
    emit_window_rival_rows,
    extract_join_structures,
)
from engine.mock.reverse_expr_solver import (
    _apply_predicate_truth,
    _fmt_num,
    _lit_to_py,
    _resolve_col_target,
    _solve_projection_expr,
    _to_number,
    _unwrap,
    _values_match,
)
from engine.mock.reverse_union_and_funcs import (
    NON_REVERSIBLE_FUNC_NAMES,
    _collect_union_selects,
    _count_existing_better_rows_in_partition,
    _find_non_reversible_in_expr,
    _is_explicit_null_input,
    _resolve_upstream_col_literal,
    _score_union_branch,
    find_non_reversible_output_columns,
)


def _solve_where_subquery_predicates(
    where_preds: List[exp.Expression],
    base_row_by_tbl: Dict[str, Dict[str, Any]],
    locked_by_tbl: Dict[str, Set[str]],
    alias_map: Dict[str, Dict[str, Any]],
    cols_by_table: Dict[str, Set[str]],
    col_defs_by_table: Dict[str, List[Dict[str, str]]],
    existing_rows_by_table: Dict[str, List[Dict[str, Any]]],
    exclusive_set: Set[str],
    intermediate_nodes_set: Set[str],
    filter_hints: Dict[str, Any],
    anti_preds_by_table: Dict[str, List[exp.Expression]],
    generate_random_fn: Any,
    default_table: str,
    step_events: Optional[List[Dict[str, str]]] = None,
    dialect: str = "postgres",
    known_query_asts: Optional[Dict[str, exp.Expression]] = None,
) -> Dict[str, List[Dict[str, Any]]]:
    extra_rows_by_tbl: Dict[str, List[Dict[str, Any]]] = {}

    for wp in where_preds:
        u_wp = _unwrap(wp)
        if u_wp is None or isinstance(u_wp, exp.Not):
            continue

        if isinstance(u_wp, exp.In) and isinstance(u_wp.this, exp.Column):
            q_node = u_wp.args.get("query")
            inner_q = _unwrap(q_node.this if isinstance(q_node, exp.Subquery) else q_node)
            if isinstance(inner_q, exp.Select) and inner_q.expressions:
                lt, lc = _resolve_col_target(u_wp.this, alias_map, cols_by_table, default_table)
                key_val = base_row_by_tbl.get(lt, {}).get(lc)
                if key_val not in (None, ""):
                    locked_by_tbl.setdefault(lt, set()).add(lc)
                    first_proj = inner_q.expressions[0]
                    in_al = (first_proj.alias_or_name or "").lower()
                    if in_al:
                        if step_events is not None:
                            step_events.append({
                                "type": "join",
                                "text": f"Подзапрос фильтрации WHERE {lc} IN (SELECT {in_al} ...): передаём ключ {in_al} = '{key_val}' во внутреннюю таблицу.",
                            })
                        probe_row: Dict[str, Any] = {in_al: key_val}
                        probe_locked: List[str] = [in_al]
                        # Пробрасываем сопутствующие залоченные ключи (например customer_id),
                        # чтобы во внутренней таблице запись создавалась для того же самого клиента
                        for l_col in locked_by_tbl.get(lt, set()):
                            if l_col != lc and (l_col == "id" or l_col.endswith("_id")):
                                l_val = base_row_by_tbl.get(lt, {}).get(l_col)
                                if l_val not in (None, ""):
                                    probe_row[l_col] = l_val
                                    probe_locked.append(l_col)
                        probe_row["__locked_cols__"] = probe_locked
                        sub_res = _solve_query_node(
                            inner_q,
                            [probe_row],
                            cols_by_table,
                            col_defs_by_table,
                            existing_rows_by_table,
                            exclusive_set,
                            intermediate_nodes_set,
                            filter_hints,
                            anti_preds_by_table,
                            generate_random_fn,
                            step_events=step_events,
                            dialect=dialect,
                            known_query_asts=known_query_asts,
                        )
                        for k_t, k_r in sub_res.items():
                            extra_rows_by_tbl.setdefault(k_t, []).extend(k_r)

        elif isinstance(u_wp, exp.Exists):
            inner_q = _unwrap(u_wp.this.this if isinstance(u_wp.this, exp.Subquery) else u_wp.this)
            if isinstance(inner_q, exp.Select):
                inner_copy = inner_q.copy()
                inner_alias_map = extract_alias_map(inner_copy)
                bound_info: List[str] = []
                for col_n in list(inner_copy.find_all(exp.Column)):
                    t_al = (col_n.table or "").lower()
                    if t_al and t_al in alias_map and t_al not in inner_alias_map:
                        out_tbl = alias_map[t_al]["table"]
                        out_col = (col_n.name or "").lower()
                        out_val = base_row_by_tbl.get(out_tbl, {}).get(out_col)
                        if out_val not in (None, ""):
                            locked_by_tbl.setdefault(out_tbl, set()).add(out_col)
                            bound_info.append(f"{out_col}={out_val}")
                            num_v = _to_number(out_val)
                            lit_node = (
                                exp.Literal.number(str(_fmt_num(num_v)))
                                if num_v is not None
                                else exp.Literal.string(str(out_val))
                            )
                            col_n.replace(lit_node)

                if step_events is not None:
                    b_str = f" (связь: {', '.join(bound_info)})" if bound_info else ""
                    step_events.append({
                        "type": "join",
                        "text": f"Подзапрос WHERE EXISTS{b_str}: синтезируем подтверждающую запись во внутренней таблице.",
                    })

                sub_res = _solve_query_node(
                    inner_copy,
                    [{"__exists_probe__": 1}],
                    cols_by_table,
                    col_defs_by_table,
                    existing_rows_by_table,
                    exclusive_set,
                    intermediate_nodes_set,
                    filter_hints,
                    anti_preds_by_table,
                    generate_random_fn,
                    step_events=step_events,
                    dialect=dialect,
                    known_query_asts=known_query_asts,
                )
                for k_t, k_r in sub_res.items():
                    extra_rows_by_tbl.setdefault(k_t, []).extend(k_r)

    return extra_rows_by_tbl


def _solve_single_select(
    sel: exp.Select,
    desired_rows: List[Dict[str, Any]],
    cols_by_table: Dict[str, Set[str]],
    col_defs_by_table: Dict[str, List[Dict[str, str]]],
    existing_rows_by_table: Dict[str, List[Dict[str, Any]]],
    exclusive_set: Set[str],
    intermediate_nodes_set: Set[str],
    filter_hints: Dict[str, Any],
    anti_preds_by_table: Dict[str, List[exp.Expression]],
    generate_random_fn: Any,
    positional_aliases: Optional[List[str]] = None,
    step_events: Optional[List[Dict[str, str]]] = None,
    dialect: str = "postgres",
    known_query_asts: Optional[Dict[str, exp.Expression]] = None,
) -> Dict[str, List[Dict[str, Any]]]:
    raw_alias_map = extract_alias_map(sel)
    if not raw_alias_map:
        return {}

    def _log(ev_type: str, text: str) -> None:
        if step_events is not None:
            if not any(e.get("text") == text for e in step_events):
                step_events.append({"type": ev_type, "text": text})

    phys_counts = Counter(m["table"] for m in raw_alias_map.values())
    has_self_join = any(cnt > 1 for cnt in phys_counts.values())

    alias_map: Dict[str, Dict[str, Any]] = {}
    slot_to_phys: Dict[str, str] = {}
    local_cols = dict(cols_by_table)
    local_defs = dict(col_defs_by_table)
    local_existing = dict(existing_rows_by_table)
    local_exclusive = set(exclusive_set)

    for al, m_info in raw_alias_map.items():
        phys_t = m_info["table"]
        if phys_counts[phys_t] > 1:
            slot_name = f"{phys_t}__al__{al}"
            slot_to_phys[slot_name] = phys_t
            alias_map[al] = {**m_info, "table": slot_name}
            local_cols[slot_name] = local_cols.get(phys_t, set())
            local_defs[slot_name] = local_defs.get(phys_t, [{"name": "id", "type": "INTEGER"}])
            local_existing[slot_name] = local_existing.get(phys_t, [])
            if phys_t in local_exclusive:
                local_exclusive.add(slot_name)
        else:
            slot_to_phys[phys_t] = phys_t
            alias_map[al] = dict(m_info)

    involved_slots = list(dict.fromkeys(m["table"] for m in alias_map.values()))
    default_slot = involved_slots[0]
    phys_tables_str = ", ".join(dict.fromkeys(slot_to_phys.get(s, s) for s in involved_slots))
    _log("info", f"Источники шага: [{phys_tables_str}]{' (режим Self-Join с изоляцией алиасов)' if has_self_join else ''}.")

    proj_expr_by_alias: Dict[str, exp.Expression] = {}
    non_rev_aliases: Set[str] = set()
    count_aliases: Set[str] = set()
    count_col_aliases: Dict[str, exp.Column] = {}
    count_distinct_aliases: Dict[str, exp.Column] = {}
    sum_aliases: Dict[str, exp.Expression] = {}
    min_aliases: Dict[str, exp.Column] = {}
    max_aliases: Dict[str, exp.Column] = {}
    pivot_agg_by_alias: Dict[str, Tuple[str, exp.Case]] = {}
    window_rank_by_alias: Dict[str, exp.Window] = {}

    for idx, p in enumerate(sel.expressions):
        out_al = (
            positional_aliases[idx]
            if (positional_aliases and idx < len(positional_aliases) and positional_aliases[idx])
            else (p.alias_or_name or "").lower()
        )
        inner_e = p.this if isinstance(p, exp.Alias) else p
        if not out_al or out_al == "*":
            continue
        proj_expr_by_alias[out_al] = inner_e
        unwrapped_e = _unwrap(inner_e)

        agg_cand = unwrapped_e
        while isinstance(agg_cand, (exp.Cast, exp.TryCast, exp.Round)) and agg_cand.this is not None:
            agg_cand = _unwrap(agg_cand.this)
        if isinstance(agg_cand, exp.Anonymous) and (agg_cand.name or "").upper() == "ROUND" and agg_cand.expressions:
            agg_cand = _unwrap(agg_cand.expressions[0])

        non_rev_list = _find_non_reversible_in_expr(unwrapped_e, dialect)
        if non_rev_list:
            non_rev_aliases.add(out_al)
            inner_col = unwrapped_e.find(exp.Column) if unwrapped_e else None
            if inner_col is not None:
                s_slot, s_col = _resolve_col_target(inner_col, alias_map, local_cols, default_slot)
                s_phys = slot_to_phys.get(s_slot, s_slot)
                src_ref = f"«{s_phys}.{s_col}»"
            else:
                src_ref = "таблицы-источника"
            for nr in non_rev_list:
                _log(
                    "warn",
                    f"⚠️ Проекция колонки «{out_al}»: обнаружена {nr} — математически обратить операцию для точного вычисления поля {src_ref} невозможно (в источник подставлено базовое значение, а при построчной сверке колонка «{out_al}» помечена как необратимая).",
                )

        if isinstance(agg_cand, (exp.Sum, exp.Count, exp.Avg, exp.Min, exp.Max)) and isinstance(
            _unwrap(agg_cand.this), exp.Case
        ):
            agg_kind = "COUNT" if isinstance(agg_cand, exp.Count) else "SUM"
            pivot_agg_by_alias[out_al] = (agg_kind, _unwrap(agg_cand.this))
        elif isinstance(agg_cand, exp.Coalesce) and isinstance(
            _unwrap(agg_cand.this), (exp.Sum, exp.Count)
        ) and isinstance(_unwrap(_unwrap(agg_cand.this).this), exp.Case):
            agg_node = _unwrap(agg_cand.this)
            agg_kind = "COUNT" if isinstance(agg_node, exp.Count) else "SUM"
            pivot_agg_by_alias[out_al] = (agg_kind, _unwrap(agg_node.this))
        elif isinstance(agg_cand, exp.Count):
            if isinstance(agg_cand.this, exp.Distinct) and agg_cand.this.expressions:
                first_d = _unwrap(agg_cand.this.expressions[0])
                if isinstance(first_d, exp.Column):
                    count_distinct_aliases[out_al] = first_d
            else:
                if isinstance(_unwrap(agg_cand.this), exp.Column):
                    count_col_aliases[out_al] = _unwrap(agg_cand.this)
                count_aliases.add(out_al)
        elif isinstance(agg_cand, exp.Min) and isinstance(_unwrap(agg_cand.this), exp.Column):
            min_aliases[out_al] = _unwrap(agg_cand.this)
        elif isinstance(agg_cand, exp.Max) and isinstance(_unwrap(agg_cand.this), exp.Column):
            max_aliases[out_al] = _unwrap(agg_cand.this)
        elif isinstance(agg_cand, exp.Sum) or (
            isinstance(agg_cand, exp.Coalesce) and isinstance(_unwrap(agg_cand.this), exp.Sum)
        ):
            sum_node = agg_cand if isinstance(agg_cand, exp.Sum) else _unwrap(agg_cand.this)
            sum_aliases[out_al] = sum_node.this
        elif isinstance(agg_cand, exp.Window):
            window_rank_by_alias[out_al] = agg_cand

    join_eq_pairs, left_joined_slots, non_eq_join_preds = extract_join_structures(
        sel, alias_map, local_cols, default_slot
    )

    join_cols_by_slot: Dict[str, Set[str]] = {s: set() for s in involved_slots}
    for lt, lc, rt, rc in join_eq_pairs:
        join_cols_by_slot.setdefault(lt, set()).add(lc)
        join_cols_by_slot.setdefault(rt, set()).add(rc)

    where_c = sel.args.get("where")
    only_where_preds = split_and(where_c.this if where_c else None)
    qualify_c = sel.args.get("qualify")
    qualify_preds = split_and(qualify_c.this if qualify_c else None)
    where_preds = only_where_preds + qualify_preds + non_eq_join_preds
    having_c = sel.args.get("having")
    having_preds = split_and(having_c.this if having_c else None)

    for wp in where_preds:
        for nr in _find_non_reversible_in_expr(wp, dialect):
            _log(
                "warn",
                f"⚠️ Условие фильтрации ({wp.sql(dialect)}): обнаружена {nr} — подобрать проходящее значение аналитически невозможно, проверьте колонку источника вручную.",
            )

    anti_join_skipped_slots: Set[str] = set()
    for wp in only_where_preds:
        u_wp = _unwrap(wp)
        if isinstance(u_wp, exp.Is) and isinstance(u_wp.expression, exp.Null):
            is_neg = bool(u_wp.args.get("negated") or "NOT" in u_wp.sql().upper())
            if not is_neg:
                col_n = u_wp.this if isinstance(u_wp.this, exp.Column) else u_wp.this.find(exp.Column)
                if col_n is not None:
                    slot_t, c_null = _resolve_col_target(col_n, alias_map, local_cols, default_slot)
                    if slot_t in left_joined_slots:
                        anti_join_skipped_slots.add(slot_t)
                        _log(
                            "join",
                            f"Обнаружен паттерн Anti-Join (LEFT JOIN «{slot_to_phys.get(slot_t, slot_t)}» + WHERE {c_null} IS NULL): пропускаем генерацию строк в «{slot_to_phys.get(slot_t, slot_t)}», чтобы не заблокировать выборку.",
                        )

    min_group_rows_from_having = 1
    having_cd_targets: List[Tuple[str, str, int]] = []
    for hp in having_preds:
        cnt_node = hp.find(exp.Count)
        if isinstance(hp, (exp.GT, exp.GTE, exp.EQ)) and cnt_node is not None:
            lit_n = _to_number(_lit_to_py(hp.right) or _lit_to_py(hp.left))
            if lit_n is not None and lit_n >= 1:
                need_k = int(lit_n) + (1 if isinstance(hp, exp.GT) else 0)
                min_group_rows_from_having = max(min_group_rows_from_having, min(need_k, 10))
                if isinstance(cnt_node.this, exp.Distinct) and cnt_node.this.expressions:
                    d_col = _unwrap(cnt_node.this.expressions[0])
                    if isinstance(d_col, exp.Column):
                        h_s, h_c = _resolve_col_target(d_col, alias_map, local_cols, default_slot)
                        having_cd_targets.append((h_s, h_c, min(need_k, 10)))

    for wp in only_where_preds + qualify_preds:
        u_wp = _unwrap(wp)
        if isinstance(u_wp, exp.EQ):
            l_u, r_u = _unwrap(u_wp.left), _unwrap(u_wp.right)
            if isinstance(l_u, exp.Column) and (l_u.name or "").lower() in window_rank_by_alias:
                lit_k = _to_number(_lit_to_py(r_u))
                if lit_k is not None and lit_k > 1:
                    for dr in desired_rows:
                        dr.setdefault((l_u.name or "").lower(), int(lit_k))
            elif isinstance(r_u, exp.Window):
                lit_k = _to_number(_lit_to_py(l_u))
                if lit_k is not None and lit_k > 1:
                    window_rank_by_alias["__qualify_rn__"] = r_u
                    for dr in desired_rows:
                        dr["__qualify_rn__"] = int(lit_k)
            elif isinstance(l_u, exp.Window):
                lit_k = _to_number(_lit_to_py(r_u))
                if lit_k is not None and lit_k > 1:
                    window_rank_by_alias["__qualify_rn__"] = l_u
                    for dr in desired_rows:
                        dr["__qualify_rn__"] = int(lit_k)

    generated_by_slot: Dict[str, List[Dict[str, Any]]] = {s: [] for s in involved_slots}
    locked_history_by_slot: Dict[str, List[Dict[str, Any]]] = {s: [] for s in involved_slots}
    emitted_rivals_by_part: Dict[str, int] = {}
    max_existing_len = max((len(local_existing.get(s, [])) for s in involved_slots), default=0)
    seq_counter = max_existing_len

    has_multi_pivot_aggs = len(pivot_agg_by_alias) >= 2

    for t_row in desired_rows:
        inherited_no_merge = bool(t_row.get("__no_key_merge__"))
        t_row_low = {str(k).lower(): v for k, v in t_row.items() if not str(k).startswith("_") or k == "__qualify_rn__"}

        group_repeat = min_group_rows_from_having
        for c_al in count_aliases:
            if c_al in t_row_low and t_row_low[c_al] not in (None, ""):
                c_num = _to_number(t_row_low[c_al])
                if c_num is not None and 1 <= int(c_num) <= 10:
                    group_repeat = max(group_repeat, int(c_num))
                    if group_repeat > 1:
                        _log("rule", f"Агрегат COUNT ({c_al} = {group_repeat}): размножаем группу на {group_repeat} стр. детализации.")

        non_null_col_counts: Dict[Tuple[str, str], int] = {}
        max_count_by_slot: Dict[str, int] = {}
        for cc_al, cc_node in count_col_aliases.items():
            if cc_al in t_row_low and t_row_low[cc_al] not in (None, ""):
                cc_num = _to_number(t_row_low[cc_al])
                if cc_num is not None and int(cc_num) >= 0:
                    ccs, ccc = _resolve_col_target(cc_node, alias_map, local_cols, default_slot)
                    non_null_col_counts[(ccs, ccc)] = int(cc_num)
                    max_count_by_slot[ccs] = max(max_count_by_slot.get(ccs, 0), int(cc_num))

        zero_count_left_slots: Set[str] = {
            s for s, m_cnt in max_count_by_slot.items()
            if m_cnt == 0 and s in left_joined_slots
        }

        min_col_targets: Dict[Tuple[str, str], Any] = {}
        max_col_targets: Dict[Tuple[str, str], Any] = {}
        for m_al, m_col in min_aliases.items():
            if m_al in t_row_low and t_row_low[m_al] not in (None, "") and not _is_explicit_null_input(t_row_low[m_al]):
                ms, mc = _resolve_col_target(m_col, alias_map, local_cols, default_slot)
                min_col_targets[(ms, mc)] = t_row_low[m_al]
        for x_al, x_col in max_aliases.items():
            if x_al in t_row_low and t_row_low[x_al] not in (None, "") and not _is_explicit_null_input(t_row_low[x_al]):
                xs, xc = _resolve_col_target(x_col, alias_map, local_cols, default_slot)
                max_col_targets[(xs, xc)] = t_row_low[x_al]

        for k_mm in set(min_col_targets.keys()) & set(max_col_targets.keys()):
            if not _values_match(min_col_targets[k_mm], max_col_targets[k_mm]):
                group_repeat = max(group_repeat, 2)
                _log("rule", f"Одновременные MIN и MAX по колонке «{k_mm[1]}» ({min_col_targets[k_mm]} .. {max_col_targets[k_mm]}): распределяем границы по разным строкам группы.")

        count_distinct_targets: List[Tuple[str, str, int]] = []
        for cd_al, cd_col in count_distinct_aliases.items():
            if cd_al in t_row_low and t_row_low[cd_al] not in (None, ""):
                cd_num = _to_number(t_row_low[cd_al])
                if cd_num is not None and int(cd_num) >= 1:
                    cds, cdc = _resolve_col_target(cd_col, alias_map, local_cols, default_slot)
                    count_distinct_targets.append((cds, cdc, int(cd_num)))
                    group_repeat = max(group_repeat, min(int(cd_num), 10))
                    if int(cd_num) > 1:
                        _log("rule", f"Агрегат COUNT(DISTINCT {cdc}) = {int(cd_num)}: генерируем {int(cd_num)} уникальных значений в группе.")

        for h_s, h_c, h_cnt in having_cd_targets:
            if not any(cds == h_s and cdc == h_c for cds, cdc, _ in count_distinct_targets):
                count_distinct_targets.append((h_s, h_c, h_cnt))
                group_repeat = max(group_repeat, h_cnt)
                _log("rule", f"Ограничение HAVING COUNT(DISTINCT {h_c}) >= {h_cnt}: генерируем {h_cnt} уникальных значений в группе.")

        active_win_node: Optional[exp.Window] = None
        active_win_alias: str = ""
        win_target_rank = 1
        for w_al, w_node in window_rank_by_alias.items():
            if w_al in t_row_low and t_row_low[w_al] not in (None, ""):
                w_num = _to_number(t_row_low[w_al])
                if w_num is not None and int(w_num) > 1:
                    active_win_node = w_node
                    active_win_alias = w_al
                    win_target_rank = min(int(w_num), 10)
                    break

        base_row_by_tbl: Dict[str, Dict[str, Any]] = {}
        locked_by_tbl: Dict[str, Set[str]] = {s: set() for s in involved_slots}

        for s_idx, slot in enumerate(involved_slots):
            c_defs = local_defs.get(slot) or [
                {"name": c, "type": "VARCHAR(100)"} for c in sorted(local_cols.get(slot, set()))
            ]
            slot_offset = seq_counter + (s_idx * 100 if has_self_join else 0)
            base_row_by_tbl[slot] = generate_random_fn(
                c_defs, count=1, start_offset=slot_offset, filter_hints=filter_hints
            )[0]
        seq_counter += 1

        for (ms, mc), m_val in min_col_targets.items():
            if ms in base_row_by_tbl:
                base_row_by_tbl[ms][f"__min__{mc}"] = m_val
        for (xs, xc), x_val in max_col_targets.items():
            if xs in base_row_by_tbl:
                base_row_by_tbl[xs][f"__max__{xc}"] = x_val

        for k_col, k_val in t_row_low.items():
            if k_col not in proj_expr_by_alias and k_col != "__qualify_rn__" and k_val not in (None, ""):
                for cand_slot in involved_slots:
                    if k_col in local_cols.get(cand_slot, set()):
                        base_row_by_tbl[cand_slot][k_col] = "NULL" if _is_explicit_null_input(k_val) else k_val
                        locked_by_tbl[cand_slot].add(k_col)

        # Шаг А: Прямые колонки в SELECT
        for out_al, expr_node in proj_expr_by_alias.items():
            if out_al in non_rev_aliases:
                continue
            if has_multi_pivot_aggs and out_al in pivot_agg_by_alias:
                continue
            if out_al in t_row_low and t_row_low[out_al] not in (None, ""):
                raw_val = t_row_low[out_al]
                eff_val = "NULL" if _is_explicit_null_input(raw_val) else raw_val
                if isinstance(_unwrap(expr_node), exp.Column):
                    _solve_projection_expr(
                        expr_node, eff_val, base_row_by_tbl, locked_by_tbl,
                        alias_map, local_cols, default_slot,
                    )

        # Шаг Б: Предварительный прогон однотабличных условий WHERE и JOIN ON
        # (пропускаем только BETWEEN и проверки > 0 / >= 0, чтобы они не лочили дефолты раньше Шага В)
        for wp in only_where_preds + non_eq_join_preds:
            u_wp = _unwrap(wp)
            if isinstance(u_wp, exp.Between):
                continue
            if isinstance(u_wp, (exp.GT, exp.GTE)):
                lit_b = _to_number(
                    _lit_to_py(u_wp.right) if isinstance(u_wp.left, exp.Column) else _lit_to_py(u_wp.left)
                )
                if lit_b is not None and lit_b <= 0:
                    continue
            cols_in_wp = list(wp.find_all(exp.Column))
            slots_in_wp = {_resolve_col_target(c, alias_map, local_cols, default_slot)[0] for c in cols_in_wp}
            if len(slots_in_wp) <= 1:
                _apply_predicate_truth(
                    wp, True, base_row_by_tbl, locked_by_tbl,
                    alias_map, local_cols, default_slot, overwrite_locked=True,
                )

        # Шаг В: Составные формулы и агрегаты в SELECT
        for out_al, expr_node in proj_expr_by_alias.items():
            if out_al in non_rev_aliases:
                continue
            if has_multi_pivot_aggs and out_al in pivot_agg_by_alias:
                continue
            if out_al in t_row_low and t_row_low[out_al] not in (None, ""):
                raw_val = t_row_low[out_al]
                eff_val = "NULL" if _is_explicit_null_input(raw_val) else raw_val
                if not isinstance(_unwrap(expr_node), exp.Column):
                    _solve_projection_expr(
                        expr_node, eff_val, base_row_by_tbl, locked_by_tbl,
                        alias_map, local_cols, default_slot,
                    )
                    _log("rule", f"Обращение формулы SELECT ({expr_node.sql(dialect)} = '{eff_val}'): подобраны значения базовых колонок.")

        coalesce_skipped_slots: Set[str] = {
            s for s in left_joined_slots if base_row_by_tbl.get(s, {}).get("__skip_left_join__")
        }
        for cs_slot in coalesce_skipped_slots:
            _log(
                "join",
                f"В COALESCE выбран дефолтный литерал на LEFT JOIN «{slot_to_phys.get(cs_slot, cs_slot)}»: пропускаем генерацию записи в правой таблице.",
            )
        skipped_right_slots: Set[str] = coalesce_skipped_slots | anti_join_skipped_slots | zero_count_left_slots
        reused_shared_slots: Set[str] = set()

        # Шаг Г: Синхронизация ключей JOIN
        for lt, lc, rt, rc in join_eq_pairs:
            if rt in skipped_right_slots and lt not in skipped_right_slots:
                if rt in coalesce_skipped_slots and lc not in locked_by_tbl.get(lt, set()):
                    base_row_by_tbl[lt][lc] = ""
                    locked_by_tbl[lt].add(lc)
                continue
            if lt in skipped_right_slots and rt not in skipped_right_slots:
                if lt in coalesce_skipped_slots and rc not in locked_by_tbl.get(rt, set()):
                    base_row_by_tbl[rt][rc] = ""
                    locked_by_tbl[rt].add(rc)
                continue

            lt_excl = lt in local_exclusive
            rt_excl = rt in local_exclusive

            if lt_excl and not rt_excl:
                ref_rows = local_existing.get(rt) or []
                desired_ref_vals = {
                    k: v for k, v in base_row_by_tbl.get(rt, {}).items()
                    if k in locked_by_tbl.get(rt, set()) and not str(k).startswith("__")
                }
                exact_ref = next(
                    (
                        r for r in ref_rows
                        if all(_values_match(r.get(k), v) for k, v in desired_ref_vals.items())
                        and r.get(rc) not in (None, "")
                    ),
                    None,
                )
                if exact_ref is not None:
                    base_row_by_tbl[lt][lc] = exact_ref[rc]
                    locked_by_tbl[lt].add(lc)
                    reused_shared_slots.add(rt)
                    _log("join", f"Общий справочник «{slot_to_phys.get(rt, rt)}»: найден существующий ключ {rc} = {exact_ref[rc]}.")
                    continue

            if rt_excl and not lt_excl:
                ref_rows = local_existing.get(lt) or []
                desired_ref_vals = {
                    k: v for k, v in base_row_by_tbl.get(lt, {}).items()
                    if k in locked_by_tbl.get(lt, set()) and not str(k).startswith("__")
                }
                exact_ref = next(
                    (
                        r for r in ref_rows
                        if all(_values_match(r.get(k), v) for k, v in desired_ref_vals.items())
                        and r.get(lc) not in (None, "")
                    ),
                    None,
                )
                if exact_ref is not None:
                    base_row_by_tbl[rt][rc] = exact_ref[lc]
                    locked_by_tbl[rt].add(rc)
                    reused_shared_slots.add(lt)
                    _log("join", f"Общий справочник «{slot_to_phys.get(lt, lt)}»: найден существующий ключ {lc} = {exact_ref[lc]}.")
                    continue

            l_locked = lc in locked_by_tbl.get(lt, set())
            r_locked = rc in locked_by_tbl.get(rt, set())
            if l_locked and not r_locked:
                base_row_by_tbl[rt][rc] = base_row_by_tbl[lt][lc]
                locked_by_tbl[rt].add(rc)
            elif r_locked and not l_locked:
                base_row_by_tbl[lt][lc] = base_row_by_tbl[rt][rc]
                locked_by_tbl[lt].add(lc)
            else:
                rt_locked_attrs = {
                    k: base_row_by_tbl[rt].get(k)
                    for k in locked_by_tbl.get(rt, set())
                    if k != rc and not str(k).startswith("__")
                }
                prev_matched_parent = (
                    next(
                        (
                            pr for pr in generated_by_slot.get(rt, [])
                            if all(_values_match(pr.get(k), v) for k, v in rt_locked_attrs.items())
                            and pr.get(rc) not in (None, "")
                        ),
                        None,
                    )
                    if rt_locked_attrs
                    else None
                )
                if prev_matched_parent is not None:
                    shared_key_val = prev_matched_parent[rc]
                else:
                    existing_keys = {
                        _to_number(er.get(rc))
                        for er in (local_existing.get(rt) or []) + (local_existing.get(lt) or [])
                        if _to_number(er.get(rc)) is not None
                    }
                    cand_key = base_row_by_tbl[rt].get(rc) if has_self_join else (base_row_by_tbl[lt].get(lc) or seq_counter)
                    if _to_number(cand_key) in existing_keys:
                        cand_key = int(max(existing_keys)) + seq_counter
                    shared_key_val = cand_key

                base_row_by_tbl[lt][lc] = shared_key_val
                base_row_by_tbl[rt][rc] = shared_key_val
                locked_by_tbl[lt].add(lc)
                locked_by_tbl[rt].add(rc)
            _log(
                "join",
                f"Синхронизация ключа JOIN: {slot_to_phys.get(lt, lt)}.{lc} = {slot_to_phys.get(rt, rt)}.{rc} = {base_row_by_tbl[lt][lc]}.",
            )

        # Шаг Д: Полный прогон условий WHERE / JOIN ON (условия ON имеют приоритет над дефолтами)
        for wp in where_preds:
            is_join_on_pred = wp in non_eq_join_preds
            _apply_predicate_truth(
                wp, True, base_row_by_tbl, locked_by_tbl,
                alias_map, local_cols, default_slot, overwrite_locked=is_join_on_pred,
            )
        if where_preds:
            _log("rule", f"Применены ограничения фильтрации WHERE / JOIN ON ({len(where_preds)} усл.).")

        for slot in involved_slots:
            phys_t = slot_to_phys.get(slot, slot)
            for anti_p in anti_preds_by_table.get(phys_t, []):
                _apply_predicate_truth(
                    anti_p, False, base_row_by_tbl, locked_by_tbl,
                    {slot: {"table": slot}}, local_cols, slot, overwrite_locked=False,
                )
                _log("rule", f"Анти-ограничение NOT EXISTS для «{phys_t}»: условие ({anti_p.sql(dialect)}) обращено в FALSE.")

        subq_extra = _solve_where_subquery_predicates(
            where_preds,
            base_row_by_tbl,
            locked_by_tbl,
            alias_map,
            local_cols,
            local_defs,
            local_existing,
            local_exclusive,
            intermediate_nodes_set,
            filter_hints,
            anti_preds_by_table,
            generate_random_fn,
            default_slot,
            step_events=step_events,
            dialect=dialect,
            known_query_asts=known_query_asts,
        )
        for k_t, k_r in subq_extra.items():
            generated_by_slot.setdefault(k_t, []).extend(k_r)

        for hp in having_preds:
            for agg_node in hp.find_all((exp.Sum, exp.Avg, exp.Min, exp.Max)):
                if isinstance(agg_node.this, exp.Column) and isinstance(hp, (exp.GT, exp.GTE, exp.EQ, exp.LT, exp.LTE)):
                    fake_cmp = hp.copy()
                    for sub_a in fake_cmp.find_all((exp.Sum, exp.Avg, exp.Min, exp.Max)):
                        sub_a.replace(agg_node.this.copy())
                    _apply_predicate_truth(
                        fake_cmp, True, base_row_by_tbl, locked_by_tbl,
                        alias_map, local_cols, default_slot, overwrite_locked=False,
                    )

        cond_bucket_preds: List[exp.Expression] = []
        if has_multi_pivot_aggs:
            active_pivots = [
                (p_al, p_kind, p_case, t_row_low[p_al])
                for p_al, (p_kind, p_case) in pivot_agg_by_alias.items()
                if p_al in t_row_low
                and t_row_low[p_al] not in (None, "")
                and (_to_number(t_row_low[p_al]) is None or _to_number(t_row_low[p_al]) > 0)
            ]
            all_cond_counts = all(
                p_kind == "COUNT" or (
                    list(p_case.args.get("ifs") or [])
                    and _lit_to_py(_unwrap(p_case.args.get("ifs")[0].args.get("true"))) == 1
                )
                for _, p_kind, p_case, _ in active_pivots
            )
            if active_pivots and all_cond_counts and sum_aliases:
                for _, _, p_case, p_val in active_pivots:
                    ifs_l = list(p_case.args.get("ifs") or [])
                    if ifs_l:
                        cnt_b = max(1, min(int(_to_number(p_val) or 1), 10))
                        cond_bucket_preds.extend([ifs_l[0].this] * cnt_b)
                if cond_bucket_preds:
                    group_repeat = max(group_repeat, len(cond_bucket_preds))
            elif active_pivots:
                emit_pivot_agg_rows(
                    active_pivots, involved_slots, default_slot, skipped_right_slots,
                    reused_shared_slots, base_row_by_tbl, locked_by_tbl, alias_map,
                    local_cols, seq_counter, generated_by_slot, _log,
                )
                continue

        if active_win_node is not None and win_target_rank > 1:
            part_key_s, existing_better_cnt = _count_existing_better_rows_in_partition(
                active_win_node, active_win_alias, t_row_low, win_target_rank, desired_rows
            )
            already_emitted_rivals = emitted_rivals_by_part.get(part_key_s, 0)
            missing_rivals = max(0, (win_target_rank - 1) - existing_better_cnt - already_emitted_rivals)
            emit_window_rival_rows(
                active_win_node, win_target_rank, involved_slots, default_slot,
                base_row_by_tbl, locked_by_tbl, alias_map, local_cols,
                seq_counter, generated_by_slot, _log,
                missing_rivals_count=missing_rivals,
            )
            emitted_rivals_by_part[part_key_s] = already_emitted_rivals + missing_rivals

        emit_hierarchical_group_rows(
            involved_slots=involved_slots,
            default_slot=default_slot,
            skipped_right_slots=skipped_right_slots,
            reused_shared_slots=reused_shared_slots,
            left_joined_slots=left_joined_slots,
            join_eq_pairs=join_eq_pairs,
            join_cols_by_slot=join_cols_by_slot,
            base_row_by_tbl=base_row_by_tbl,
            locked_by_tbl=locked_by_tbl,
            locked_history_by_slot=locked_history_by_slot,
            generated_by_slot=generated_by_slot,
            t_row_low=t_row_low,
            group_repeat=group_repeat,
            seq_counter=seq_counter,
            has_self_join=has_self_join,
            inherited_no_merge=inherited_no_merge,
            win_target_rank=win_target_rank,
            sum_aliases=sum_aliases,
            min_col_targets=min_col_targets,
            max_col_targets=max_col_targets,
            count_distinct_targets=count_distinct_targets,
            alias_map=alias_map,
            local_cols=local_cols,
            local_defs=local_defs,
            slot_to_phys=slot_to_phys,
            log_fn=_log,
            non_null_col_counts=non_null_col_counts,
            cond_bucket_preds=cond_bucket_preds,
        )

    ordered_slots = (
        [s for s in involved_slots if s != default_slot] + [default_slot]
        if has_self_join
        else list(generated_by_slot.keys())
    )
    for extra_s in generated_by_slot.keys():
        if extra_s not in ordered_slots:
            ordered_slots.append(extra_s)

    generated_by_table: Dict[str, List[Dict[str, Any]]] = {}
    for slot in ordered_slots:
        phys_t = slot_to_phys.get(slot, slot)
        generated_by_table.setdefault(phys_t, []).extend(generated_by_slot.get(slot, []))

    return generated_by_table


def _solve_query_node(
    query_ast: Optional[exp.Expression],
    desired_rows: List[Dict[str, Any]],
    cols_by_table: Dict[str, Set[str]],
    col_defs_by_table: Dict[str, List[Dict[str, str]]],
    existing_rows_by_table: Dict[str, List[Dict[str, Any]]],
    exclusive_set: Set[str],
    intermediate_nodes_set: Set[str],
    filter_hints: Dict[str, Any],
    anti_preds_by_table: Dict[str, List[exp.Expression]],
    generate_random_fn: Any,
    step_events: Optional[List[Dict[str, str]]] = None,
    dialect: str = "postgres",
    known_query_asts: Optional[Dict[str, exp.Expression]] = None,
) -> Dict[str, List[Dict[str, Any]]]:
    branches = _collect_union_selects(query_ast)
    if not branches or not desired_rows:
        return {}

    base_positional_aliases = [
        (p.alias_or_name or "").lower()
        for p in branches[0].expressions
    ]

    cleaned_desired: List[Dict[str, Any]] = []
    for r in desired_rows:
        locked_list = r.get("__locked_cols__")
        no_merge_flag = bool(r.get("__no_key_merge__"))
        if locked_list:
            locked_set = set(locked_list)
            item = {k: ("NULL" if v == "" else v) for k, v in r.items() if k in locked_set}
        else:
            item = {k: v for k, v in r.items() if not str(k).startswith("_")}
        if no_merge_flag:
            item["__no_key_merge__"] = True
        cleaned_desired.append(item)

    if len(branches) == 1:
        return _solve_single_select(
            branches[0],
            cleaned_desired,
            cols_by_table,
            col_defs_by_table,
            existing_rows_by_table,
            exclusive_set,
            intermediate_nodes_set,
            filter_hints,
            anti_preds_by_table,
            generate_random_fn,
            positional_aliases=base_positional_aliases,
            step_events=step_events,
            dialect=dialect,
            known_query_asts=known_query_asts,
        )

    rows_by_branch_idx: Dict[int, List[Dict[str, Any]]] = {}
    num_b = len(branches)
    for row_idx, r in enumerate(cleaned_desired):
        r_low = {str(k).lower(): v for k, v in r.items() if not str(k).startswith("_")}
        best_idx = max(
            range(num_b),
            key=lambda idx: (
                _score_union_branch(
                    branches[idx],
                    r_low,
                    positional_aliases=base_positional_aliases,
                    known_query_asts=known_query_asts,
                ),
                -((idx - (row_idx % num_b)) % num_b),
            ),
        )
        rows_by_branch_idx.setdefault(best_idx, []).append(r)

    if step_events is not None:
        dist_str = ", ".join(f"ветка #{b_i + 1}: {len(b_r)} стр." for b_i, b_r in sorted(rows_by_branch_idx.items()))
        step_events.append({
            "type": "union",
            "text": f"Маршрутизация UNION ({num_b} ветки) по константам и фильтрам: {dist_str}.",
        })

    combined_out: Dict[str, List[Dict[str, Any]]] = {}
    for b_idx, b_rows in rows_by_branch_idx.items():
        b_res = _solve_single_select(
            branches[b_idx],
            b_rows,
            cols_by_table,
            col_defs_by_table,
            existing_rows_by_table,
            exclusive_set,
            intermediate_nodes_set,
            filter_hints,
            anti_preds_by_table,
            generate_random_fn,
            positional_aliases=base_positional_aliases,
            step_events=step_events,
            dialect=dialect,
            known_query_asts=known_query_asts,
        )
        for k_tbl, k_rows in b_res.items():
            combined_out.setdefault(k_tbl, []).extend(k_rows)

    return combined_out


__all__ = [
    "NON_REVERSIBLE_FUNC_NAMES",
    "_is_explicit_null_input",
    "_find_non_reversible_in_expr",
    "find_non_reversible_output_columns",
    "_collect_union_selects",
    "_resolve_upstream_col_literal",
    "_score_union_branch",
    "_count_existing_better_rows_in_partition",
    "_solve_where_subquery_predicates",
    "_solve_single_select",
    "_solve_query_node",
]