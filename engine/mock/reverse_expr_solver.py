# Файл: engine/mock/reverse_expr_solver.py
# -*- coding: utf-8 -*-
"""
Базовые утилиты выражений и решатель предикатов WHERE / JOIN ON для обратного синтезатора данных:
- Нормализация чисел, литералов, JSON-путей и вычисление простых выражений на строке (_eval_simple_expr_on_row).
- Подбор значений для WHERE / JOIN ON (_apply_predicate_truth, включая SCD2 BETWEEN с учётом __min__ / __max__).
- Инвертор выражений проекции SELECT (_solve_projection_expr) выделен в engine/mock/reverse_proj_solver.py.
"""

from datetime import date, timedelta
from decimal import Decimal
import json
import re
from typing import Any, Dict, List, Optional, Set, Tuple
from sqlglot import exp

from engine.core.predicate_rules import split_and


def _unwrap(expr: Optional[exp.Expression]) -> Optional[exp.Expression]:
    curr = expr
    while isinstance(curr, exp.Paren) and curr.this is not None:
        curr = curr.this
    return curr


def _to_number(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float, Decimal)):
        return float(val)
    s = str(val).strip().replace(",", ".")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _fmt_num(num: float, prefer_int: bool = False) -> Any:
    if prefer_int or abs(num - round(num)) < 1e-9:
        return int(round(num))
    return round(num, 2)


def _lit_to_py(lit: Optional[exp.Expression]) -> Any:
    lit_u = _unwrap(lit)
    if lit_u is None:
        return None
    if isinstance(lit_u, exp.Literal):
        if lit_u.is_number:
            n = _to_number(lit_u.this)
            return _fmt_num(n) if n is not None else lit_u.this
        return str(lit_u.this)
    if isinstance(lit_u, exp.Boolean):
        return "true" if lit_u.this else "false"
    if isinstance(lit_u, exp.Null):
        return ""
    if isinstance(lit_u, (exp.Date, exp.Timestamp)) and isinstance(lit_u.this, exp.Literal):
        return str(lit_u.this.this)
    if isinstance(lit_u, exp.Cast) and isinstance(lit_u.this, exp.Literal):
        return _lit_to_py(lit_u.this)
    if isinstance(lit_u, exp.Neg) and isinstance(lit_u.this, exp.Literal) and lit_u.this.is_number:
        n = _to_number(lit_u.this.this)
        return _fmt_num(-n) if n is not None else f"-{lit_u.this.this}"
    return None


def _values_match(v1: Any, v2: Any) -> bool:
    if v1 is None or v1 == "":
        return v2 is None or v2 == ""
    if v2 is None or v2 == "":
        return False
    n1, n2 = _to_number(v1), _to_number(v2)
    if n1 is not None and n2 is not None:
        return abs(n1 - n2) < 1e-2
    s1 = str(v1).strip().lower()
    s2 = str(v2).strip().lower()
    if s1 == s2:
        return True
    if re.match(r"^\d{4}-\d{2}-\d{2}", s1) and re.match(r"^\d{4}-\d{2}-\d{2}", s2):
        return s1[:10] == s2[:10]
    return False


def _neutral_distinct_str(col_name: str, forbidden_values: Set[str]) -> str:
    forb_low = {str(x).strip().lower() for x in forbidden_values if x is not None}
    for idx in range(1, 100):
        cand = f"{col_name}_{idx}"
        if cand.lower() not in forb_low:
            return cand
    return f"{col_name}_alt"


def _resolve_col_target(
    col_expr: exp.Column,
    alias_map: Dict[str, Dict[str, Any]],
    cols_by_table: Dict[str, Set[str]],
    default_table: str,
) -> Tuple[str, str]:
    c_name = (col_expr.name or "").lower()
    t_al = (col_expr.table or "").lower()
    if t_al and t_al in alias_map:
        return alias_map[t_al]["table"], c_name

    scoped_tables = list(dict.fromkeys(m["table"] for m in alias_map.values()))
    if t_al and t_al in scoped_tables:
        return t_al, c_name

    for tbl_name in scoped_tables:
        if c_name in cols_by_table.get(tbl_name, set()):
            return tbl_name, c_name

    return default_table, c_name


def _extract_json_col_and_path(expr: Optional[exp.Expression]) -> Optional[Tuple[exp.Column, List[str]]]:
    curr = _unwrap(expr)
    while isinstance(curr, (exp.Cast, exp.TryCast)):
        curr = _unwrap(curr.this)

    path: List[str] = []
    while isinstance(curr, (exp.JSONExtract, exp.JSONExtractScalar)):
        key_expr = _unwrap(curr.expression)
        extracted_keys: List[str] = []

        if isinstance(key_expr, exp.Literal):
            k_str = str(key_expr.this).strip()
            if k_str.startswith("$."):
                k_str = k_str[2:]
            elif k_str.startswith("$"):
                k_str = k_str[1:]
            if k_str:
                extracted_keys.append(k_str)
        elif isinstance(key_expr, exp.JSONPath):
            for part in key_expr.expressions or []:
                if isinstance(part, exp.JSONPathRoot):
                    continue
                if isinstance(part, exp.JSONPathKey) and part.this is not None:
                    extracted_keys.append(str(part.this))
                else:
                    p_s = part.sql().strip().lstrip(".")
                    if p_s and p_s != "$":
                        extracted_keys.append(p_s.strip("'\""))
        elif key_expr is not None and not list(key_expr.find_all(exp.Column)):
            raw_k = key_expr.sql().strip().strip("'\"")
            if raw_k.startswith("$."):
                raw_k = raw_k[2:]
            elif raw_k.startswith("$"):
                raw_k = raw_k[1:]
            if raw_k:
                extracted_keys.append(raw_k)

        if not extracted_keys:
            return None

        path = extracted_keys + path
        curr = _unwrap(curr.this)
        while isinstance(curr, (exp.Cast, exp.TryCast)):
            curr = _unwrap(curr.this)

    if isinstance(curr, exp.Column) and path:
        return curr, path
    return None


def _parse_json_dict_safe(raw_val: Any) -> Optional[Dict[str, Any]]:
    if raw_val in (None, ""):
        return None
    s = str(raw_val).strip()
    s = re.sub(r"::[a-zA-Z0-9_]+$", "", s).strip()
    if s.startswith("'") and s.endswith("'"):
        s = s[1:-1].replace("''", "'")
    if s.startswith("{") and s.endswith("}"):
        try:
            obj = json.loads(s)
            if isinstance(obj, dict):
                return obj
        except Exception:
            return None
    return None


def _shift_bound_value(ref_val: Any, delta: int) -> Any:
    n_val = _to_number(ref_val)
    if n_val is not None:
        return _fmt_num(n_val + delta)
    s_val = str(ref_val or "").strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}", s_val):
        try:
            d_obj = date.fromisoformat(s_val[:10]) + timedelta(days=delta)
            return d_obj.isoformat() + s_val[10:]
        except Exception:
            return s_val
    return ref_val


def _eval_simple_expr_on_row(
    expr: Optional[exp.Expression],
    row_by_table: Dict[str, Dict[str, Any]],
    alias_map: Dict[str, Dict[str, Any]],
    cols_by_table: Dict[str, Set[str]],
    default_table: str,
) -> Any:
    e = _unwrap(expr)
    if e is None:
        return None

    lit = _lit_to_py(e)
    if lit is not None:
        return lit

    if isinstance(e, (exp.Cast, exp.TryCast)):
        return _eval_simple_expr_on_row(e.this, row_by_table, alias_map, cols_by_table, default_table)

    if isinstance(e, exp.Neg):
        inner_n = _to_number(_eval_simple_expr_on_row(e.this, row_by_table, alias_map, cols_by_table, default_table))
        return _fmt_num(-inner_n) if inner_n is not None else None

    json_info = _extract_json_col_and_path(e)
    if json_info is not None:
        j_col, j_path = json_info
        tbl, c_name = _resolve_col_target(j_col, alias_map, cols_by_table, default_table)
        obj = _parse_json_dict_safe(row_by_table.get(tbl, {}).get(c_name))
        if isinstance(obj, dict):
            curr: Any = obj
            for k in j_path:
                curr = curr.get(k) if isinstance(curr, dict) else None
            return curr
        return None

    if isinstance(e, exp.Column):
        tbl, c_name = _resolve_col_target(e, alias_map, cols_by_table, default_table)
        return row_by_table.get(tbl, {}).get(c_name)

    if isinstance(e, exp.Case):
        for ifs in e.args.get("ifs") or []:
            cond_v = _eval_simple_expr_on_row(ifs.this, row_by_table, alias_map, cols_by_table, default_table)
            if cond_v is True:
                return _eval_simple_expr_on_row(ifs.args.get("true"), row_by_table, alias_map, cols_by_table, default_table)
        if e.args.get("default") is not None:
            return _eval_simple_expr_on_row(e.args.get("default"), row_by_table, alias_map, cols_by_table, default_table)
        return None

    if isinstance(e, exp.Coalesce):
        for arg in [e.this] + list(e.expressions or []):
            val = _eval_simple_expr_on_row(arg, row_by_table, alias_map, cols_by_table, default_table)
            if val not in (None, ""):
                return val
        return None

    if isinstance(e, (exp.Add, exp.Sub, exp.Mul, exp.Div)):
        ln = _to_number(_eval_simple_expr_on_row(e.left, row_by_table, alias_map, cols_by_table, default_table))
        rn = _to_number(_eval_simple_expr_on_row(e.right, row_by_table, alias_map, cols_by_table, default_table))
        if ln is not None and rn is not None:
            if isinstance(e, exp.Add):
                return _fmt_num(ln + rn)
            if isinstance(e, exp.Sub):
                return _fmt_num(ln - rn)
            if isinstance(e, exp.Mul):
                return _fmt_num(ln * rn)
            if isinstance(e, exp.Div) and abs(rn) > 1e-9:
                return _fmt_num(ln / rn)

    return None


def _apply_predicate_truth(
    pred: exp.Expression,
    make_true: bool,
    row_by_table: Dict[str, Dict[str, Any]],
    locked_by_table: Dict[str, Set[str]],
    alias_map: Dict[str, Dict[str, Any]],
    cols_by_table: Dict[str, Set[str]],
    default_table: str,
    overwrite_locked: bool = False,
) -> None:
    p = _unwrap(pred)
    if p is None:
        return

    if isinstance(p, exp.Not):
        _apply_predicate_truth(
            p.this, not make_true, row_by_table, locked_by_table,
            alias_map, cols_by_table, default_table, overwrite_locked,
        )
        return

    if isinstance(p, exp.And):
        if make_true:
            for sub in split_and(p):
                _apply_predicate_truth(
                    sub, True, row_by_table, locked_by_table,
                    alias_map, cols_by_table, default_table, overwrite_locked,
                )
        else:
            _apply_predicate_truth(
                p.left, False, row_by_table, locked_by_table,
                alias_map, cols_by_table, default_table, overwrite_locked,
            )
        return

    if isinstance(p, exp.Or):
        if make_true:
            _apply_predicate_truth(
                p.left, True, row_by_table, locked_by_table,
                alias_map, cols_by_table, default_table, overwrite_locked,
            )
        else:
            _apply_predicate_truth(
                p.left, False, row_by_table, locked_by_table,
                alias_map, cols_by_table, default_table, overwrite_locked,
            )
            _apply_predicate_truth(
                p.right, False, row_by_table, locked_by_table,
                alias_map, cols_by_table, default_table, overwrite_locked,
            )
        return

    def _lock_col(tbl: str, col: str) -> None:
        if tbl in row_by_table and col:
            locked_by_table.setdefault(tbl, set()).add(col)

    def _set_val(tbl: str, col: str, val: Any) -> None:
        if tbl not in row_by_table or not col:
            return
        if not overwrite_locked and col in locked_by_table.get(tbl, set()):
            return
        row_by_table[tbl][col] = val
        locked_by_table.setdefault(tbl, set()).add(col)

    if isinstance(p, exp.Is) and isinstance(p.expression, exp.Null):
        col_node = p.this if isinstance(p.this, exp.Column) else p.this.find(exp.Column)
        if col_node:
            tbl, c_name = _resolve_col_target(col_node, alias_map, cols_by_table, default_table)
            is_neg = bool(p.args.get("negated") or "NOT" in p.sql().upper())
            want_null = (not make_true) if is_neg else make_true
            if want_null:
                _set_val(tbl, c_name, "")
            else:
                cur_v = row_by_table.get(tbl, {}).get(c_name)
                if cur_v in (None, ""):
                    _set_val(tbl, c_name, 1 if c_name.endswith("_id") else f"{c_name}_1")
                else:
                    _lock_col(tbl, c_name)
        return

    if isinstance(p, exp.In) and isinstance(p.this, exp.Column):
        tbl, c_name = _resolve_col_target(p.this, alias_map, cols_by_table, default_table)
        lits = [_lit_to_py(e) for e in (p.expressions or [])]
        lits = [x for x in lits if x is not None]
        if lits:
            cur_v = row_by_table.get(tbl, {}).get(c_name)
            already_in = any(_values_match(cur_v, x) for x in lits)
            if make_true:
                if not already_in:
                    _set_val(tbl, c_name, lits[0])
                else:
                    _lock_col(tbl, c_name)
            else:
                if already_in or cur_v in (None, ""):
                    first_n = _to_number(lits[0])
                    alt = (
                        _fmt_num(max(n for n in (_to_number(x) for x in lits) if n is not None) + 10)
                        if first_n is not None
                        else _neutral_distinct_str(c_name, {str(x) for x in lits})
                    )
                    _set_val(tbl, c_name, alt)
                else:
                    _lock_col(tbl, c_name)
        return

    if isinstance(p, exp.Between) and isinstance(p.this, exp.Column):
        tbl, c_name = _resolve_col_target(p.this, alias_map, cols_by_table, default_table)
        low_e = _unwrap(p.args.get("low"))
        high_e = _unwrap(p.args.get("high"))
        cur_v = row_by_table.get(tbl, {}).get(c_name)
        min_ref = row_by_table.get(tbl, {}).get(f"__min__{c_name}", cur_v)
        max_ref = row_by_table.get(tbl, {}).get(f"__max__{c_name}", cur_v)

        if isinstance(low_e, exp.Column) or isinstance(high_e, exp.Column):
            if make_true and cur_v not in (None, ""):
                _lock_col(tbl, c_name)
                if isinstance(low_e, exp.Column):
                    lt, lc = _resolve_col_target(low_e, alias_map, cols_by_table, default_table)
                    _set_val(lt, lc, _shift_bound_value(min_ref, -5))
                if isinstance(high_e, exp.Column):
                    ht, hc = _resolve_col_target(high_e, alias_map, cols_by_table, default_table)
                    _set_val(ht, hc, _shift_bound_value(max_ref, 5))
            return

        low_v = _lit_to_py(low_e) or _eval_simple_expr_on_row(low_e, row_by_table, alias_map, cols_by_table, default_table)
        high_v = _lit_to_py(high_e) or _eval_simple_expr_on_row(high_e, row_by_table, alias_map, cols_by_table, default_table)
        if low_v is not None:
            cur_n = _to_number(cur_v)
            n_low, n_high = _to_number(low_v), _to_number(high_v)
            if make_true:
                if cur_n is None or (n_low is not None and cur_n < n_low) or (n_high is not None and cur_n > n_high):
                    _set_val(tbl, c_name, low_v)
                else:
                    _lock_col(tbl, c_name)
            else:
                _set_val(tbl, c_name, _shift_bound_value(low_v, -10))
        return

    if isinstance(p, (exp.Like, exp.ILike)) and isinstance(p.this, exp.Column):
        tbl, c_name = _resolve_col_target(p.this, alias_map, cols_by_table, default_table)
        pat = _lit_to_py(p.expression)
        if pat is not None:
            sample = str(pat).replace("%", "1").replace("_", "a")
            _set_val(tbl, c_name, sample if make_true else _neutral_distinct_str(c_name, {sample}))
        return

    if isinstance(p, (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)):
        left, right = _unwrap(p.left), _unwrap(p.right)
        col_node: Optional[exp.Column] = None
        func_lhs: Optional[exp.Expression] = None
        other_expr: Optional[exp.Expression] = None
        flipped = False

        if isinstance(left, exp.Column) and not isinstance(right, exp.Column) and not (right is not None and right.find(exp.Column)):
            col_node, other_expr = left, right
        elif isinstance(right, exp.Column) and not isinstance(left, exp.Column) and not (left is not None and left.find(exp.Column)):
            col_node, other_expr, flipped = right, left, True
        elif isinstance(left, exp.Column) and isinstance(right, exp.Column):
            lt, lc = _resolve_col_target(left, alias_map, cols_by_table, default_table)
            rt, rc = _resolve_col_target(right, alias_map, cols_by_table, default_table)
            if lc in locked_by_table.get(lt, set()) and rc not in locked_by_table.get(rt, set()):
                col_node, other_expr, flipped = right, left, True
            else:
                col_node, other_expr, flipped = left, right, False
        elif left is not None and left.find(exp.Column) and not (right is not None and right.find(exp.Column)):
            func_lhs, col_node, other_expr = left, left.find(exp.Column), right
        elif right is not None and right.find(exp.Column) and not (left is not None and left.find(exp.Column)):
            func_lhs, col_node, other_expr, flipped = right, right.find(exp.Column), left, True

        if col_node is None or other_expr is None:
            return

        lit_val = _lit_to_py(other_expr)
        if lit_val is None:
            lit_val = _eval_simple_expr_on_row(other_expr, row_by_table, alias_map, cols_by_table, default_table)
        if lit_val is None:
            return

        if isinstance(other_expr, exp.Column):
            ot, oc = _resolve_col_target(other_expr, alias_map, cols_by_table, default_table)
            _lock_col(ot, oc)

        op_type = type(p)
        if flipped:
            flip_map = {exp.GT: exp.LT, exp.GTE: exp.LTE, exp.LT: exp.GT, exp.LTE: exp.GTE}
            op_type = flip_map.get(op_type, op_type)

        if not make_true:
            neg_map = {
                exp.EQ: exp.NEQ,
                exp.NEQ: exp.EQ,
                exp.GT: exp.LTE,
                exp.GTE: exp.LT,
                exp.LT: exp.GTE,
                exp.LTE: exp.GT,
            }
            op_type = neg_map.get(op_type, op_type)

        if func_lhs is not None:
            adj_val: Any = lit_val
            num_l = _to_number(lit_val)
            if op_type is exp.GT and num_l is not None:
                adj_val = _fmt_num(num_l + 10)
            elif op_type is exp.GTE and num_l is not None:
                adj_val = _fmt_num(num_l)
            elif op_type is exp.LT and num_l is not None:
                adj_val = _fmt_num(num_l - 10)
            elif op_type is exp.LTE and num_l is not None:
                adj_val = _fmt_num(num_l)
            elif op_type is exp.NEQ:
                adj_val = _fmt_num(num_l + 1, prefer_int=True) if num_l is not None else _neutral_distinct_str(col_node.name or "val", {str(lit_val)})
            from engine.mock.reverse_proj_solver import _solve_projection_expr as _solve_proj
            _solve_proj(
                func_lhs, adj_val, row_by_table, locked_by_table,
                alias_map, cols_by_table, default_table,
            )
            return

        tbl, c_name = _resolve_col_target(col_node, alias_map, cols_by_table, default_table)
        cur_v = row_by_table.get(tbl, {}).get(c_name)
        cur_num = _to_number(cur_v)
        num_lit = _to_number(lit_val)
        is_int_col = c_name == "id" or c_name.endswith(("_id", "_cnt", "_num", "_qty", "_flg"))

        if op_type is exp.EQ:
            if not _values_match(cur_v, lit_val):
                _set_val(tbl, c_name, lit_val)
            else:
                _lock_col(tbl, c_name)
        elif op_type is exp.NEQ:
            if cur_v in (None, "") or _values_match(cur_v, lit_val):
                if num_lit is not None:
                    _set_val(tbl, c_name, _fmt_num(num_lit + 1, prefer_int=is_int_col))
                else:
                    _set_val(tbl, c_name, _neutral_distinct_str(c_name, {str(lit_val)}))
            else:
                _lock_col(tbl, c_name)
        elif op_type is exp.GT:
            if num_lit is not None:
                if cur_num is not None and cur_num > num_lit:
                    _lock_col(tbl, c_name)
                    return
                step = 1 if is_int_col else (10 if abs(num_lit) >= 10 else 1)
                _set_val(tbl, c_name, _fmt_num(num_lit + step, prefer_int=is_int_col))
            elif re.match(r"^\d{4}-\d{2}-\d{2}", str(lit_val)):
                if cur_v and str(cur_v) > str(lit_val):
                    _lock_col(tbl, c_name)
                    return
                _set_val(tbl, c_name, _shift_bound_value(lit_val, 5))
        elif op_type is exp.GTE:
            if num_lit is not None and cur_num is not None and cur_num >= num_lit:
                _lock_col(tbl, c_name)
                return
            if cur_v and num_lit is None and str(cur_v) >= str(lit_val):
                _lock_col(tbl, c_name)
                return
            _set_val(tbl, c_name, lit_val)
        elif op_type is exp.LT:
            if num_lit is not None:
                if cur_num is not None and cur_num < num_lit:
                    _lock_col(tbl, c_name)
                    return
                candidate = num_lit - 1 if is_int_col else (num_lit * 0.5 if num_lit > 2 else num_lit - 1)
                _set_val(tbl, c_name, _fmt_num(candidate, prefer_int=is_int_col))
            elif re.match(r"^\d{4}-\d{2}-\d{2}", str(lit_val)):
                if cur_v and str(cur_v) < str(lit_val):
                    _lock_col(tbl, c_name)
                    return
                _set_val(tbl, c_name, _shift_bound_value(lit_val, -5))
        elif op_type is exp.LTE:
            if num_lit is not None and cur_num is not None and cur_num <= num_lit:
                _lock_col(tbl, c_name)
                return
            if cur_v and num_lit is None and str(cur_v) <= str(lit_val):
                _lock_col(tbl, c_name)
                return
            _set_val(tbl, c_name, lit_val)


from engine.mock.reverse_proj_solver import (  # noqa: E402
    _flatten_concat_args,
    _merge_json_key_path,
    _patch_date_part,
    _solve_projection_expr,
)

__all__ = [
    "_unwrap",
    "_to_number",
    "_fmt_num",
    "_lit_to_py",
    "_values_match",
    "_neutral_distinct_str",
    "_resolve_col_target",
    "_extract_json_col_and_path",
    "_parse_json_dict_safe",
    "_merge_json_key_path",
    "_patch_date_part",
    "_shift_bound_value",
    "_flatten_concat_args",
    "_eval_simple_expr_on_row",
    "_apply_predicate_truth",
    "_solve_projection_expr",
]