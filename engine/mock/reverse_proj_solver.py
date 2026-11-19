# Файл: engine/mock/reverse_proj_solver.py
# -*- coding: utf-8 -*-
"""
Решатель выражений проекции SELECT для обратного синтезатора данных (Reverse Data Synthesis):
- Раскрутка выражений SELECT (колонки, унарный минус -x, COALESCE/NVL/IFNULL, CASE WHEN, +, -, *, /,
  UPPER/LOWER/TRIM, DATE_TRUNC, EXTRACT, конкатенация || / CONCAT и JSON-операторы -> / ->> со слиянием ключей).
- Базовые утилиты и решатель предикатов WHERE / JOIN ON находятся в engine/mock/reverse_expr_solver.py.
"""

import json
import re
from typing import Any, Dict, List, Optional, Set
from sqlglot import exp

from engine.mock.reverse_expr_solver import (
    _apply_predicate_truth,
    _eval_simple_expr_on_row,
    _extract_json_col_and_path,
    _fmt_num,
    _lit_to_py,
    _parse_json_dict_safe,
    _resolve_col_target,
    _to_number,
    _unwrap,
    _values_match,
)


def _merge_json_key_path(
    existing_raw: Any,
    is_already_locked: bool,
    path: List[str],
    target_val: Any,
) -> str:
    base_obj: Dict[str, Any] = {}
    if is_already_locked:
        parsed = _parse_json_dict_safe(existing_raw)
        if parsed is not None:
            base_obj = parsed

    curr = base_obj
    for k in path[:-1]:
        if not isinstance(curr.get(k), dict):
            curr[k] = {}
        curr = curr[k]

    curr[path[-1]] = target_val
    return json.dumps(base_obj, ensure_ascii=False)


def _patch_date_part(cur_val: Any, part_name: str, part_int: int) -> str:
    s = str(cur_val or "").strip()
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})(.*)$", s)
    if m:
        yr, mo, dy, tail = int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4)
    else:
        yr, mo, dy, tail = 2026, 10, 1, ""

    p_up = part_name.upper()
    if p_up in ("YEAR", "YR", "YYYY", "YY"):
        yr = part_int
    elif p_up in ("MONTH", "MON", "MM"):
        mo = max(1, min(12, part_int))
    elif p_up in ("DAY", "DD"):
        dy = max(1, min(28, part_int))

    return f"{yr:04d}-{mo:02d}-{dy:02d}{tail}"


def _flatten_concat_args(expr: exp.Expression) -> List[exp.Expression]:
    u = _unwrap(expr)
    if isinstance(u, exp.DPipe):
        return _flatten_concat_args(u.left) + _flatten_concat_args(u.right)
    if isinstance(u, exp.Concat):
        res: List[exp.Expression] = []
        for sub in u.expressions or []:
            res.extend(_flatten_concat_args(sub))
        return res
    return [u] if u is not None else []


def _solve_projection_expr(
    expr: Optional[exp.Expression],
    target_val: Any,
    row_by_table: Dict[str, Dict[str, Any]],
    locked_by_table: Dict[str, Set[str]],
    alias_map: Dict[str, Dict[str, Any]],
    cols_by_table: Dict[str, Set[str]],
    default_table: str,
) -> None:
    e = _unwrap(expr)
    if e is None:
        return

    def _lock_val(tbl: str, col: str, val: Any) -> None:
        if tbl in row_by_table and col:
            row_by_table[tbl][col] = val
            locked_by_table.setdefault(tbl, set()).add(col)

    def _get_existing_locked(col_node: exp.Column) -> Optional[Any]:
        tbl, c_n = _resolve_col_target(col_node, alias_map, cols_by_table, default_table)
        if c_n in locked_by_table.get(tbl, set()):
            return row_by_table.get(tbl, {}).get(c_n)
        return None

    # 0. Обращение JSON-путей: x->>'key' или (x->'sub'->>'key')::int = target_val
    json_info = _extract_json_col_and_path(e)
    if json_info is not None:
        j_col, j_path = json_info
        tbl, c_name = _resolve_col_target(j_col, alias_map, cols_by_table, default_table)
        is_locked = c_name in locked_by_table.get(tbl, set())
        cur_raw = row_by_table.get(tbl, {}).get(c_name)
        merged_json = _merge_json_key_path(cur_raw, is_locked, j_path, target_val)
        _lock_val(tbl, c_name, merged_json)
        return

    # 1. Прямая колонка
    if isinstance(e, exp.Column):
        tbl, c_name = _resolve_col_target(e, alias_map, cols_by_table, default_table)
        _lock_val(tbl, c_name, target_val)
        return

    # 1b. Унарный минус (-amount = target_val  ==>  amount = -target_val)
    if isinstance(e, exp.Neg):
        t_num = _to_number(target_val)
        if t_num is not None and e.this is not None:
            _solve_projection_expr(
                e.this, _fmt_num(-t_num), row_by_table, locked_by_table,
                alias_map, cols_by_table, default_table,
            )
        return

    # 2. CAST / TRY_CAST / ROUND
    if isinstance(e, (exp.Cast, exp.TryCast, exp.Round)) or (
        isinstance(e, exp.Anonymous) and (e.name or "").upper() == "ROUND"
    ):
        inner_target = e.this if not isinstance(e, exp.Anonymous) else (e.expressions[0] if e.expressions else None)
        if inner_target is not None:
            _solve_projection_expr(
                inner_target, target_val, row_by_table, locked_by_table,
                alias_map, cols_by_table, default_table,
            )
        return

    # 3. COALESCE / NVL / IFNULL
    if isinstance(e, exp.Coalesce) or (
        isinstance(e, exp.Anonymous) and (e.name or "").upper() in ("NVL", "IFNULL")
    ):
        first_arg = _unwrap(e.this if isinstance(e, exp.Coalesce) else (e.expressions[0] if e.expressions else None))
        fallback_args = list(e.expressions or []) if isinstance(e, exp.Coalesce) else list((e.expressions or [])[1:])
        matched_fallback = any(
            _lit_to_py(fb) is not None and _values_match(_lit_to_py(fb), target_val)
            for fb in fallback_args
        )
        if matched_fallback and isinstance(first_arg, exp.Column):
            tbl, c_name = _resolve_col_target(first_arg, alias_map, cols_by_table, default_table)
            _lock_val(tbl, c_name, "")
            if tbl in row_by_table:
                row_by_table[tbl]["__skip_left_join__"] = True
            return

        if first_arg is not None:
            _solve_projection_expr(
                first_arg, target_val, row_by_table, locked_by_table,
                alias_map, cols_by_table, default_table,
            )
        return

    # 4. Агрегаты SUM / AVG / MIN / MAX
    if isinstance(e, (exp.Sum, exp.Avg, exp.Min, exp.Max)):
        _solve_projection_expr(
            e.this, target_val, row_by_table, locked_by_table,
            alias_map, cols_by_table, default_table,
        )
        return

    # 5. Конкатенация строк
    if isinstance(e, (exp.DPipe, exp.Concat)):
        parts = _flatten_concat_args(e)
        s_target = str(target_val or "")
        if len(parts) == 3 and _lit_to_py(parts[1]) is not None:
            sep = str(_lit_to_py(parts[1]))
            if sep and sep in s_target:
                left_s, right_s = s_target.split(sep, 1)
                _solve_projection_expr(parts[0], left_s, row_by_table, locked_by_table, alias_map, cols_by_table, default_table)
                _solve_projection_expr(parts[2], right_s, row_by_table, locked_by_table, alias_map, cols_by_table, default_table)
                return
        if len(parts) == 2 and _lit_to_py(parts[0]) is not None:
            pref = str(_lit_to_py(parts[0]))
            rest = s_target[len(pref):] if s_target.startswith(pref) else s_target
            _solve_projection_expr(parts[1], rest, row_by_table, locked_by_table, alias_map, cols_by_table, default_table)
            return
        if len(parts) == 2 and _lit_to_py(parts[1]) is not None:
            suff = str(_lit_to_py(parts[1]))
            rest = s_target[:-len(suff)] if (suff and s_target.endswith(suff)) else s_target
            _solve_projection_expr(parts[0], rest, row_by_table, locked_by_table, alias_map, cols_by_table, default_table)
            return

    # 6. Строковые функции UPPER, LOWER, TRIM
    if isinstance(e, (exp.Upper, exp.Lower, exp.Trim, exp.Substring)) or (
        isinstance(e, exp.Anonymous) and (e.name or "").upper() in ("UPPER", "LOWER", "TRIM", "LTRIM", "RTRIM", "LEFT", "BTRIM")
    ):
        fn_name = (e.name if isinstance(e, exp.Anonymous) else e.key).upper()
        inner_col = e.this if not isinstance(e, exp.Anonymous) else (e.expressions[0] if e.expressions else None)
        s_val = str(target_val or "")
        if "UPPER" in fn_name:
            s_val = s_val.upper()
        elif "LOWER" in fn_name:
            s_val = s_val.lower()
        elif "TRIM" in fn_name:
            s_val = s_val.strip()
        if inner_col is not None:
            _solve_projection_expr(inner_col, s_val, row_by_table, locked_by_table, alias_map, cols_by_table, default_table)
        return

    # 7. Функции дат EXTRACT(YEAR/MONTH/DAY FROM col)
    if isinstance(e, exp.Extract) or (
        isinstance(e, exp.Anonymous) and (e.name or "").upper() in ("YEAR", "MONTH", "DAY", "DATE_PART")
    ) or e.__class__.__name__.upper() in ("YEAR", "MONTH", "DAY"):
        t_int = _to_number(target_val)
        col_node = e.find(exp.Column)
        if t_int is not None and col_node is not None:
            if isinstance(e, exp.Extract):
                part_n = e.this.name if isinstance(e.this, exp.Var) else str(e.this)
            elif isinstance(e, exp.Anonymous) and (e.name or "").upper() == "DATE_PART" and e.expressions:
                part_n = str(_lit_to_py(e.expressions[0]) or "YEAR")
            else:
                part_n = e.name if isinstance(e, exp.Anonymous) else e.__class__.__name__
            tbl, c_name = _resolve_col_target(col_node, alias_map, cols_by_table, default_table)
            cur_dt = row_by_table.get(tbl, {}).get(c_name)
            patched = _patch_date_part(cur_dt, part_n, int(round(t_int)))
            _lock_val(tbl, c_name, patched)
        return

    # 8. Округление дат DATE_TRUNC, TRUNC, DATE
    if isinstance(e, (exp.DateTrunc, exp.TimestampTrunc, exp.Date, exp.TsOrDsToDate, exp.StrToDate)) or (
        isinstance(e, exp.Anonymous) and (e.name or "").upper() in ("DATE_TRUNC", "TRUNC", "DATE", "TO_DATE")
    ):
        col_node = e.find(exp.Column)
        if col_node is not None and target_val not in (None, ""):
            tbl, c_name = _resolve_col_target(col_node, alias_map, cols_by_table, default_table)
            s_dt = str(target_val).strip()
            cur_v = str(row_by_table.get(tbl, {}).get(c_name) or "")
            if len(s_dt) == 10 and " " in cur_v:
                s_dt = f"{s_dt} 12:00:00"
            elif len(s_dt) > 10 and " " not in cur_v and not c_name.endswith(("_at", "_ts", "_dttm")):
                s_dt = s_dt[:10]
            _lock_val(tbl, c_name, s_dt)
        return

    # 9. CASE WHEN ... THEN ... ELSE ... END
    if isinstance(e, exp.Case):
        ifs_list = list(e.args.get("ifs") or [])
        matched_branch = False
        for idx, ifs in enumerate(ifs_list):
            cond_expr = ifs.this
            true_expr = _unwrap(ifs.args.get("true"))
            lit_true = _lit_to_py(true_expr) if true_expr is not None else None
            if lit_true is not None and _values_match(lit_true, target_val):
                for prev_ifs in ifs_list[:idx]:
                    _apply_predicate_truth(
                        prev_ifs.this, False, row_by_table, locked_by_table,
                        alias_map, cols_by_table, default_table, overwrite_locked=True,
                    )
                _apply_predicate_truth(
                    cond_expr, True, row_by_table, locked_by_table,
                    alias_map, cols_by_table, default_table, overwrite_locked=True,
                )
                matched_branch = True
                break

        if not matched_branch:
            default_expr = _unwrap(e.args.get("default"))
            lit_def = _lit_to_py(default_expr) if default_expr is not None else None
            if default_expr is not None and (lit_def is None or _values_match(lit_def, target_val)):
                for prev_ifs in ifs_list:
                    _apply_predicate_truth(
                        prev_ifs.this, False, row_by_table, locked_by_table,
                        alias_map, cols_by_table, default_table, overwrite_locked=True,
                    )
                if lit_def is None:
                    _solve_projection_expr(
                        default_expr, target_val, row_by_table, locked_by_table,
                        alias_map, cols_by_table, default_table,
                    )
            elif ifs_list:
                first_ifs = ifs_list[0]
                _apply_predicate_truth(
                    first_ifs.this, True, row_by_table, locked_by_table,
                    alias_map, cols_by_table, default_table, overwrite_locked=True,
                )
                _solve_projection_expr(
                    first_ifs.args.get("true"), target_val, row_by_table, locked_by_table,
                    alias_map, cols_by_table, default_table,
                )
        return

    # 10. Простая арифметика (+, -, *, /)
    if isinstance(e, (exp.Mul, exp.Div, exp.Add, exp.Sub)):
        t_num = _to_number(target_val)
        if t_num is None:
            return
        left, right = _unwrap(e.left), _unwrap(e.right)
        l_lit = _lit_to_py(left) if left is not None else None
        r_lit = _lit_to_py(right) if right is not None else None
        l_num = _to_number(l_lit)
        r_num = _to_number(r_lit)

        if l_num is None and left is not None:
            cols_l = list(left.find_all(exp.Column))
            if cols_l and all(_get_existing_locked(c) is not None for c in cols_l):
                l_num = _to_number(
                    _eval_simple_expr_on_row(left, row_by_table, alias_map, cols_by_table, default_table)
                )
        if r_num is None and right is not None:
            cols_r = list(right.find_all(exp.Column))
            if cols_r and all(_get_existing_locked(c) is not None for c in cols_r):
                r_num = _to_number(
                    _eval_simple_expr_on_row(right, row_by_table, alias_map, cols_by_table, default_table)
                )

        if r_num is not None and left is not None:
            if isinstance(e, exp.Mul) and abs(r_num) > 1e-9:
                _solve_projection_expr(left, _fmt_num(t_num / r_num), row_by_table, locked_by_table, alias_map, cols_by_table, default_table)
            elif isinstance(e, exp.Div):
                _solve_projection_expr(left, _fmt_num(t_num * r_num), row_by_table, locked_by_table, alias_map, cols_by_table, default_table)
            elif isinstance(e, exp.Add):
                _solve_projection_expr(left, _fmt_num(t_num - r_num), row_by_table, locked_by_table, alias_map, cols_by_table, default_table)
            elif isinstance(e, exp.Sub):
                _solve_projection_expr(left, _fmt_num(t_num + r_num), row_by_table, locked_by_table, alias_map, cols_by_table, default_table)
            return

        if l_num is not None and right is not None:
            if isinstance(e, exp.Mul) and abs(l_num) > 1e-9:
                _solve_projection_expr(right, _fmt_num(t_num / l_num), row_by_table, locked_by_table, alias_map, cols_by_table, default_table)
            elif isinstance(e, exp.Div) and abs(t_num) > 1e-9:
                _solve_projection_expr(right, _fmt_num(l_num / t_num), row_by_table, locked_by_table, alias_map, cols_by_table, default_table)
            elif isinstance(e, exp.Add):
                _solve_projection_expr(right, _fmt_num(t_num - l_num), row_by_table, locked_by_table, alias_map, cols_by_table, default_table)
            elif isinstance(e, exp.Sub):
                _solve_projection_expr(right, _fmt_num(l_num - t_num), row_by_table, locked_by_table, alias_map, cols_by_table, default_table)
            return

        neutral_right = 1 if isinstance(e, (exp.Mul, exp.Div)) else 0
        if right is not None:
            _solve_projection_expr(right, neutral_right, row_by_table, locked_by_table, alias_map, cols_by_table, default_table)
        if left is not None:
            _solve_projection_expr(left, _fmt_num(t_num), row_by_table, locked_by_table, alias_map, cols_by_table, default_table)


__all__ = [
    "_merge_json_key_path",
    "_patch_date_part",
    "_flatten_concat_args",
    "_solve_projection_expr",
]