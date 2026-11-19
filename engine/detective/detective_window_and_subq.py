# Файл: engine/detective_window_and_subq.py
# -*- coding: utf-8 -*-
"""
Специализированный инспектор Сыщика для сложных причин потери строк:
1) Оконные функции (ROW_NUMBER / RANK / DENSE_RANK ... WHERE rn = 1):
   находит в исходном узле отсечённую запись, вычисляет её фактический ранг (например rn = 2)
   и показывает строку-победителя (rn = 1) в том же окне PARTITION BY, которая вытеснила нашу запись!
2) Подзапросы в WHERE (EXISTS / NOT EXISTS / IN / NOT IN):
   заглядывает внутрь таблицы подзапроса с подстановкой коррелированных ключей внешней строки
   и показывает блокирующую запись (для NOT EXISTS / NOT IN) или отсутствие ключа (для EXISTS / IN).
"""

from typing import Any, Dict, List, Optional, Tuple
import sqlglot
from sqlglot import exp

from engine.core.predicate_rules import build_projection_maps, extract_alias_map, find_cols_in_current_scope
from engine.core.script_parser import get_full_table_name


def explain_window_filter_loss(
    det_engine: Any,
    con: Any,
    state: Dict[str, Any],
    node: Dict[str, Any],
    raw_sel: exp.Select,
    where_pred: exp.Expression,
    inner_cond: exp.Expression,
) -> Optional[str]:
    """
    Если условие where_pred фильтрует по результату оконной функции (например WHERE rn = 1),
    находит фактический ранг отсечённой строки и строку-победителя (rn = 1) в той же партиции!
    """
    pred_cols = [c.name.lower() for c in find_cols_in_current_scope(where_pred) if c.name]
    if not pred_cols:
        return None

    nodes = state.get("nodes") or {}
    alias_map = extract_alias_map(raw_sel)
    owner = node["owner_table"]

    # Ищем определение оконной функции либо в самом raw_sel, либо во входном CTE/таблице
    win_col_name: Optional[str] = None
    win_expr_node: Optional[exp.Window] = None
    src_tbl_ref: Optional[str] = None
    src_sel: Optional[exp.Select] = None

    for p_col in pred_cols:
        for al, meta in alias_map.items():
            t_short = meta["table"]
            cand_nid = f"{owner}::cte::{t_short}" if f"{owner}::cte::{t_short}" in nodes else t_short
            if cand_nid in nodes and nodes[cand_nid].get("node_type") != "staging":
                c_owner, c_sub = det_engine.eng.parse_node_id(cand_nid)
                _, cand_sel = det_engine.eng.get_select_node(c_owner, c_sub)
                out_map, _ = build_projection_maps(cand_sel)
                if p_col in out_map:
                    expr_in = out_map[p_col]
                    w_found = expr_in if isinstance(expr_in, exp.Window) else expr_in.find(exp.Window)
                    if w_found:
                        win_col_name = p_col
                        win_expr_node = w_found
                        src_tbl_ref = t_short
                        src_sel = cand_sel
                        break
        if win_expr_node:
            break

    if not win_expr_node or not src_tbl_ref or not win_col_name:
        return None

    # Вытаскиваем поля PARTITION BY и ORDER BY из оконной функции
    part_cols: List[str] = []
    for p_e in win_expr_node.args.get("partition_by") or []:
        for c in p_e.find_all(exp.Column):
            if c.name and c.name.lower() not in part_cols:
                part_cols.append(c.name.lower())

    order_cols: List[str] = []
    order_arg = win_expr_node.args.get("order")
    if order_arg:
        for o_e in order_arg.expressions or []:
            for c in o_e.find_all(exp.Column):
                if c.name and c.name.lower() not in order_cols:
                    order_cols.append(c.name.lower())

    src_cols_in_duck = det_engine._get_table_cols_in_duck(con, src_tbl_ref)
    clean_cond = inner_cond.copy()
    for c in clean_cond.find_all(exp.Column):
        c.set("table", None)

    try:
        rel = con.execute(f"SELECT * FROM {src_tbl_ref} WHERE {clean_cond.sql('duckdb')} LIMIT 1")
        lost_row_tuple = rel.fetchone()
        if not lost_row_tuple:
            return None
        col_names = [d[0].lower() for d in rel.description]
        lost_row = dict(zip(col_names, lost_row_tuple))
    except Exception:
        return None

    lost_rn_val = lost_row.get(win_col_name)
    win_sql_str = win_expr_node.sql(det_engine.dialect)

    # Строим условие для поиска строки-победителя в той же партиции PARTITION BY
    part_conds: List[str] = []
    part_kv_str_list: List[str] = []
    for pc in part_cols:
        if pc in lost_row and pc in src_cols_in_duck:
            v = lost_row[pc]
            if v is None:
                part_conds.append(f"{pc} IS NULL")
                part_kv_list_item = f"{pc}=NULL"
            elif isinstance(v, (int, float)):
                part_conds.append(f"{pc} = {v}")
                part_kv_list_item = f"{pc}={v}"
            else:
                esc_v = str(v).replace("'", "''")
                part_conds.append(f"{pc} = '{esc_v}'")
                part_kv_list_item = f"{pc}='{esc_v}'"
            part_kv_str_list.append(part_kv_list_item)

    lost_order_kv = [
        f"{oc}={lost_row[oc]}" for oc in order_cols if oc in lost_row
    ]
    lost_summary = ", ".join(part_kv_str_list + lost_order_kv) or ", ".join(
        f"{k}={v}" for k, v in list(lost_row.items())[:3]
    )

    winner_where = where_pred.copy()
    for c in winner_where.find_all(exp.Column):
        c.set("table", None)

    full_winner_cond = winner_where.sql("duckdb")
    if part_conds:
        full_winner_cond = f"({full_winner_cond}) AND (" + " AND ".join(part_conds) + ")"

    try:
        w_rel = con.execute(f"SELECT * FROM {src_tbl_ref} WHERE {full_winner_cond} LIMIT 1")
        win_tuple = w_rel.fetchone()
        if win_tuple:
            w_cols = [d[0].lower() for d in w_rel.description]
            win_row = dict(zip(w_cols, win_tuple))
            win_kv = ", ".join(
                f"{k}={win_row[k]}"
                for k in w_cols
                if k != win_col_name and (k in order_cols or k in part_cols or k.endswith("_id") or k == "id")
            )
            if not win_kv:
                win_kv = ", ".join(f"{k}={v}" for k, v in list(win_row.items())[:3])
            return (
                f" ➔ 📐 Конкуренция в окне [{win_sql_str}]: у искомой строки {win_col_name} = {lost_rn_val} "
                f"({lost_summary}), её вытеснила строка-победитель с {win_col_name} = {win_row.get(win_col_name)} "
                f"({win_kv})"
            )
    except Exception:
        pass

    return (
        f" ➔ 📐 В окне [{win_sql_str}] искомая строка получила {win_col_name} = {lost_rn_val} ({lost_summary}) "
        f"и не прошла фильтр [{where_pred.sql(det_engine.dialect)}]"
    )


def explain_subquery_filter_loss(
    det_engine: Any,
    con: Any,
    raw_sel: exp.Select,
    where_pred: exp.Expression,
    inner_cond: exp.Expression,
) -> Optional[str]:
    """
    Заглядывает внутрь подзапросов EXISTS / NOT EXISTS / IN (SELECT ...) / NOT IN (SELECT ...),
    когда они отсекли искомую строку во внешнем запросе raw_sel.
    """
    has_subq = bool(list(where_pred.find_all((exp.Exists, exp.In))))
    if not has_subq:
        return None

    alias_map = extract_alias_map(raw_sel)
    outer_row_vals = _fetch_outer_row_before_where(det_engine, con, raw_sel, inner_cond, alias_map)

    # 1. Проверка NOT EXISTS (SELECT ... FROM sub_tbl WHERE ...) и EXISTS (...)
    for ex_node in where_pred.find_all(exp.Exists):
        is_not_exists = isinstance(ex_node.parent, exp.Not)
        sub_q = ex_node.this
        if isinstance(sub_q, exp.Subquery):
            sub_q = sub_q.this
        if not isinstance(sub_q, exp.Select):
            continue

        from_c = sub_q.args.get("from_") or sub_q.args.get("from")
        if not from_c or not isinstance(from_c.this, exp.Table):
            continue
        sub_tbl = get_full_table_name(from_c.this)

        bound_sub_q = _bind_outer_refs_in_subquery(sub_q, outer_row_vals, set(alias_map.keys()))
        bound_sub_q.set("expressions", [exp.Star()])
        bound_sub_q.set("limit", exp.Limit(expression=exp.Literal.number(1)))

        try:
            rel = con.execute(bound_sub_q.sql("duckdb"))
            hit = rel.fetchone()
            if is_not_exists and hit:
                cols = [d[0].lower() for d in rel.description]
                kv = ", ".join(f"{k}={v}" for k, v in list(zip(cols, hit))[:4])
                return f" ➔ 🔎 Сработал NOT EXISTS: в таблице «{sub_tbl}» найдена блокирующая запись ({kv})"
            if not is_not_exists and not hit:
                return f" ➔ 🔎 Не выполнился EXISTS: в таблице «{sub_tbl}» нет ни одной связанной строки (0 стр.)"
        except Exception:
            pass

    # 2. Проверка col IN (SELECT ...) и col NOT IN (SELECT ...)
    for in_node in where_pred.find_all(exp.In):
        sq = in_node.args.get("query")
        inner_q = sq.this if isinstance(sq, exp.Subquery) else sq
        if not isinstance(inner_q, exp.Select) or not inner_q.expressions:
            continue

        is_not_in = isinstance(in_node.parent, exp.Not)
        from_c = inner_q.args.get("from_") or inner_q.args.get("from")
        sub_tbl = get_full_table_name(from_c.this) if (from_c and isinstance(from_c.this, exp.Table)) else "подзапросе"

        lhs_expr = in_node.this
        lhs_val = _lookup_col_val(lhs_expr, outer_row_vals)
        first_proj = inner_q.expressions[0]
        sub_col_expr = first_proj.this if isinstance(first_proj, exp.Alias) else first_proj

        if is_not_in:
            # Проверяем: а) есть ли NULL в подзапросе; б) есть ли само значение lhs_val в подзапросе
            null_q = inner_q.copy()
            null_q.set("expressions", [exp.Star()])
            wc = null_q.args.get("where")
            null_cond = exp.Is(this=sub_col_expr.copy(), expression=exp.Null())
            null_q.set("where", exp.Where(this=exp.and_(wc.this.copy(), null_cond) if (wc and wc.this) else null_cond))
            null_q.set("limit", exp.Limit(expression=exp.Literal.number(1)))
            try:
                rel_n = con.execute(null_q.sql("duckdb"))
                null_row = rel_n.fetchone()
                if null_row:
                    cols = [d[0].lower() for d in rel_n.description]
                    kv = ", ".join(f"{k}={v}" for k, v in list(zip(cols, null_row))[:3])
                    return (
                        f" ➔ 💀 Ловушка NOT IN с NULL: подзапрос к «{sub_tbl}» вернул строку с NULL ({kv}), "
                        f"из-за чего NOT IN обнулил всю выборку!"
                    )
            except Exception:
                pass

            if lhs_val is not None:
                return f" ➔ 🔎 Сработал NOT IN: значение [{lhs_expr.sql(det_engine.dialect)} = {lhs_val}] присутствует в «{sub_tbl}»"
        else:
            if lhs_val is not None:
                return f" ➔ 🔎 Не выполнился IN: значение [{lhs_expr.sql(det_engine.dialect)} = {lhs_val}] отсутствует в «{sub_tbl}»"

    return None


def _fetch_outer_row_before_where(
    det_engine: Any,
    con: Any,
    raw_sel: exp.Select,
    inner_cond: exp.Expression,
    alias_map: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    res: Dict[str, Any] = {}
    probe = exp.Select().from_(raw_sel.args.get("from_") or raw_sel.args.get("from"))
    for j in raw_sel.args.get("joins") or []:
        j_c = j.copy()
        if "CROSS" not in (j_c.kind or "").upper():
            j_c.set("side", "FULL")
            j_c.set("kind", None)
        probe.append("joins", j_c)

    projs: List[exp.Expression] = []
    keys: List[Tuple[str, str]] = []
    for al, meta in alias_map.items():
        for c_n in sorted(det_engine._get_table_cols_in_duck(con, meta["table"])):
            lbl = f"__o_{al}__{c_n}"
            projs.append(exp.alias_(exp.column(c_n, table=al), lbl))
            keys.append((f"{al}.{c_n}", c_n))

    if not projs:
        return res
    probe.set("expressions", projs)
    probe.set("where", exp.Where(this=inner_cond.copy()))
    probe.set("limit", exp.Limit(expression=exp.Literal.number(1)))
    try:
        row = con.execute(probe.sql("duckdb")).fetchone()
        if row:
            for idx, (fk, sk) in enumerate(keys):
                res[fk] = row[idx]
                if sk not in res:
                    res[sk] = row[idx]
    except Exception:
        pass
    return res


def _lookup_col_val(expr: exp.Expression, outer_vals: Dict[str, Any]) -> Any:
    if isinstance(expr, exp.Column):
        c_n = expr.name.lower()
        t_al = (expr.table or "").lower()
        fk = f"{t_al}.{c_n}" if t_al else c_n
        if fk in outer_vals:
            return outer_vals[fk]
        return outer_vals.get(c_n)
    return None


def _bind_outer_refs_in_subquery(
    sub_q: exp.Select, outer_vals: Dict[str, Any], outer_aliases: set
) -> exp.Select:
    bound = sub_q.copy()
    sub_aliases = set(extract_alias_map(bound).keys())
    for col in list(bound.find_all(exp.Column)):
        t_al = (col.table or "").lower()
        c_n = col.name.lower()
        if t_al and t_al in outer_aliases and t_al not in sub_aliases:
            fk = f"{t_al}.{c_n}"
            if fk in outer_vals or c_n in outer_vals:
                val = outer_vals.get(fk, outer_vals.get(c_n))
                if val is None:
                    col.replace(exp.Null())
                elif isinstance(val, (int, float)):
                    col.replace(exp.Literal.number(val))
                else:
                    col.replace(exp.Literal.string(str(val)))
    return bound