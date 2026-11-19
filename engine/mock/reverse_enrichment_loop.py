# Файл: engine/mock/reverse_enrichment_loop.py
# -*- coding: utf-8 -*-
"""
Итеративный цикл самопроверки в DuckDB и адресного дообогащения через Сыщика (Detective Enrichment Loop):
- Верификация в DuckDB, трассировка колонок и коррекция дрейфа выделены в engine/mock/reverse_drift_and_verify.py.
- Адресное исправление отсечённых строк по culprit_preds / culprit_joins Сыщика и цепочке WHERE/JOIN ON
  с отсевом тупиковых веток UNION через _score_union_branch.
- 4 предохранителя (заморозка _frozen против «Перетягивания каната», устранение Fan-out дублей,
  монотонный откат и мгновенный выход Zero-Delta при противоречиях в WHERE).
"""

import copy
import json
from typing import Any, Dict, List, Optional, Set, Tuple
import sqlglot
from sqlglot import exp

from engine.core.predicate_rules import extract_alias_map, split_and
from engine.mock.reverse_agg_window_helper import extract_join_structures
from engine.mock.reverse_drift_and_verify import (
    HAS_DUCKDB,
    _collect_linked_keys_for_target_row,
    _collect_where_constrained_cols,
    _detect_contradictory_where_predicates,
    _get_detective_engine_cls,
    _is_avg_projection_col,
    _open_duckdb_with_proposals,
    _proposals_signature,
    _row_matches_composite_keys,
    _trace_col_to_staging_candidates,
    _try_fix_value_or_rank_drift,
    _verify_proposals_in_duckdb,
    _extract_target_key_cols_from_ast,
)
from engine.mock.reverse_expr_solver import (
    _apply_predicate_truth,
    _to_number,
    _values_match,
)
from engine.mock.reverse_select_solver import (
    _collect_union_selects,
    _find_non_reversible_in_expr,
    _is_explicit_null_input,
    _score_union_branch,
)

try:
    import duckdb
except ImportError:
    pass

MAX_ENRICHMENT_CYCLES = 4


def _map_pred_columns_to_staging_table(
    pred: exp.Expression,
    source_node_name: str,
    stg_t: str,
    stg_cols: Set[str],
    cols_by_table: Dict[str, Set[str]],
    proposed_rows_by_tbl: Dict[str, List[Dict[str, Any]]],
    wt_map: Dict[str, Dict[str, Any]],
    known_query_asts: Dict[str, exp.Expression],
) -> Optional[exp.Expression]:
    mapped = pred.copy()
    node_key = source_node_name.split("::cte::")[-1].lower()
    found_any_col = False

    for col_node in list(mapped.find_all(exp.Column)):
        c_low = (col_node.name or "").lower()
        if not c_low:
            continue
        found_any_col = True
        col_node.set("table", None)
        if c_low in stg_cols:
            continue

        cands = _trace_col_to_staging_candidates(
            node_key, c_low, cols_by_table, proposed_rows_by_tbl, wt_map, known_query_asts
        )
        matched_phys_col = next(
            (phys_c for cand_t, phys_c in cands if cand_t == stg_t and phys_c in stg_cols),
            None,
        )
        if matched_phys_col:
            col_node.replace(exp.column(matched_phys_col))
        else:
            return None

    return mapped if found_any_col else None


def _apply_detective_culprits_to_proposals(
    engine: Any,
    det_res: Dict[str, Any],
    want_low: Dict[str, Any],
    ctas_chain: List[str],
    proposed_rows_by_tbl: Dict[str, List[Dict[str, Any]]],
    wt_map: Dict[str, Dict[str, Any]],
    cols_by_table: Dict[str, Set[str]],
    known_query_asts: Dict[str, exp.Expression],
    events_out: List[Dict[str, str]],
) -> bool:
    changed = False
    target_node = ctas_chain[0] if ctas_chain else ""
    key_cols = _extract_target_key_cols_from_ast(target_node, want_low, known_query_asts)
    key_col = key_cols[0] if key_cols else ""
    key_val = want_low.get(key_col)
    linked_keys = _collect_linked_keys_for_target_row(
        want_low, key_cols, proposed_rows_by_tbl, wt_map,
        target_low=target_node, cols_by_table=cols_by_table, known_query_asts=known_query_asts,
    )

    phys_staging_tbls = [
        t for t in proposed_rows_by_tbl.keys()
        if not wt_map.get(t, {}).get("is_computed", False)
    ]

    candidate_preds: List[Tuple[str, str, exp.Expression]] = []
    for cp in det_res.get("culprit_preds") or []:
        parts = cp.split("|")
        if len(parts) < 3 or not parts[2].isdigit():
            continue
        nid, kind, p_idx = parts[0], parts[1], int(parts[2])
        try:
            owner, sub_cte = engine.parse_node_id(nid)
            _, sel = engine.get_select_node(owner, sub_cte)
            if _score_union_branch(sel, want_low, known_query_asts=known_query_asts) < 0:
                continue
            clause_node = sel.args.get("where") if kind == "WHERE" else sel.args.get("having")
            preds_list = split_and(clause_node.this if clause_node else None)
            if 0 <= p_idx < len(preds_list):
                candidate_preds.append((nid, kind, preds_list[p_idx]))
        except Exception:
            continue

    for q_name in ctas_chain:
        q_ast = known_query_asts.get(q_name)
        if q_ast is None:
            continue
        for sel in _collect_union_selects(q_ast):
            if _score_union_branch(sel, want_low, known_query_asts=known_query_asts) < 0:
                continue
            where_c = sel.args.get("where")
            for wp in split_and(where_c.this if where_c else None):
                candidate_preds.append((q_name, "WHERE", wp))

    for nid, kind, killer_pred in candidate_preds:
        for stg_t in phys_staging_tbls:
            stg_cols = cols_by_table.get(stg_t, set())
            mapped_p = _map_pred_columns_to_staging_table(
                killer_pred, nid, stg_t, stg_cols,
                cols_by_table, proposed_rows_by_tbl, wt_map, known_query_asts,
            )
            if mapped_p is None:
                continue

            stg_rows = proposed_rows_by_tbl.get(stg_t, [])
            target_candidates = [
                r for r in stg_rows
                if not r.get("_frozen") and _row_matches_composite_keys(r, want_low, key_cols, linked_keys)
            ]
            if not target_candidates:
                continue

            cand_row = target_candidates[-1]
            before_snap = dict(cand_row)
            row_wrap = {stg_t: cand_row}
            lock_wrap: Dict[str, Set[str]] = {stg_t: set()}
            _apply_predicate_truth(
                mapped_p, True, row_wrap, lock_wrap,
                {stg_t: {"table": stg_t}}, cols_by_table, stg_t, overwrite_locked=True,
            )
            if cand_row != before_snap:
                changed = True
                events_out.append({
                    "type": "rule",
                    "text": f"🕵️ Патч по наводке Сыщика ({nid} ➔ {kind} [{killer_pred.sql(engine.dialect)}]): исправлена строка в «{stg_t}».",
                })

    for cj in det_res.get("culprit_joins") or []:
        parts = cj.split("|JOIN_")
        if len(parts) != 2 or not parts[1].isdigit():
            continue
        nid = parts[0]
        try:
            owner, sub_cte = engine.parse_node_id(nid)
            _, sel = engine.get_select_node(owner, sub_cte)
        except Exception:
            continue

        if _score_union_branch(sel, want_low, known_query_asts=known_query_asts) < 0:
            continue

        alias_map = extract_alias_map(sel)
        if not alias_map:
            continue
        involved = list(dict.fromkeys(m["table"] for m in alias_map.values()))
        join_eq_pairs, _, _ = extract_join_structures(sel, alias_map, cols_by_table, involved[0])

        for lt, lc, rt, rc in join_eq_pairs:
            l_stg = lt if lt in phys_staging_tbls else next((t for t in phys_staging_tbls if lc in cols_by_table.get(t, set())), None)
            r_stg = rt if rt in phys_staging_tbls else next((t for t in phys_staging_tbls if rc in cols_by_table.get(t, set())), None)
            if not l_stg or not r_stg:
                continue
            l_rows = proposed_rows_by_tbl.get(l_stg, [])
            r_rows = proposed_rows_by_tbl.get(r_stg, [])
            if l_rows and r_rows:
                want_k_val = key_val if (key_col in (lc, rc) and key_val not in (None, "")) else l_rows[-1].get(lc)
                if want_k_val not in (None, ""):
                    has_match_in_r = any(_values_match(rr.get(rc), want_k_val) for rr in r_rows)
                    if not has_match_in_r:
                        unfrozen_r = [rr for rr in r_rows if not rr.get("_frozen")]
                        if unfrozen_r:
                            unfrozen_r[-1][rc] = want_k_val
                        else:
                            new_r = dict(r_rows[-1])
                            new_r[rc] = want_k_val
                            new_r["_is_new"] = True
                            new_r["_frozen"] = False
                            r_rows.append(new_r)
                        changed = True
                        events_out.append({
                            "type": "join",
                            "text": f"🔗 Синхронизация JOIN по наводке Сыщика ({l_stg}.{lc} = {r_stg}.{rc}): прописан ключ {rc} = {want_k_val} в «{r_stg}».",
                        })

    return changed


def _freeze_new_rows_for_matched(
    proposed_rows_by_tbl: Dict[str, List[Dict[str, Any]]],
    matched_target_rows: List[Dict[str, Any]],
) -> None:
    matched_key_dicts: List[Dict[str, Any]] = []
    for mr in matched_target_rows:
        k_dict = {
            str(k).lower(): v
            for k, v in mr.items()
            if (str(k).lower() == "id" or str(k).lower().endswith("_id")) and v not in (None, "")
        }
        if k_dict:
            matched_key_dicts.append(k_dict)

    for rows in proposed_rows_by_tbl.values():
        for r in rows:
            if not r.get("_is_new"):
                continue
            if matched_key_dicts:
                r_low_keys = {str(k).lower(): v for k, v in r.items() if not str(k).startswith("_")}
                is_hit = False
                for kd in matched_key_dicts:
                    common_k = [k for k in kd.keys() if k in r_low_keys]
                    if common_k and all(_values_match(r_low_keys[k], kd[k]) for k in common_k):
                        is_hit = True
                        break
                if is_hit:
                    r["_frozen"] = True
            else:
                r["_frozen"] = True


def _deduplicate_or_separate_fanout_rows(
    target_ast: exp.Expression,
    proposed_rows_by_tbl: Dict[str, List[Dict[str, Any]]],
    wt_map: Dict[str, Dict[str, Any]],
    cols_by_table: Dict[str, Set[str]],
    events_out: List[Dict[str, str]],
) -> bool:
    changed = False
    for tbl, rows in proposed_rows_by_tbl.items():
        if wt_map.get(tbl, {}).get("is_computed") or len(rows) <= 1:
            continue
        deduped: List[Dict[str, Any]] = []
        seen_sigs: Set[str] = set()
        for r in rows:
            clean_kv = {
                str(k).lower(): str(v)
                for k, v in sorted(r.items(), key=lambda x: str(x[0]))
                if not str(k).startswith("_")
            }
            sig = json.dumps(clean_kv, ensure_ascii=False, sort_keys=True)
            if sig in seen_sigs and r.get("_is_new"):
                changed = True
                continue
            seen_sigs.add(sig)
            deduped.append(r)
        if len(deduped) < len(rows):
            removed_n = len(rows) - len(deduped)
            proposed_rows_by_tbl[tbl] = deduped
            events_out.append({
                "type": "join",
                "text": f"Устранение Fan-out дублей (Режим №2 Сыщика): в таблице «{tbl}» удалено {removed_n} дублирующих строк справочника.",
            })

    if changed:
        return True

    for sel in target_ast.find_all(exp.Select):
        alias_map = extract_alias_map(sel)
        if not alias_map:
            continue
        involved = list(dict.fromkeys(m["table"] for m in alias_map.values()))
        join_eq_pairs, _, _ = extract_join_structures(sel, alias_map, cols_by_table, involved[0])
        for lt, lc, rt, rc in join_eq_pairs:
            l_rows = [r for r in proposed_rows_by_tbl.get(lt, []) if r.get("_is_new")]
            r_rows = [r for r in proposed_rows_by_tbl.get(rt, []) if r.get("_is_new")]
            if len(l_rows) >= 2 and len(r_rows) >= 2:
                if _values_match(l_rows[-1].get(lc), l_rows[0].get(lc)):
                    base_num = _to_number(l_rows[-1].get(lc))
                    new_key = int(base_num + 500) if base_num is not None else f"{l_rows[-1].get(lc)}_sep"
                    l_rows[-1][lc] = new_key
                    r_rows[-1][rc] = new_key
                    events_out.append({
                        "type": "join",
                        "text": f"Устранение Fan-out размножения на JOIN ({lt}.{lc} = {rt}.{rc}): разведены слипшиеся ключи связки (назначен ключ {new_key}).",
                    })
                    return True
    return False


def _enrich_for_missing_target_row(
    engine: Any,
    target_low: str,
    want_row: Dict[str, Any],
    want_row_idx: int,
    actual_rows: List[Dict[str, Any]],
    ctas_chain: List[str],
    proposed_rows_by_tbl: Dict[str, List[Dict[str, Any]]],
    wt_map: Dict[str, Dict[str, Any]],
    cols_by_table: Dict[str, Set[str]],
    col_defs_by_table: Dict[str, List[Dict[str, str]]],
    filter_hints: Dict[str, Any],
    anti_preds_by_table: Dict[str, List[exp.Expression]],
    generate_random_fn: Any,
    build_sql_fn: Any,
    non_reversible_cols: Dict[str, str],
    known_query_asts: Dict[str, exp.Expression],
    exclusive_srcs: List[str],
    cycle_num: int,
    events_out: List[Dict[str, str]],
) -> Tuple[bool, Optional[str]]:
    want_low = {
        str(k).lower(): ("" if _is_explicit_null_input(v) else v)
        for k, v in want_row.items()
        if not str(k).startswith("_") and v not in (None, "")
    }
    row_preview = ", ".join(
        f"{k}={v}" for k, v in list(want_low.items())[:3] if k not in non_reversible_cols
    )

    for q_name in ctas_chain:
        raw_sql = engine.queries.get(q_name, "")
        if not raw_sql:
            continue
        try:
            ast = sqlglot.parse_one(raw_sql, read=engine.dialect)
        except Exception:
            continue

        for sel in ast.find_all(exp.Select):
            where_c = sel.args.get("where")
            w_preds = split_and(where_c.this if where_c else None)
            contradiction = _detect_contradictory_where_predicates(w_preds, engine.dialect)
            if contradiction:
                reason = (
                    f"В узле «{q_name}» Сыщик обнаружил {contradiction} — "
                    f"ни одна входная строка математически не может пройти этот фильтр."
                )
                events_out.append({"type": "warn", "text": f"⏹️ Досрочный выход (Zero-Delta): {reason}"})
                return False, reason

            for wp in w_preds:
                non_rev_w = _find_non_reversible_in_expr(wp, engine.dialect)
                if non_rev_w:
                    reason = (
                        f"В узле «{q_name}» условие фильтрации WHERE [{wp.sql(engine.dialect)}] "
                        f"содержит {non_rev_w[0]} — аналитический подбор значения невозможен."
                    )
                    events_out.append({"type": "warn", "text": f"⏹️ Досрочный выход (Zero-Delta): {reason}"})
                    return False, reason

    if _try_fix_value_or_rank_drift(
        target_low, want_low, actual_rows, proposed_rows_by_tbl,
        wt_map, cols_by_table, known_query_asts, non_reversible_cols, events_out,
    ):
        return True, None

    det_res: Dict[str, Any] = {}
    det_cls = _get_detective_engine_cls()
    if HAS_DUCKDB and det_cls is not None:
        con: Optional["duckdb.DuckDBPyConnection"] = None
        try:
            cond_parts: List[str] = []
            for k, v in list(want_low.items())[:2]:
                if k in non_reversible_cols:
                    continue
                num_v = _to_number(v)
                if num_v is not None:
                    cond_parts.append(f"{k} = {num_v}")
                elif v != "":
                    esc_v = str(v).replace("'", "''")
                    cond_parts.append(f"{k} = '{esc_v}'")
            if cond_parts:
                cond_sql = " AND ".join(cond_parts)
                det = det_cls(engine)
                cond_ast = det.parse_condition_ast(cond_sql)
                state = engine.build_graph_state()
                con = _open_duckdb_with_proposals(
                    engine, ctas_chain[0], wt_map, proposed_rows_by_tbl, build_sql_fn
                )
                det_res = det._trace_no_data_on_con(
                    con, state, ctas_chain[0], cond_sql, cond_ast, depth=0
                )
        except Exception:
            det_res = {}
        finally:
            if con is not None:
                con.close()

    detective_verdict = det_res.get("verdict") or ""
    if detective_verdict:
        events_out.append({
            "type": "info",
            "text": f"🕵️ Диагноз Сыщика для целевой строки #{want_row_idx + 1} ({row_preview}): {detective_verdict}",
        })

    if _apply_detective_culprits_to_proposals(
        engine, det_res, want_low, ctas_chain, proposed_rows_by_tbl,
        wt_map, cols_by_table, known_query_asts, events_out,
    ):
        return True, None

    return False, None


def _run_detective_enrichment_loop(
    engine: Any,
    target_low: str,
    new_target_rows: List[Dict[str, Any]],
    ctas_chain: List[str],
    wt_map: Dict[str, Dict[str, Any]],
    proposed_rows_by_tbl: Dict[str, List[Dict[str, Any]]],
    cols_by_table: Dict[str, Set[str]],
    col_defs_by_table: Dict[str, List[Dict[str, str]]],
    filter_hints: Dict[str, Any],
    anti_preds_by_table: Dict[str, List[exp.Expression]],
    generate_random_fn: Any,
    build_sql_fn: Any,
    non_reversible_cols: Dict[str, str],
    known_query_asts: Dict[str, exp.Expression],
    exclusive_srcs: List[str],
    reasoning_steps: List[Dict[str, Any]],
    build_step_sql_fn: Any,
) -> Dict[str, Any]:
    ver = _verify_proposals_in_duckdb(
        engine, target_low, new_target_rows, wt_map,
        proposed_rows_by_tbl, build_sql_fn, non_reversible_cols=non_reversible_cols,
    )

    if non_reversible_cols:
        nr_items = [f"«{col}» ({desc})" for col, desc in non_reversible_cols.items()]
        reasoning_steps.append({
            "step_num": len(reasoning_steps) + 1,
            "node_name": f"Реестр необратимых функций ➔ {target_low}",
            "node_kind": "detective",
            "input_rows_count": len(new_target_rows),
            "output_summary": f"пропущено при сверке колонок: {len(non_reversible_cols)}",
            "events": [
                {
                    "type": "warn",
                    "text": f"Поля с необратимыми функциями {', '.join(nr_items)} исключены из строгой построчной сверки (точные значения вычисляются самой песочницей DuckDB).",
                }
            ],
            "query_sql": "",
            "step_sql": "",
        })

    if ver.get("ok") and ver.get("fanout_extra_count", 0) == 0:
        return ver

    best_snapshot = copy.deepcopy(proposed_rows_by_tbl)
    best_ver = dict(ver)
    target_ast = sqlglot.parse_one(engine.queries[target_low], read=engine.dialect)

    for cycle_idx in range(1, MAX_ENRICHMENT_CYCLES + 1):
        prev_sig = _proposals_signature(proposed_rows_by_tbl, wt_map)
        cycle_events: List[Dict[str, str]] = []
        matched_cnt = ver.get("matched_rows", 0)
        total_cnt = ver.get("total_new_rows", len(new_target_rows))
        fanout_cnt = ver.get("fanout_extra_count", 0)
        actual_rows = ver.get("actual_rows") or []

        cycle_events.append({
            "type": "info",
            "text": f"Итерация #{cycle_idx}: до коррекции сошлось {matched_cnt} из {total_cnt} целевых строк"
            + (f" (обнаружено лишних дублей Fan-out: +{fanout_cnt})" if fanout_cnt > 0 else "")
            + ".",
        })

        matched_idxs = ver.get("matched_indices") or []
        if matched_idxs:
            _freeze_new_rows_for_matched(
                proposed_rows_by_tbl, [new_target_rows[i] for i in matched_idxs]
            )

        early_stop_reason: Optional[str] = None
        unmatched_idxs = ver.get("unmatched_indices") or []

        if unmatched_idxs:
            for u_idx in unmatched_idxs:
                _, stop_r = _enrich_for_missing_target_row(
                    engine=engine,
                    target_low=target_low,
                    want_row=new_target_rows[u_idx],
                    want_row_idx=u_idx,
                    actual_rows=actual_rows,
                    ctas_chain=ctas_chain,
                    proposed_rows_by_tbl=proposed_rows_by_tbl,
                    wt_map=wt_map,
                    cols_by_table=cols_by_table,
                    col_defs_by_table=col_defs_by_table,
                    filter_hints=filter_hints,
                    anti_preds_by_table=anti_preds_by_table,
                    generate_random_fn=generate_random_fn,
                    build_sql_fn=build_sql_fn,
                    non_reversible_cols=non_reversible_cols,
                    known_query_asts=known_query_asts,
                    exclusive_srcs=exclusive_srcs,
                    cycle_num=cycle_idx,
                    events_out=cycle_events,
                )
                if stop_r:
                    early_stop_reason = stop_r
                    break
        elif fanout_cnt > 0:
            _deduplicate_or_separate_fanout_rows(
                target_ast, proposed_rows_by_tbl, wt_map, cols_by_table, cycle_events
            )

        new_sig = _proposals_signature(proposed_rows_by_tbl, wt_map)
        if early_stop_reason or new_sig == prev_sig:
            if not early_stop_reason:
                cycle_events.append({
                    "type": "warn",
                    "text": f"⏹️ Досрочный выход на итерации #{cycle_idx} (Zero-Delta): набор входных строк достиг неподвижной точки.",
                })
            reasoning_steps.append({
                "step_num": len(reasoning_steps) + 1,
                "node_name": f"🕵️ Самопроверка и Сыщик (Цикл #{cycle_idx})",
                "node_kind": "detective",
                "input_rows_count": total_cnt,
                "output_summary": f"сошлось {matched_cnt} из {total_cnt} стр. (досрочный выход)",
                "events": cycle_events,
                "query_sql": "",
                "step_sql": "",
            })
            break

        new_ver = _verify_proposals_in_duckdb(
            engine, target_low, new_target_rows, wt_map,
            proposed_rows_by_tbl, build_sql_fn, non_reversible_cols=non_reversible_cols,
        )
        new_matched = new_ver.get("matched_rows", 0)
        new_fanout = new_ver.get("fanout_extra_count", 0)

        if new_matched < best_ver.get("matched_rows", 0):
            proposed_rows_by_tbl.clear()
            proposed_rows_by_tbl.update(copy.deepcopy(best_snapshot))
            ver = best_ver
            cycle_events.append({
                "type": "warn",
                "text": "🛡️ Сработал монотонный предохранитель: правка задела ранее совпавшие строки — выполнен откат к лучшему снимку.",
            })
            reasoning_steps.append({
                "step_num": len(reasoning_steps) + 1,
                "node_name": f"🕵️ Самопроверка и Сыщик (Цикл #{cycle_idx})",
                "node_kind": "detective",
                "input_rows_count": total_cnt,
                "output_summary": f"сохранено {ver.get('matched_rows', 0)} из {total_cnt} стр.",
                "events": cycle_events,
                "query_sql": "",
                "step_sql": "",
            })
            break

        ver = new_ver
        if new_matched > best_ver.get("matched_rows", 0) or (
            new_matched == best_ver.get("matched_rows", 0)
            and len(new_ver.get("actual_rows") or []) >= len(best_ver.get("actual_rows") or [])
        ):
            best_snapshot = copy.deepcopy(proposed_rows_by_tbl)
            best_ver = dict(new_ver)

        if new_matched == total_cnt and new_fanout == 0:
            res_text = f"✅ Итог после дообогащения (Цикл #{cycle_idx}): сошлось {new_matched} из {total_cnt} строк (100% совпадение без дублей!)"
        elif new_fanout > 0:
            res_text = f"⚠️ Итог после дообогащения (Цикл #{cycle_idx}): сошлось {new_matched} из {total_cnt} строк (лишних дублей: {new_fanout})"
        else:
            res_text = f"🔄 Итог после дообогащения (Цикл #{cycle_idx}): сошлось {new_matched} из {total_cnt} строк (продолжаем подбор для {total_cnt - new_matched} стр.)"

        cycle_events.append({"type": "info", "text": res_text})

        reasoning_steps.append({
            "step_num": len(reasoning_steps) + 1,
            "node_name": f"🕵️ Самопроверка и Сыщик (Цикл #{cycle_idx})",
            "node_kind": "detective",
            "input_rows_count": total_cnt,
            "output_summary": f"сошлось {new_matched} из {total_cnt} стр.",
            "events": cycle_events,
            "query_sql": "",
            "step_sql": build_step_sql_fn(
                {
                    t: [r for r in rows if r.get("_is_new")]
                    for t, rows in proposed_rows_by_tbl.items()
                    if not wt_map.get(t, {}).get("is_computed")
                },
                col_defs_by_table,
                build_sql_fn,
            ),
        })

        if ver.get("ok") and new_fanout == 0:
            break

    return ver


__all__ = [
    "HAS_DUCKDB",
    "MAX_ENRICHMENT_CYCLES",
    "_get_detective_engine_cls",
    "_proposals_signature",
    "_detect_contradictory_where_predicates",
    "_open_duckdb_with_proposals",
    "_verify_proposals_in_duckdb",
    "_collect_where_constrained_cols",
    "_trace_col_to_staging_candidates",
    "_is_avg_projection_col",
    "_collect_linked_keys_for_target_row",
    "_row_matches_composite_keys",
    "_try_fix_value_or_rank_drift",
    "_map_pred_columns_to_staging_table",
    "_apply_detective_culprits_to_proposals",
    "_freeze_new_rows_for_matched",
    "_deduplicate_or_separate_fanout_rows",
    "_enrich_for_missing_target_row",
    "_run_detective_enrichment_loop",
]