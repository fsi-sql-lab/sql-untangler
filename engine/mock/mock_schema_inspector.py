# Файл: engine/mock/mock_schema_inspector.py
# -*- coding: utf-8 -*-
"""
Инспектор схемы таблиц, TLL-зависимостей и AST/CLL-подсказок:
- Собирает допустимые литералы из положительных WHERE/ON и проекций SELECT/UNION (исключая <> и NOT EXISTS/NOT IN).
- Определяет эксклюзивный подграф предков (TLL Subgraph Ownership) для любой витрины CTAS.
- Выводит типы колонок для входных таблиц (Staging) без CREATE TABLE и вычисляемых таблиц (CTAS),
  не изменяя состав колонок таблиц с явным пользовательским CREATE TABLE.
"""

from typing import Any, Dict, List, Optional, Set, Tuple
import re
import sqlglot
from sqlglot import exp

from engine.mock.ddl_from_insert import collect_used_columns_by_table
from engine.core.predicate_rules import extract_alias_map
from engine.core.script_parser import get_full_table_name

SUPPORTED_DUCKDB_TYPES = [
    "INTEGER",
    "BIGINT",
    "DECIMAL(12, 2)",
    "VARCHAR(50)",
    "VARCHAR(100)",
    "VARCHAR(1000)",
    "TEXT",
    "DATE",
    "TIMESTAMP",
    "BOOLEAN",
    "JSON",
    "INTEGER[]",
    "VARCHAR[]",
]


def _is_inside_negation(node: exp.Expression) -> bool:
    curr = node.parent
    while curr is not None:
        if isinstance(curr, exp.Not):
            return True
        curr = curr.parent
    return False


def _collect_ast_type_hints(queries_map: Dict[str, str], dialect: str) -> Tuple[Set[str], Set[str]]:
    numeric_cols: Set[str] = set()
    boolean_cols: Set[str] = set()

    for raw_sql in queries_map.values():
        try:
            ast = sqlglot.parse_one(raw_sql, read=dialect)
        except Exception:
            continue

        for math_node in ast.find_all((exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Sum, exp.Avg)):
            for col in math_node.find_all(exp.Column):
                if col.name:
                    numeric_cols.add(col.name.lower())

        for cmp_node in ast.find_all((exp.GT, exp.GTE, exp.LT, exp.LTE, exp.EQ, exp.NEQ)):
            left, right = cmp_node.left, cmp_node.right
            if isinstance(left, exp.Column) and isinstance(right, exp.Literal) and right.is_number:
                numeric_cols.add(left.name.lower())
            elif isinstance(right, exp.Column) and isinstance(left, exp.Literal) and left.is_number:
                numeric_cols.add(right.name.lower())
            elif isinstance(left, exp.Column) and isinstance(right, exp.Boolean):
                boolean_cols.add(left.name.lower())
            elif isinstance(right, exp.Column) and isinstance(left, exp.Boolean):
                boolean_cols.add(right.name.lower())

    return numeric_cols, boolean_cols


def _extract_candidate_literals_from_expr(expr: Optional[exp.Expression]) -> List[exp.Literal]:
    if expr is None:
        return []
    if isinstance(expr, exp.Literal):
        return [expr]
    if isinstance(expr, exp.Paren):
        return _extract_candidate_literals_from_expr(expr.this)
    if isinstance(expr, exp.Case):
        res: List[exp.Literal] = []
        for ifs in expr.args.get("ifs") or []:
            res.extend(_extract_candidate_literals_from_expr(ifs.args.get("true")))
        if expr.args.get("default") is not None:
            res.extend(_extract_candidate_literals_from_expr(expr.args.get("default")))
        return res
    if isinstance(expr, exp.Coalesce):
        return _extract_candidate_literals_from_expr(expr.this)
    return []


def _collect_union_branches_from_node(node: Optional[exp.Expression]) -> List[exp.Select]:
    if node is None:
        return []
    while isinstance(node, exp.Paren) and node.this is not None:
        node = node.this
    if isinstance(node, exp.Select):
        return [node]
    if isinstance(node, (exp.Union, exp.Intersect, exp.Except)):
        return _collect_union_branches_from_node(node.left) + _collect_union_branches_from_node(node.right)
    if isinstance(node, exp.Subquery):
        return _collect_union_branches_from_node(node.this)
    return []


def _collect_filter_value_hints(queries_map: Dict[str, str], dialect: str = "postgres") -> Dict[str, Any]:
    hints: Dict[str, Any] = {}
    null_when_rules: Dict[str, List[Dict[str, str]]] = {}

    def _add_lit(c_low: str, lit_node: exp.Literal) -> None:
        if not c_low or c_low == "*":
            return
        lst = hints.setdefault(c_low, [])
        if lit_node.is_number:
            try:
                num = float(lit_node.this)
                base_v = int(num) if num.is_integer() else num
                for v in (base_v, base_v + 10, max(1, int(base_v * 0.5))):
                    if v not in lst:
                        lst.append(v)
            except Exception:
                pass
        else:
            s_val = str(lit_node.this)
            if s_val and s_val not in lst:
                lst.append(s_val)

    for raw_sql in queries_map.values():
        try:
            ast = sqlglot.parse_one(raw_sql, read=dialect)
        except Exception:
            continue

        for cmp_n in ast.find_all((exp.EQ, exp.GT, exp.GTE, exp.LT, exp.LTE)):
            if _is_inside_negation(cmp_n):
                continue
            col_node = (
                cmp_n.left
                if isinstance(cmp_n.left, exp.Column)
                else (cmp_n.right if isinstance(cmp_n.right, exp.Column) else None)
            )
            other_side = cmp_n.right if col_node is cmp_n.left else cmp_n.left
            if col_node and col_node.name:
                c_low = col_node.name.lower()
                for lit_node in _extract_candidate_literals_from_expr(other_side):
                    _add_lit(c_low, lit_node)

        for in_n in ast.find_all(exp.In):
            if _is_inside_negation(in_n):
                continue
            if isinstance(in_n.this, exp.Column) and in_n.this.name:
                c_low = in_n.this.name.lower()
                for expr in in_n.expressions or []:
                    if isinstance(expr, exp.Literal):
                        _add_lit(c_low, expr)

        query_scopes: List[exp.Expression] = [cte.this for cte in ast.find_all(exp.CTE) if cte.this]
        main_copy = ast.copy()
        main_copy.set("with_", None)
        main_copy.set("with", None)
        query_scopes.append(main_copy)

        for q_scope in query_scopes:
            branches = _collect_union_branches_from_node(q_scope)
            if not branches:
                continue
            base_aliases = [
                (p.alias_or_name or "").lower()
                for p in branches[0].expressions
            ]
            for b_sel in branches:
                branch_const_pairs: List[Tuple[str, str]] = []
                branch_null_cols: List[str] = []
                for idx, p in enumerate(b_sel.expressions):
                    out_al = (
                        base_aliases[idx]
                        if idx < len(base_aliases) and base_aliases[idx]
                        else (p.alias_or_name or "").lower()
                    )
                    if not out_al or out_al == "*":
                        continue
                    inner = p.this if isinstance(p, exp.Alias) else p
                    while isinstance(inner, exp.Paren) and inner.this is not None:
                        inner = inner.this
                    if isinstance(inner, exp.Null):
                        branch_null_cols.append(out_al)
                    else:
                        for lit_n in _extract_candidate_literals_from_expr(inner):
                            _add_lit(out_al, lit_n)
                            if not lit_n.is_number:
                                branch_const_pairs.append((out_al, str(lit_n.this)))

                if len(branches) > 1 and branch_const_pairs and branch_null_cols:
                    for null_c in branch_null_cols:
                        for disc_c, disc_v in branch_const_pairs:
                            rule = {"col": disc_c, "val": disc_v}
                            lst_r = null_when_rules.setdefault(null_c, [])
                            if rule not in lst_r:
                                lst_r.append(rule)

    if null_when_rules:
        hints["__null_when__"] = null_when_rules
    return hints


def infer_column_type(
    col_name: str,
    sample_literals: List[str],
    numeric_hints: Set[str] = frozenset(),
    boolean_hints: Set[str] = frozenset(),
) -> str:
    c_low = col_name.lower()
    has_non_numeric_str_lit = False

    for lit in sample_literals:
        s_lit = str(lit).strip()
        if not s_lit:
            continue
        if re.match(r"^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}", s_lit):
            return "TIMESTAMP"
        if re.match(r"^\d{4}-\d{2}-\d{2}$", s_lit):
            return "DATE"
        if s_lit.startswith("{") and s_lit.endswith("}"):
            return "JSON"
        try:
            float(s_lit.replace(",", "."))
        except ValueError:
            if s_lit.lower() not in ("true", "false"):
                has_non_numeric_str_lit = True

    if c_low in boolean_hints or c_low.startswith(("is_", "has_", "can_")) or c_low.endswith("_flag"):
        return "BOOLEAN"
    if c_low.startswith("flg_") or c_low.endswith("_flg"):
        return "INTEGER"
    if "json" in c_low or c_low.endswith(("_payload", "_meta")):
        return "JSON"
    if c_low.endswith(("_at", "_ts", "_timestamp", "_dttm")):
        return "TIMESTAMP"
    if c_low.endswith(("_dt", "_date", "_since", "_day", "_from", "_to")):
        return "DATE"

    if has_non_numeric_str_lit or c_low.endswith((
        "_status", "_state", "_type", "_kind", "_name", "_code",
        "_desc", "_method", "_category", "_currency", "_sku", "_label",
    )):
        return "VARCHAR(100)"

    if c_low.endswith(("_id", "_cnt", "_count", "_num", "_qty", "_rn", "_year")) or c_low in (
        "id", "qty", "quantity", "cnt", "count", "rn", "age", "year", "month", "rank", "salary", "wage"
    ):
        return "INTEGER"
    if c_low in numeric_hints or any(
        w in c_low
        for w in (
            "amount", "sum", "price", "rate", "cost", "val", "pct", "tax", "fee",
            "mult", "discount", "total", "balance", "budget", "rub", "usd",
            "salary", "income", "revenue", "profit", "bonus", "pay", "wage",
        )
    ):
        return "DECIMAL(12, 2)"
    return "VARCHAR(100)"


def _collect_ctas_dependencies(engine: Any) -> Tuple[Dict[str, List[str]], Dict[str, List[str]]]:
    direct_sources_by_ctas: Dict[str, List[str]] = {}
    consumers_by_source: Dict[str, List[str]] = {}

    for ctas_name, raw_sql in engine.queries.items():
        ctas_low = ctas_name.lower()
        sources: List[str] = []
        try:
            ast = sqlglot.parse_one(raw_sql, read=engine.dialect)
            cte_names = {c.alias_or_name.lower() for c in ast.find_all(exp.CTE)}
            for tbl in ast.find_all(exp.Table):
                if not tbl.name:
                    continue
                t_full = get_full_table_name(tbl)
                if t_full and t_full not in cte_names and t_full != ctas_low:
                    if t_full not in sources:
                        sources.append(t_full)
        except Exception:
            pass

        direct_sources_by_ctas[ctas_low] = sources
        for s in sources:
            consumers = consumers_by_source.setdefault(s, [])
            if ctas_low not in consumers:
                consumers.append(ctas_low)

    return direct_sources_by_ctas, consumers_by_source


def _get_exclusive_upstream_chain(
    target_low: str,
    direct_sources_by_ctas: Dict[str, List[str]],
    consumers_by_source: Dict[str, List[str]],
    queries_map: Dict[str, str],
) -> List[str]:
    all_ancestors: List[str] = []
    queue: List[str] = [target_low]
    visited: Set[str] = {target_low}

    while queue:
        curr = queue.pop(0)
        for src in direct_sources_by_ctas.get(curr, []):
            if src not in visited:
                visited.add(src)
                all_ancestors.append(src)
                if src in direct_sources_by_ctas:
                    queue.append(src)

    subgraph_scope: Set[str] = {target_low} | set(all_ancestors)

    non_exclusive: Set[str] = set()
    changed = True
    while changed:
        changed = False
        for node in all_ancestors:
            if node in non_exclusive:
                continue
            cons = set(consumers_by_source.get(node, []))
            if not cons.issubset(subgraph_scope - non_exclusive):
                non_exclusive.add(node)
                changed = True

    strict_exclusive = [n for n in all_ancestors if n not in non_exclusive]
    return strict_exclusive if strict_exclusive else list(all_ancestors)


def _infer_ctas_projection_types(
    raw_sql: str,
    dialect: str,
    known_col_types: Dict[Tuple[str, str], str],
    fallback_col_types_by_name: Dict[str, str],
) -> Dict[str, str]:
    res_types: Dict[str, str] = {}
    try:
        root_ast = sqlglot.parse_one(raw_sql, read=dialect)
    except Exception:
        return res_types

    local_types = dict(known_col_types)
    local_by_name = dict(fallback_col_types_by_name)

    def _resolve_expr_type(expr: exp.Expression, alias_map: Dict[str, Dict[str, Any]]) -> Optional[str]:
        e = expr.this if isinstance(expr, exp.Alias) else expr
        while isinstance(e, exp.Paren) and e.this is not None:
            e = e.this
        if isinstance(e, exp.Column) and e.name:
            c_low = e.name.lower()
            t_al = (e.table or "").lower()
            if t_al and t_al in alias_map:
                src_tbl = alias_map[t_al]["table"]
                if (src_tbl, c_low) in local_types:
                    return local_types[(src_tbl, c_low)]
            for m in alias_map.values():
                if (m["table"], c_low) in local_types:
                    return local_types[(m["table"], c_low)]
            return local_by_name.get(c_low)
        if isinstance(e, (exp.Cast, exp.TryCast)) and e.to:
            return e.to.sql(dialect).upper()
        if isinstance(e, exp.Count):
            return "INTEGER"
        if isinstance(e, (exp.Sum, exp.Avg, exp.Min, exp.Max, exp.Coalesce)):
            inner = e.this
            if inner is not None:
                tp = _resolve_expr_type(inner, alias_map)
                if tp:
                    return tp
        if isinstance(e, (exp.Add, exp.Sub, exp.Mul, exp.Div)):
            lt = _resolve_expr_type(e.left, alias_map) if e.left else None
            rt = _resolve_expr_type(e.right, alias_map) if e.right else None
            if lt and ("DEC" in lt or "NUM" in lt or "FLOAT" in lt):
                return lt
            if rt and ("DEC" in rt or "NUM" in rt or "FLOAT" in rt):
                return rt
            return lt or rt or "DECIMAL(12, 2)"
        return None

    for cte in root_ast.find_all(exp.CTE):
        c_name = cte.alias_or_name.lower()
        c_sel = cte.this if isinstance(cte.this, exp.Select) else cte.this.find(exp.Select)
        if not c_sel:
            continue
        c_alias_map = extract_alias_map(c_sel)
        for p in c_sel.expressions:
            out_c = (p.alias_or_name or "").lower()
            if out_c and out_c != "*":
                tp = _resolve_expr_type(p, c_alias_map)
                if tp:
                    local_types[(c_name, out_c)] = tp
                    local_by_name.setdefault(out_c, tp)

    main_body = root_ast.copy()
    main_body.set("with_", None)
    main_body.set("with", None)
    main_sel = main_body if isinstance(main_body, exp.Select) else main_body.find(exp.Select)
    if main_sel:
        m_alias_map = extract_alias_map(main_sel)
        for p in main_sel.expressions:
            out_c = (p.alias_or_name or "").lower()
            if out_c and out_c != "*":
                tp = _resolve_expr_type(p, m_alias_map)
                if tp:
                    res_types[out_c] = tp

    return res_types


def inspect_source_tables_schema(engine: Any) -> Dict[str, Any]:
    state = engine.build_graph_state()
    nodes = state.get("nodes") or {}
    exec_map = state.get("execution") or {}

    numeric_hints, boolean_hints = _collect_ast_type_hints(engine.queries, engine.dialect)
    used_cols_by_tbl = collect_used_columns_by_table(engine.queries, engine.dialect)
    filter_hints = _collect_filter_value_hints(engine.queries, engine.dialect)
    direct_sources_by_ctas, consumers_by_source = _collect_ctas_dependencies(engine)
    inferred_cols: Dict[str, Dict[str, List[str]]] = {}

    for _, raw_sql in engine.queries.items():
        try:
            root_ast = sqlglot.parse_one(raw_sql, read=engine.dialect)
        except Exception:
            continue

        cte_names = {c.alias_or_name.lower() for c in root_ast.find_all(exp.CTE)}
        for sel in root_ast.find_all(exp.Select):
            alias_to_tbl: Dict[str, str] = {}
            from_c = sel.args.get("from_") or sel.args.get("from")
            if from_c and isinstance(from_c.this, exp.Table):
                t = get_full_table_name(from_c.this)
                alias_to_tbl[(from_c.this.alias or from_c.this.name).lower()] = t
                alias_to_tbl[t] = t
            for j in sel.args.get("joins") or []:
                if isinstance(j.this, exp.Table):
                    t = get_full_table_name(j.this)
                    alias_to_tbl[(j.this.alias or j.this.name).lower()] = t
                    alias_to_tbl[t] = t

            for col in sel.find_all(exp.Column):
                c_name = col.name.lower()
                if not c_name or c_name == "*":
                    continue
                t_al = (col.table or "").lower()
                target_tbl = (
                    alias_to_tbl.get(t_al)
                    if t_al
                    else (next(iter(alias_to_tbl.values())) if len(set(alias_to_tbl.values())) == 1 else None)
                )
                if target_tbl and target_tbl not in cte_names and target_tbl not in engine.queries:
                    inferred_cols.setdefault(target_tbl, {}).setdefault(c_name, [])
                    parent = col.parent
                    if isinstance(parent, exp.Binary):
                        other = parent.right if parent.left is col else parent.left
                        if isinstance(other, exp.Literal):
                            inferred_cols[target_tbl][c_name].append(str(other.this))

    staging_ids = sorted(
        nid for nid, n in nodes.items() if n["node_type"] == "staging" or nid in engine.staging_ddl
    )
    tables_info: List[Dict[str, Any]] = []
    known_col_types: Dict[Tuple[str, str], str] = {}
    fallback_col_types_by_name: Dict[str, str] = {}

    for tbl in staging_ids:
        has_create = tbl in engine.staging_ddl
        columns_list: List[Dict[str, str]] = []

        if has_create:
            try:
                ddl_ast = sqlglot.parse_one(engine.staging_ddl[tbl], read=engine.dialect)
                if isinstance(ddl_ast.this, exp.Schema):
                    for col_def in ddl_ast.this.expressions:
                        if isinstance(col_def, exp.ColumnDef):
                            c_name = col_def.this.name.lower()
                            c_type = col_def.kind.sql(engine.dialect).upper() if col_def.kind else "VARCHAR(100)"
                            if c_type == "BIT":
                                c_type = "BOOLEAN"
                            columns_list.append({"name": c_name, "type": c_type})
            except Exception:
                pass

        existing_names = {c["name"] for c in columns_list}
        # Угадываем колонки из SELECT ТОЛЬКО тогда, когда у таблицы нет явного CREATE TABLE в скрипте!
        if not (has_create and columns_list):
            for c_name, lits in inferred_cols.get(tbl, {}).items():
                if c_name not in existing_names:
                    columns_list.append({
                        "name": c_name,
                        "type": infer_column_type(c_name, lits, numeric_hints, boolean_hints),
                    })
                    existing_names.add(c_name)

        if not columns_list:
            columns_list = [{"name": "id", "type": "INTEGER"}, {"name": "name", "type": "VARCHAR(100)"}]

        for c_item in columns_list:
            known_col_types[(tbl, c_item["name"].lower())] = c_item["type"]
            fallback_col_types_by_name.setdefault(c_item["name"].lower(), c_item["type"])

        existing_rows = (exec_map.get(tbl) or {}).get("rows") or []
        raw_used = used_cols_by_tbl.get(tbl) or []
        if has_create and existing_names:
            used_in_q = [c for c in raw_used if c in existing_names] or [c["name"] for c in columns_list]
        else:
            used_in_q = raw_used or [c["name"] for c in columns_list]

        tables_info.append({
            "table_name": tbl,
            "is_computed": False,
            "has_create_in_script": has_create,
            "include_create": True,
            "columns": columns_list,
            "used_columns": used_in_q,
            "direct_sources": [],
            "exclusive_sources": [],
            "existing_rows": existing_rows,
            "rows": existing_rows,
        })

    for ctas_tbl, raw_q_sql in engine.queries.items():
        ctas_low = ctas_tbl.lower()
        node_info = nodes.get(ctas_low) or {}
        existing_rows = (exec_map.get(ctas_low) or {}).get("rows") or []
        ctas_cols: List[Dict[str, str]] = []

        proj_type_map = _infer_ctas_projection_types(
            raw_q_sql, engine.dialect, known_col_types, fallback_col_types_by_name
        )

        if existing_rows:
            first_row = existing_rows[0]
            for c_name, val in first_row.items():
                c_low = c_name.lower()
                sample_lits = [str(val)] if val is not None else []
                c_tp = proj_type_map.get(c_low) or infer_column_type(
                    c_low, sample_lits, numeric_hints, boolean_hints
                )
                ctas_cols.append({"name": c_low, "type": c_tp})
        else:
            for proj in node_info.get("projections") or []:
                c_low = (proj.get("alias") or "").lower()
                if c_low and c_low != "*":
                    c_tp = proj_type_map.get(c_low) or infer_column_type(
                        c_low, [], numeric_hints, boolean_hints
                    )
                    ctas_cols.append({"name": c_low, "type": c_tp})

        if not ctas_cols:
            ctas_cols = [{"name": "id", "type": "INTEGER"}]

        for c_item in ctas_cols:
            known_col_types[(ctas_low, c_item["name"].lower())] = c_item["type"]
            fallback_col_types_by_name.setdefault(c_item["name"].lower(), c_item["type"])

        direct_srcs = direct_sources_by_ctas.get(ctas_low, [])
        exclusive_srcs = _get_exclusive_upstream_chain(
            ctas_low, direct_sources_by_ctas, consumers_by_source, engine.queries
        )

        tables_info.append({
            "table_name": ctas_low,
            "is_computed": True,
            "has_create_in_script": True,
            "include_create": False,
            "columns": ctas_cols,
            "used_columns": [c["name"] for c in ctas_cols],
            "direct_sources": direct_srcs,
            "exclusive_sources": exclusive_srcs,
            "existing_rows": existing_rows,
            "rows": existing_rows,
        })

    return {
        "supported_types": SUPPORTED_DUCKDB_TYPES,
        "filter_hints": filter_hints,
        "tables": tables_info,
    }