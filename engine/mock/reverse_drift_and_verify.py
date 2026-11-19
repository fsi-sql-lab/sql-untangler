# Файл: engine/mock/reverse_drift_and_verify.py
# -*- coding: utf-8 -*-
"""
Модуль верификации в DuckDB, трассировки колонок стейджинга и коррекции дрейфа значений:
- Исполнение и сверка предложенных наборов строк в in-memory DuckDB (_open_duckdb_with_proposals, _verify_proposals_in_duckdb).
- Точное извлечение ключей группировки/идентификации из AST запроса (_extract_target_key_cols_from_ast).
- Рекурсивная трассировка выходных полей до физических таблиц (_trace_col_to_staging_candidates)
  и масштабирование/смещение значений при дрейфе (_try_fix_value_or_rank_drift).
"""

import json
from typing import Any, Dict, List, Optional, Set, Tuple
import sqlglot
from sqlglot import exp

from engine.core.dialect_adapter import to_duckdb_sql
from engine.core.predicate_rules import build_projection_maps, extract_alias_map, split_and
from engine.mock.reverse_expr_solver import (
    _fmt_num,
    _lit_to_py,
    _to_number,
    _unwrap,
    _values_match,
)
from engine.mock.reverse_select_solver import (
    _collect_union_selects,
    _is_explicit_null_input,
)

try:
    import duckdb
    HAS_DUCKDB = True
except ImportError:
    HAS_DUCKDB = False


def _get_detective_engine_cls() -> Any:
    for mod_path in (
        "engine.detective.detective_engine",
        "engine.detective",
        "engine.detective_engine",
    ):
        try:
            mod = __import__(mod_path, fromlist=["SQLDetectiveEngine"])
            if hasattr(mod, "SQLDetectiveEngine"):
                return getattr(mod, "SQLDetectiveEngine")
        except ImportError:
            continue
    return None


def _proposals_signature(
    proposed_rows_by_tbl: Dict[str, List[Dict[str, Any]]],
    wt_map: Optional[Dict[str, Dict[str, Any]]] = None,
) -> str:
    norm: Dict[str, List[Dict[str, str]]] = {}
    for tbl in sorted(proposed_rows_by_tbl.keys()):
        if wt_map and wt_map.get(tbl, {}).get("is_computed"):
            continue
        rows_norm = []
        for r in proposed_rows_by_tbl[tbl]:
            clean_r = {
                str(k).lower(): str(v)
                for k, v in sorted(r.items(), key=lambda x: str(x[0]))
                if not str(k).startswith("_")
            }
            rows_norm.append(clean_r)
        norm[tbl] = rows_norm
    return json.dumps(norm, ensure_ascii=False, sort_keys=True)


def _detect_contradictory_where_predicates(
    where_preds: List[exp.Expression], dialect: str = "postgres"
) -> Optional[str]:
    eq_vals: Dict[str, List[Any]] = {}
    lower_bounds: Dict[str, List[Tuple[float, bool, str]]] = {}
    upper_bounds: Dict[str, List[Tuple[float, bool, str]]] = {}

    for wp in where_preds:
        u = _unwrap(wp)
        if not isinstance(u, (exp.EQ, exp.GT, exp.GTE, exp.LT, exp.LTE)):
            continue
        left, right = _unwrap(u.left), _unwrap(u.right)
        col_n: Optional[str] = None
        lit_v: Any = None
        op_t = type(u)

        if isinstance(left, exp.Column) and not isinstance(right, exp.Column):
            col_n = f"{(left.table or '').lower()}.{left.name.lower()}".lstrip(".")
            lit_v = _lit_to_py(right)
        elif isinstance(right, exp.Column) and not isinstance(left, exp.Column):
            col_n = f"{(right.table or '').lower()}.{right.name.lower()}".lstrip(".")
            lit_v = _lit_to_py(left)
            flip_map = {exp.GT: exp.LT, exp.GTE: exp.LTE, exp.LT: exp.GT, exp.LTE: exp.GTE}
            op_t = flip_map.get(op_t, op_t)

        if not col_n or lit_v is None:
            continue

        if op_t is exp.EQ:
            prev_eqs = eq_vals.setdefault(col_n, [])
            for pv in prev_eqs:
                if not _values_match(pv, lit_v):
                    return f"противоречивые условия равенства по полю «{col_n}» ({pv} vs {lit_v})"
            prev_eqs.append(lit_v)

        num_v = _to_number(lit_v)
        if num_v is not None:
            if op_t in (exp.GT, exp.GTE):
                lower_bounds.setdefault(col_n, []).append((num_v, op_t is exp.GT, u.sql(dialect)))
            elif op_t in (exp.LT, exp.LTE):
                upper_bounds.setdefault(col_n, []).append((num_v, op_t is exp.LT, u.sql(dialect)))
            elif op_t is exp.EQ:
                lower_bounds.setdefault(col_n, []).append((num_v, False, u.sql(dialect)))
                upper_bounds.setdefault(col_n, []).append((num_v, False, u.sql(dialect)))

    for col_n in set(lower_bounds.keys()) & set(upper_bounds.keys()):
        for low_v, low_strict, low_sql in lower_bounds[col_n]:
            for high_v, high_strict, high_sql in upper_bounds[col_n]:
                if low_v > high_v or (low_v == high_v and (low_strict or high_strict)):
                    return f"несовместимый диапазон по полю «{col_n}»: [{low_sql}] И [{high_sql}]"

    return None


def _open_duckdb_with_proposals(
    engine: Any,
    target_low: str,
    wt_map: Dict[str, Dict[str, Any]],
    proposed_rows_by_tbl: Dict[str, List[Dict[str, Any]]],
    build_sql_fn: Any,
) -> "duckdb.DuckDBPyConnection":
    con = duckdb.connect(":memory:")
    for t_name, t_meta in wt_map.items():
        if t_meta.get("is_computed"):
            continue
        if "." in t_name:
            con.execute(f"CREATE SCHEMA IF NOT EXISTS {t_name.split('.')[0]}")
        cols = t_meta.get("columns") or [{"name": "id", "type": "INTEGER"}]
        rows = proposed_rows_by_tbl.get(t_name, t_meta.get("rows") or [])
        clean_rows = [{k: v for k, v in r.items() if not str(k).startswith("_")} for r in rows]
        ddl_and_ins = build_sql_fn(t_name, cols, clean_rows, include_create=True)
        for stmt in sqlglot.parse(ddl_and_ins, read=engine.dialect):
            if stmt:
                con.execute(to_duckdb_sql(stmt, engine.dialect))

    for q_name, q_sql in engine.queries.items():
        q_low = q_name.lower()
        if "." in q_low:
            con.execute(f"CREATE SCHEMA IF NOT EXISTS {q_low.split('.')[0]}")
        ast = sqlglot.parse_one(q_sql, read=engine.dialect)
        for cte in ast.find_all(exp.CTE):
            c_name = cte.alias_or_name.lower()
            try:
                con.execute(f"CREATE OR REPLACE TEMP TABLE {c_name} AS {to_duckdb_sql(cte.this, engine.dialect)}")
            except Exception:
                pass
        con.execute(f"CREATE OR REPLACE TABLE {q_low} AS {to_duckdb_sql(ast, engine.dialect)}")
        if q_low == target_low:
            break
    return con


def _verify_proposals_in_duckdb(
    engine: Any,
    target_low: str,
    new_target_rows: List[Dict[str, Any]],
    wt_map: Dict[str, Dict[str, Any]],
    proposed_rows_by_tbl: Dict[str, List[Dict[str, Any]]],
    build_sql_fn: Any,
    non_reversible_cols: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    if not HAS_DUCKDB or not new_target_rows:
        return {
            "ok": True,
            "matched_rows": len(new_target_rows),
            "total_new_rows": len(new_target_rows),
            "matched_indices": list(range(len(new_target_rows))),
            "unmatched_indices": [],
            "fanout_extra_count": 0,
            "non_reversible_cols": non_reversible_cols or {},
        }

    non_rev_map = non_reversible_cols or {}
    con: Optional["duckdb.DuckDBPyConnection"] = None
    try:
        con = _open_duckdb_with_proposals(engine, target_low, wt_map, proposed_rows_by_tbl, build_sql_fn)
        rel = con.execute(f"SELECT * FROM {target_low}")
        out_cols = [d[0].lower() for d in rel.description]
        actual_rows = [dict(zip(out_cols, r)) for r in rel.fetchall()]

        for tbl_k in list(proposed_rows_by_tbl.keys()):
            if wt_map.get(tbl_k, {}).get("is_computed") and tbl_k != target_low:
                try:
                    c_rel = con.execute(f"SELECT * FROM {tbl_k}")
                    c_cols = [d[0].lower() for d in c_rel.description]
                    c_rows = [dict(zip(c_cols, r)) for r in c_rel.fetchall()]
                    for cr in c_rows:
                        cr["_is_new"] = True
                    proposed_rows_by_tbl[tbl_k] = c_rows
                except Exception:
                    pass

        matched_indices: List[int] = []
        unmatched_indices: List[int] = []
        used_actual_indices: Set[int] = set()

        for r_idx, want_r in enumerate(new_target_rows):
            want_non_empty = {
                str(k).lower(): ("" if _is_explicit_null_input(v) else v)
                for k, v in want_r.items()
                if not str(k).startswith("_") and v not in (None, "")
            }
            if not want_non_empty:
                matched_indices.append(r_idx)
                continue

            reversible_want = {
                k: v for k, v in want_non_empty.items()
                if k in out_cols and k not in non_rev_map
            }

            hit_act_idx: Optional[int] = None
            if reversible_want:
                for a_idx, act_r in enumerate(actual_rows):
                    if all(_values_match(act_r.get(k), v) for k, v in reversible_want.items()):
                        hit_act_idx = a_idx
                        if a_idx not in used_actual_indices:
                            break
            else:
                for a_idx in range(len(actual_rows)):
                    if a_idx not in used_actual_indices:
                        hit_act_idx = a_idx
                        break

            if hit_act_idx is not None:
                matched_indices.append(r_idx)
                used_actual_indices.add(hit_act_idx)
            else:
                unmatched_indices.append(r_idx)

        existing_target_cnt = len(
            [r for r in (wt_map.get(target_low, {}).get("rows") or []) if r.get("_readonly")]
        )
        expected_total = existing_target_cnt + len(new_target_rows)
        fanout_extra = max(0, len(actual_rows) - expected_total)
        matched = len(matched_indices)

        return {
            "ok": matched == len(new_target_rows),
            "matched_rows": matched,
            "total_new_rows": len(new_target_rows),
            "actual_total_rows": len(actual_rows),
            "matched_indices": matched_indices,
            "unmatched_indices": unmatched_indices,
            "fanout_extra_count": fanout_extra,
            "actual_rows": actual_rows,
            "non_reversible_cols": non_rev_map,
        }
    except Exception as ex:
        return {
            "ok": False,
            "matched_rows": 0,
            "total_new_rows": len(new_target_rows),
            "matched_indices": [],
            "unmatched_indices": list(range(len(new_target_rows))),
            "fanout_extra_count": 0,
            "non_reversible_cols": non_rev_map,
            "error": str(ex),
        }
    finally:
        if con is not None:
            con.close()


def _collect_where_constrained_cols(known_query_asts: Dict[str, exp.Expression]) -> Set[str]:
    constrained: Set[str] = set()
    for q_ast in known_query_asts.values():
        for sel in _collect_union_selects(q_ast):
            where_c = sel.args.get("where")
            for wp in split_and(where_c.this if where_c else None):
                u = _unwrap(wp)
                if isinstance(u, (exp.EQ, exp.In)):
                    for c in u.find_all(exp.Column):
                        if c.name:
                            constrained.add(c.name.lower())
    return constrained


def _trace_col_to_staging_candidates(
    target_low: str,
    col_name: str,
    cols_by_table: Dict[str, Set[str]],
    proposed_rows_by_tbl: Dict[str, List[Dict[str, Any]]],
    wt_map: Dict[str, Dict[str, Any]],
    known_query_asts: Dict[str, exp.Expression],
) -> List[Tuple[str, str]]:
    c_low = col_name.lower()
    raw_candidates: List[Tuple[str, str]] = []
    where_fixed = _collect_where_constrained_cols(known_query_asts)

    phys_staging_tbls = {
        t for t in proposed_rows_by_tbl.keys()
        if not wt_map.get(t, {}).get("is_computed", False)
    }

    queue: List[Tuple[str, str]] = [(target_low, c_low)]
    visited: Set[Tuple[str, str]] = set()

    while queue:
        curr_node, curr_col = queue.pop(0)
        if (curr_node, curr_col) in visited:
            continue
        visited.add((curr_node, curr_col))

        if curr_node in phys_staging_tbls and curr_col in cols_by_table.get(curr_node, set()):
            if (curr_node, curr_col) not in raw_candidates:
                raw_candidates.append((curr_node, curr_col))
            continue

        q_ast = known_query_asts.get(curr_node)
        if q_ast is None:
            continue

        for sel in _collect_union_selects(q_ast):
            alias_map = extract_alias_map(sel)
            out_to_in, _ = build_projection_maps(sel)
            expr_to_scan = out_to_in.get(curr_col)
            if expr_to_scan is not None:
                for inner_c in expr_to_scan.find_all(exp.Column):
                    in_name = (inner_c.name or "").lower()
                    if not in_name:
                        continue
                    t_al = (inner_c.table or "").lower()
                    if t_al and t_al in alias_map:
                        queue.append((alias_map[t_al]["table"], in_name))
                    else:
                        for m_info in alias_map.values():
                            queue.append((m_info["table"], in_name))
            else:
                for m_info in alias_map.values():
                    src_t = m_info["table"]
                    if curr_col in cols_by_table.get(src_t, set()) or src_t in known_query_asts:
                        queue.append((src_t, curr_col))

    if not raw_candidates:
        for stg_t in sorted(phys_staging_tbls):
            if c_low in cols_by_table.get(stg_t, set()):
                raw_candidates.append((stg_t, c_low))

    def _is_dec_candidate(pair: Tuple[str, str]) -> int:
        stg_t, stg_c = pair
        for c_def in (wt_map.get(stg_t, {}).get("columns") or []):
            if (c_def.get("name") or "").lower() == stg_c:
                tp = (c_def.get("type") or "").upper()
                if any(k in tp for k in ("DEC", "NUM", "FLOAT", "DOUBLE", "REAL")):
                    return 0
        return 1

    free_cands = sorted([p for p in raw_candidates if p[1] not in where_fixed], key=_is_dec_candidate)
    fixed_cands = sorted([p for p in raw_candidates if p[1] in where_fixed], key=_is_dec_candidate)
    return free_cands + fixed_cands


def _is_avg_projection_col(
    col_name: str, known_query_asts: Dict[str, exp.Expression]
) -> bool:
    c_low = col_name.lower()
    for q_ast in known_query_asts.values():
        for sel in _collect_union_selects(q_ast):
            out_to_in, _ = build_projection_maps(sel)
            if c_low in out_to_in and out_to_in[c_low].find(exp.Avg):
                return True
    return False


def _extract_target_key_cols_from_ast(
    target_low: str,
    want_low: Dict[str, Any],
    known_query_asts: Dict[str, exp.Expression],
) -> List[str]:
    """
    Определяет ключевые колонки (измерения) целевого запроса строго по AST без угадывания по суффиксам имён:
    1) Если в запросе есть GROUP BY или агрегатные функции (SUM/COUNT/AVG/MIN/MAX) —
       ключами являются все выходные проекции SELECT, не содержащие агрегатных и оконных функций.
    2) Если запрос без агрегации — берутся колонки PARTITION BY окон, либо явные id/*_id, либо первая колонка.
    """
    if not want_low:
        return []

    q_ast = known_query_asts.get(target_low)
    sels = _collect_union_selects(q_ast) if q_ast is not None else []
    if sels:
        sel = sels[0]
        has_group_or_agg = bool(sel.args.get("group")) or (sel.find(exp.AggFunc) is not None)
        if has_group_or_agg:
            non_agg_cols: List[str] = []
            for p in sel.expressions:
                out_al = (p.alias_or_name or "").lower()
                if not out_al or out_al not in want_low:
                    continue
                if p.find(exp.AggFunc) is None and p.find(exp.Window) is None:
                    non_agg_cols.append(out_al)
            if non_agg_cols:
                return non_agg_cols

        win_node = sel.find(exp.Window)
        if win_node is not None:
            part_cols: List[str] = []
            for p_e in win_node.args.get("partition_by") or []:
                for c in p_e.find_all(exp.Column):
                    c_n = (c.name or "").lower()
                    if c_n in want_low and c_n not in part_cols:
                        part_cols.append(c_n)
            id_cols = [k for k in want_low.keys() if k == "id" or k.endswith("_id")]
            combined = list(dict.fromkeys(part_cols + id_cols))
            if combined:
                return combined

    id_cols = [k for k in want_low.keys() if k == "id" or k.endswith("_id")]
    if id_cols:
        return id_cols
    return [next(iter(want_low.keys()))]


def _collect_linked_keys_for_target_row(
    want_low: Dict[str, Any],
    key_cols: List[str],
    proposed_rows_by_tbl: Dict[str, List[Dict[str, Any]]],
    wt_map: Dict[str, Dict[str, Any]],
    target_low: Optional[str] = None,
    cols_by_table: Optional[Dict[str, Set[str]]] = None,
    known_query_asts: Optional[Dict[str, exp.Expression]] = None,
) -> Dict[str, List[Any]]:
    """
    Находит связанные ключи JOIN во всех таблицах стейджинга, чьи строки совпадают с целевой строкой
    по key_cols (включая случаи, когда ключ в SELECT переименован через выражение, например date_trunc(order_date) AS sales_month).
    """
    linked: Dict[str, List[Any]] = {}
    for k in key_cols:
        if want_low.get(k) not in (None, ""):
            linked[k] = [want_low[k]]

    # Отображаем выходные имена key_cols на физические колонки конкретных таблиц стейджинга
    stg_col_to_want_val: Dict[Tuple[str, str], Any] = {}
    if target_low and cols_by_table and known_query_asts:
        for kc in key_cols:
            w_val = want_low.get(kc)
            if w_val in (None, ""):
                continue
            for stg_t, stg_c in _trace_col_to_staging_candidates(
                target_low, kc, cols_by_table, proposed_rows_by_tbl, wt_map, known_query_asts
            ):
                stg_col_to_want_val[(stg_t, stg_c)] = w_val
                linked.setdefault(stg_c, [w_val])

    for tbl, rows in proposed_rows_by_tbl.items():
        if wt_map.get(tbl, {}).get("is_computed"):
            continue
        for r in rows:
            checks: List[Tuple[str, Any]] = []
            for kc in key_cols:
                if kc in r and want_low.get(kc) not in (None, ""):
                    checks.append((kc, want_low[kc]))
            for (st, sc), w_val in stg_col_to_want_val.items():
                if st == tbl and sc in r and all(c_name != sc for c_name, _ in checks):
                    checks.append((sc, w_val))

            if not checks:
                continue
            if all(_values_match(r.get(c_name), w_val) for c_name, w_val in checks):
                for rk, rv in r.items():
                    rk_low = str(rk).lower()
                    if (rk_low == "id" or rk_low.endswith("_id")) and rv not in (None, ""):
                        lst = linked.setdefault(rk_low, [])
                        if not any(_values_match(x, rv) for x in lst):
                            lst.append(rv)
    return linked


def _row_matches_composite_keys(
    row: Dict[str, Any],
    want_low: Dict[str, Any],
    key_cols: List[str],
    linked_keys: Optional[Dict[str, List[Any]]] = None,
) -> bool:
    """Проверяет совпадение строки стейджа по прямым или транзитивно связанным ключевым полям."""
    present_kcs = [
        kc for kc in key_cols if kc in row and want_low.get(kc) not in (None, "")
    ]
    if present_kcs and not all(_values_match(row.get(kc), want_low.get(kc)) for kc in present_kcs):
        return False

    if linked_keys:
        present_linked = [
            lk for lk in linked_keys.keys()
            if lk in row and lk not in present_kcs and linked_keys[lk]
        ]
        if present_linked:
            return all(
                any(_values_match(row.get(lk), cand_v) for cand_v in linked_keys[lk])
                for lk in present_linked
            )

    return True


def _try_fix_value_or_rank_drift(
    target_low: str,
    want_low: Dict[str, Any],
    actual_rows: List[Dict[str, Any]],
    proposed_rows_by_tbl: Dict[str, List[Dict[str, Any]]],
    wt_map: Dict[str, Dict[str, Any]],
    cols_by_table: Dict[str, Set[str]],
    known_query_asts: Dict[str, exp.Expression],
    non_reversible_cols: Dict[str, str],
    events_out: List[Dict[str, str]],
) -> bool:
    if not actual_rows or not want_low:
        return False

    key_cols = _extract_target_key_cols_from_ast(target_low, want_low, known_query_asts)

    matched_act_row = next(
        (
            ar for ar in actual_rows
            if all(_values_match(ar.get(kc), want_low.get(kc)) for kc in key_cols if kc in ar)
        ),
        None,
    )
    if matched_act_row is None:
        return False

    linked_keys = _collect_linked_keys_for_target_row(
        want_low, key_cols, proposed_rows_by_tbl, wt_map,
        target_low=target_low, cols_by_table=cols_by_table, known_query_asts=known_query_asts,
    )
    key_label = ", ".join(f"{kc}={want_low[kc]}" for kc in key_cols if kc in want_low)
    fixed_any = False

    already_scaled_stg_cols: Set[Tuple[str, str]] = set()
    for col_k, want_v in want_low.items():
        if col_k in key_cols or col_k in non_reversible_cols or col_k not in matched_act_row:
            continue
        act_v = matched_act_row.get(col_k)
        if _values_match(act_v, want_v):
            continue

        want_num = _to_number(want_v)
        act_num = _to_number(act_v)

        if col_k in ("rn", "rnk", "rank", "row_num", "dense_rnk") and want_num is not None and act_num is not None:
            if act_num > want_num:
                excess = int(round(act_num - want_num))
                for stg_t, stg_rows in proposed_rows_by_tbl.items():
                    if wt_map.get(stg_t, {}).get("is_computed"):
                        continue
                    rivals = [r for r in stg_rows if r.get("__is_window_rival__") and not r.get("_frozen")]
                    while rivals and excess > 0:
                        victim = rivals.pop()
                        stg_rows.remove(victim)
                        excess -= 1
                        fixed_any = True
                        events_out.append({
                            "type": "rule",
                            "text": f"📐 Коррекция ранга окна ({col_k}: было {int(act_num)} ➔ нужно {int(want_num)}): удалена лишняя строка-конкурент в «{stg_t}».",
                        })
                if fixed_any:
                    continue

        stg_targets = _trace_col_to_staging_candidates(
            target_low, col_k, cols_by_table, proposed_rows_by_tbl, wt_map, known_query_asts
        )
        if any((st, sc) in already_scaled_stg_cols for st, sc in stg_targets):
            continue

        col_k_adjusted = False
        is_avg_col = _is_avg_projection_col(col_k, known_query_asts)

        for stg_t, stg_c in stg_targets:
            if col_k_adjusted:
                break
            if (stg_t, stg_c) in already_scaled_stg_cols:
                continue
            matching_rows = [
                r for r in proposed_rows_by_tbl.get(stg_t, [])
                if not r.get("_frozen") and _row_matches_composite_keys(r, want_low, key_cols, linked_keys)
            ]
            if not matching_rows:
                continue

            if want_num is not None and act_num is not None:
                can_scale = abs(act_num) > 1e-9 and all(
                    _to_number(r.get(stg_c)) is not None and abs(_to_number(r.get(stg_c))) > 1e-9
                    for r in matching_rows
                )
                if can_scale:
                    ratio = want_num / act_num
                    for r in matching_rows:
                        cur_stg_v = r.get(stg_c)
                        cur_stg_num = _to_number(cur_stg_v)
                        new_stg_val = _fmt_num(cur_stg_num * ratio)
                        if not _values_match(cur_stg_v, new_stg_val):
                            r[stg_c] = new_stg_val
                            fixed_any = True
                            col_k_adjusted = True
                    if col_k_adjusted:
                        already_scaled_stg_cols.update(stg_targets)
                        events_out.append({
                            "type": "rule",
                            "text": f"🎯 Коррекция дрейфа значения по ключу ({key_label}) (в DuckDB было {col_k}={act_v} вместо {want_v}): поле «{stg_t}.{stg_c}» масштабировано.",
                        })
                else:
                    total_delta = want_num - act_num
                    n_rows = len(matching_rows)
                    split_across_group = n_rows > 1 and not is_avg_col
                    part_delta = round(total_delta / n_rows, 2) if split_across_group else total_delta

                    for m_idx, r in enumerate(matching_rows):
                        cur_stg_v = r.get(stg_c)
                        cur_stg_num = _to_number(cur_stg_v) or 0.0
                        row_delta = (
                            round(total_delta - part_delta * (n_rows - 1), 2)
                            if (split_across_group and m_idx == n_rows - 1)
                            else part_delta
                        )
                        new_stg_val = _fmt_num(cur_stg_num + row_delta)
                        if not _values_match(cur_stg_v, new_stg_val):
                            r[stg_c] = new_stg_val
                            fixed_any = True
                            col_k_adjusted = True
                    if col_k_adjusted:
                        already_scaled_stg_cols.update(stg_targets)
                        events_out.append({
                            "type": "rule",
                            "text": f"🎯 Аддитивная коррекция по ключу ({key_label}) (в DuckDB было {col_k}={act_v} вместо {want_v}): поле «{stg_t}.{stg_c}» скорректировано с учётом размера группы ({n_rows} стр.).",
                        })
            elif want_num is None:
                for r in matching_rows:
                    if r.get(stg_c) != want_v:
                        r[stg_c] = want_v
                        fixed_any = True
                        col_k_adjusted = True
                if col_k_adjusted:
                    already_scaled_stg_cols.update(stg_targets)
                    events_out.append({
                        "type": "rule",
                        "text": f"🎯 Коррекция значения по ключу ({key_label}): поле «{stg_t}.{stg_c}» установлено в '{want_v}'.",
                    })
    return fixed_any


__all__ = [
    "HAS_DUCKDB",
    "_get_detective_engine_cls",
    "_proposals_signature",
    "_detect_contradictory_where_predicates",
    "_open_duckdb_with_proposals",
    "_verify_proposals_in_duckdb",
    "_collect_where_constrained_cols",
    "_trace_col_to_staging_candidates",
    "_is_avg_projection_col",
    "_extract_target_key_cols_from_ast",
    "_collect_linked_keys_for_target_row",
    "_row_matches_composite_keys",
    "_try_fix_value_or_rank_drift",
]