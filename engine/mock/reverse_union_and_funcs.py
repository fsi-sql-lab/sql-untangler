# Файл: engine/mock/reverse_union_and_funcs.py
# -*- coding: utf-8 -*-
"""
Вспомогательный модуль анализа необратимых функций, маршрутизации UNION и секций окон:
- Явный реестр необратимых функций NON_REVERSIBLE_FUNC_NAMES и трассировка необратимых выходных колонок.
- Сбор и скоринг веток UNION / UNION ALL с заглядыванием в определения дочерних CTAS и CTE.
- Подсчёт уже существующих строк более высокого ранга в секции PARTITION BY оконных функций.
"""

from typing import Any, Dict, List, Optional, Set, Tuple
import sqlglot
from sqlglot import exp

from engine.core.predicate_rules import extract_alias_map, split_and
from engine.mock.reverse_expr_solver import (
    _extract_json_col_and_path,
    _lit_to_py,
    _to_number,
    _unwrap,
    _values_match,
)

NON_REVERSIBLE_FUNC_NAMES: Set[str] = {
    "UNNEST", "EXPLODE", "POSEXPLODE", "FLATTEN",
    "ARRAY_AGG", "COLLECT_LIST", "COLLECT_SET", "LIST_AGG",
    "STRING_AGG", "LISTAGG", "GROUP_CONCAT", "ARRAY_JOIN",
    "MD5", "SHA1", "SHA2", "SHA256", "SHA512",
    "HASH", "FARM_FINGERPRINT", "CITYHASH64", "SIPHASH64",
    "XXHASH64", "MURMURHASH3_32", "ORA_HASH", "STANDARD_HASH",
    "CHECKSUM", "BINARY_CHECKSUM", "HASHBYTES",
    "RANDOM", "RAND", "UUID", "GEN_RANDOM_UUID", "UUID_STRING",
    "NEWID", "GENERATE_UUID", "SYS_GUID",
    "REGEXP_REPLACE", "REGEXP_EXTRACT", "REGEXP_MATCHES", "REGEXP_SUBSTR",
}


def _is_explicit_null_input(val: Any) -> bool:
    if val is None:
        return False
    return str(val).strip().upper() in ("NULL", "[NULL]", "<NULL>", "(NULL)", "\\N")


def _find_non_reversible_in_expr(expr: Optional[exp.Expression], dialect: str = "postgres") -> List[str]:
    if expr is None:
        return []
    found: List[str] = []
    seen: Set[str] = set()

    for sub in expr.walk():
        reason: Optional[str] = None
        if isinstance(sub, (exp.JSONExtract, exp.JSONExtractScalar)):
            if _extract_json_col_and_path(sub) is None:
                reason = f"динамическое извлечение из JSON ({sub.sql(dialect)})"
        elif isinstance(sub, exp.Unnest):
            reason = f"разворот массива UNNEST ({sub.sql(dialect)})"
        elif isinstance(sub, (exp.Array, exp.ArrayAgg)):
            reason = f"конструкция массива ({sub.sql(dialect)})"
        elif isinstance(sub, exp.Anonymous) and (sub.name or "").upper() in NON_REVERSIBLE_FUNC_NAMES:
            reason = f"необратимая функция {(sub.name or '').upper()} ({sub.sql(dialect)})"
        elif isinstance(sub, exp.Func) and sub.sql_name().upper() in NON_REVERSIBLE_FUNC_NAMES:
            reason = f"необратимая функция {sub.sql_name().upper()} ({sub.sql(dialect)})"
        elif sub.__class__.__name__.upper() in NON_REVERSIBLE_FUNC_NAMES:
            reason = f"необратимая функция {sub.__class__.__name__.upper()} ({sub.sql(dialect)})"

        if reason and reason not in seen:
            seen.add(reason)
            found.append(reason)

    return found


def _collect_union_selects(node: Optional[exp.Expression]) -> List[exp.Select]:
    if node is None:
        return []
    u = _unwrap(node)
    if isinstance(u, exp.Select):
        return [u]
    if isinstance(u, (exp.Union, exp.Intersect, exp.Except)):
        return _collect_union_selects(u.left) + _collect_union_selects(u.right)
    if isinstance(u, exp.Subquery):
        return _collect_union_selects(u.this)
    found = u.find(exp.Select) if u else None
    return [found] if found else []


def find_non_reversible_output_columns(
    raw_sql: str,
    dialect: str = "postgres",
    upstream_non_rev_by_table: Optional[Dict[str, Dict[str, str]]] = None,
) -> Dict[str, str]:
    res: Dict[str, str] = {}
    if not raw_sql:
        return res
    try:
        root_ast = sqlglot.parse_one(raw_sql, read=dialect)
    except Exception:
        return res

    known_by_tbl: Dict[str, Dict[str, str]] = dict(upstream_non_rev_by_table or {})

    def _scan_select(sel: exp.Select) -> Dict[str, str]:
        sel_map: Dict[str, str] = {}
        alias_map = extract_alias_map(sel)
        for p in sel.expressions:
            out_al = (p.alias_or_name or "").lower()
            if not out_al or out_al == "*":
                continue
            direct_reasons = _find_non_reversible_in_expr(p, dialect)
            if direct_reasons:
                sel_map[out_al] = direct_reasons[0]
                continue
            for col in p.find_all(exp.Column):
                c_n = (col.name or "").lower()
                t_al = (col.table or "").lower()
                if t_al and t_al in alias_map:
                    src_t = alias_map[t_al]["table"]
                    if c_n in known_by_tbl.get(src_t, {}):
                        sel_map[out_al] = known_by_tbl[src_t][c_n]
                        break
                else:
                    for m_info in alias_map.values():
                        src_t = m_info["table"]
                        if c_n in known_by_tbl.get(src_t, {}):
                            sel_map[out_al] = known_by_tbl[src_t][c_n]
                            break
        return sel_map

    for cte in root_ast.find_all(exp.CTE):
        c_name = cte.alias_or_name.lower()
        c_sels = _collect_union_selects(cte.this)
        c_merged: Dict[str, str] = {}
        for cs in c_sels:
            c_merged.update(_scan_select(cs))
        if c_merged:
            known_by_tbl[c_name] = c_merged

    main_copy = root_ast.copy()
    main_copy.set("with_", None)
    main_copy.set("with", None)
    for ms in _collect_union_selects(main_copy):
        res.update(_scan_select(ms))

    return res


def _resolve_upstream_col_literal(
    col_expr: exp.Column,
    branch_alias_map: Dict[str, Dict[str, Any]],
    known_query_asts: Optional[Dict[str, exp.Expression]],
    depth: int = 0,
) -> Optional[Any]:
    if not known_query_asts or depth > 4:
        return None
    c_name = (col_expr.name or "").lower()
    t_al = (col_expr.table or "").lower()
    cand_tables: List[str] = []
    if t_al and t_al in branch_alias_map:
        cand_tables.append(branch_alias_map[t_al]["table"])
    else:
        cand_tables.extend(m["table"] for m in branch_alias_map.values())

    for src_t in cand_tables:
        up_ast = known_query_asts.get(src_t)
        if up_ast is None:
            continue
        up_sels = _collect_union_selects(up_ast)
        if len(up_sels) != 1:
            continue
        up_sel = up_sels[0]
        up_alias_map = extract_alias_map(up_sel)
        for p in up_sel.expressions:
            p_al = (p.alias_or_name or "").lower()
            if p_al == c_name:
                inner = _unwrap(p.this if isinstance(p, exp.Alias) else p)
                lit_v = _lit_to_py(inner)
                if lit_v is not None:
                    return lit_v
                if isinstance(inner, exp.Column):
                    deep_v = _resolve_upstream_col_literal(inner, up_alias_map, known_query_asts, depth + 1)
                    if deep_v is not None:
                        return deep_v
        where_c = up_sel.args.get("where")
        for wp in split_and(where_c.this if where_c else None):
            u_wp = _unwrap(wp)
            if isinstance(u_wp, exp.EQ) and isinstance(u_wp.left, exp.Column) and (u_wp.left.name or "").lower() == c_name:
                lit_v = _lit_to_py(u_wp.right)
                if lit_v is not None:
                    return lit_v
    return None


def _score_union_branch(
    sel: exp.Select,
    t_row_low: Dict[str, Any],
    positional_aliases: Optional[List[str]] = None,
    known_query_asts: Optional[Dict[str, exp.Expression]] = None,
) -> int:
    score = 0
    branch_alias_map = extract_alias_map(sel)

    for idx, p in enumerate(sel.expressions):
        out_al = (
            positional_aliases[idx]
            if (positional_aliases and idx < len(positional_aliases) and positional_aliases[idx])
            else (p.alias_or_name or "").lower()
        )
        if not out_al or out_al not in t_row_low:
            continue
        want_v = t_row_low[out_al]
        inner = _unwrap(p.this if isinstance(p, exp.Alias) else p)
        if want_v not in (None, "") and not _is_explicit_null_input(want_v):
            if isinstance(inner, exp.Null):
                score -= 100
            elif isinstance(inner, exp.Neg):
                want_num = _to_number(want_v)
                if want_num is not None:
                    # Ветка с унарным минусом (-amount) предпочтительна для отрицательных целевых значений,
                    # а для неотрицательных (>= 0) уступает прямой положительной ветке
                    score += 25 if want_num < 0 else -25
            else:
                lit_v = _lit_to_py(inner)
                if lit_v is None and isinstance(inner, exp.Column):
                    lit_v = _resolve_upstream_col_literal(inner, branch_alias_map, known_query_asts)
                if lit_v is not None:
                    if _values_match(lit_v, want_v):
                        score += 200
                    else:
                        score -= 1000
        elif _is_explicit_null_input(want_v):
            if isinstance(inner, exp.Null):
                score += 50

    where_c = sel.args.get("where")
    for wp in split_and(where_c.this if where_c else None):
        u_wp = _unwrap(wp)
        if isinstance(u_wp, exp.EQ) and isinstance(u_wp.left, exp.Column):
            c_n = (u_wp.left.name or "").lower()
            lit_v = _lit_to_py(u_wp.right)
            if lit_v is not None and c_n in t_row_low and t_row_low[c_n] not in (None, ""):
                if _values_match(lit_v, t_row_low[c_n]):
                    score += 50
                else:
                    score -= 500
    return score


def _count_existing_better_rows_in_partition(
    win_node: exp.Window,
    win_alias: str,
    curr_row_low: Dict[str, Any],
    curr_target_rank: int,
    all_desired_rows: List[Dict[str, Any]],
) -> Tuple[str, int]:
    part_col_names: List[str] = []
    for p_e in win_node.args.get("partition_by") or []:
        for c in p_e.find_all(exp.Column):
            if c.name and c.name.lower() not in part_col_names:
                part_col_names.append(c.name.lower())

    part_key_vals = tuple(str(curr_row_low.get(pc, "")).strip().lower() for pc in part_col_names)
    part_key_str = "|".join(f"{pc}={v}" for pc, v in zip(part_col_names, part_key_vals))

    order_col_specs: List[Tuple[str, bool]] = []
    order_c = win_node.args.get("order")
    if order_c:
        for o_e in order_c.expressions or []:
            is_desc = bool(isinstance(o_e, exp.Ordered) and o_e.args.get("desc"))
            c = o_e.find(exp.Column)
            if c and c.name:
                order_col_specs.append((c.name.lower(), is_desc))

    better_cnt = 0
    for other_r in all_desired_rows:
        other_low = {str(k).lower(): v for k, v in other_r.items() if not str(k).startswith("_") or k == "__qualify_rn__"}
        other_part_vals = tuple(str(other_low.get(pc, "")).strip().lower() for pc in part_col_names)
        if other_part_vals != part_key_vals:
            continue

        other_rnk = _to_number(other_low.get(win_alias))
        if other_rnk is not None and int(other_rnk) < curr_target_rank:
            better_cnt += 1
            continue

        if order_col_specs and other_rnk is None:
            o_col, is_desc = order_col_specs[0]
            curr_ov = _to_number(curr_row_low.get(o_col))
            other_ov = _to_number(other_low.get(o_col))
            if curr_ov is not None and other_ov is not None:
                if (is_desc and other_ov > curr_ov) or (not is_desc and other_ov < curr_ov):
                    better_cnt += 1

    return part_key_str, better_cnt