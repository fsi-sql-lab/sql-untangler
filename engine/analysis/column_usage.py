# Файл: engine/column_usage.py
# -*- coding: utf-8 -*-
"""
Анализ используемости колонок (Column Usage) и сбор автоподсказок:
1) available_columns — доступные поля внутри узла (с алиасами для расчётных узлов, без алиасов для staging).
2) output_columns — финальные выходные поля узла БЕЗ алиасов (для комбобокса Сыщика).
"""

from typing import Any, Dict, List, Set
import sqlglot
from sqlglot import exp

from engine.core.predicate_rules import extract_alias_map


def _extract_ddl_columns(ddl_sql: str) -> List[str]:
    try:
        ast = sqlglot.parse_one(ddl_sql, read="duckdb")
        if isinstance(ast, exp.Create) and isinstance(ast.this, exp.Schema):
            return [
                col.this.name.lower()
                for col in ast.this.expressions
                if isinstance(col, exp.ColumnDef) and col.this
            ]
    except Exception:
        pass
    return []


def enrich_nodes_with_column_usage_and_suggestions(
    nodes: Dict[str, Dict[str, Any]],
    edges: List[Dict[str, str]],
    queries: Dict[str, str],
    staging_ddl: Dict[str, str],
    execution: Dict[str, Any],
    dialect: str = "postgres",
) -> None:
    # 1. Собираем известные выходные колонки каждого узла (для staging — из DDL или DuckDB)
    known_node_cols: Dict[str, List[str]] = {}
    for nid, ninfo in nodes.items():
        cols: List[str] = []
        if ninfo["node_type"] == "staging":
            if nid in staging_ddl:
                cols = _extract_ddl_columns(staging_ddl[nid])
            if not cols:
                rows = (execution.get(nid) or {}).get("rows") or []
                if rows:
                    cols = [k.lower() for k in rows[0].keys()]
        else:
            cols = [p["alias"].lower() for p in ninfo.get("projections", []) if p.get("alias")]
            if not cols:
                rows = (execution.get(nid) or {}).get("rows") or []
                if rows:
                    cols = [k.lower() for k in rows[0].keys()]

        known_node_cols[nid] = list(dict.fromkeys(cols))
        # Чистые финальные колонки таблицы без алиасов — для подсказок Сыщика!
        ninfo["output_columns"] = [
            {"alias": "", "column": c, "source_table": nid, "expr": c}
            for c in known_node_cols[nid]
        ]

    # 2. Строим карту: какие колонки какого источника реально читаются в дочерних узлах
    used_by_consumers: Dict[str, Dict[str, Set[str]]] = {nid: {} for nid in nodes}
    parsed_selects: Dict[str, exp.Select] = {}

    for nid, ninfo in nodes.items():
        if ninfo["node_type"] == "staging":
            # Для зелёных карточек стейджинга доступные поля в WHERE — это собственные колонки таблицы!
            ninfo["available_columns"] = list(ninfo["output_columns"])
            continue
        owner = ninfo["owner_table"]
        sub_cte = ninfo["sub_cte"]
        raw_q = queries.get(owner, "")
        if not raw_q:
            continue
        try:
            root_ast = sqlglot.parse_one(raw_q, read=dialect)
            sel = None
            if sub_cte:
                for cte in root_ast.find_all(exp.CTE):
                    if cte.alias_or_name.lower() == sub_cte.lower():
                        sel = cte.this if isinstance(cte.this, exp.Select) else cte.find(exp.Select)
                        break
            else:
                m_copy = root_ast.copy()
                m_copy.set("with_", None)
                m_copy.set("with", None)
                sel = m_copy if isinstance(m_copy, exp.Select) else m_copy.find(exp.Select)
            if sel:
                parsed_selects[nid] = sel
        except Exception:
            continue

    for nid, sel in parsed_selects.items():
        ninfo = nodes[nid]
        owner = ninfo["owner_table"]
        alias_map = extract_alias_map(sel)

        def _resolve_source_nid(short_tbl: str) -> str:
            cte_candidate = f"{owner}::cte::{short_tbl}"
            if cte_candidate in nodes:
                return cte_candidate
            return short_tbl

        avail_list: List[Dict[str, str]] = []
        for al, meta in alias_map.items():
            src_nid = _resolve_source_nid(meta["table"])
            for col_name in known_node_cols.get(src_nid, []):
                avail_list.append({
                    "alias": al,
                    "column": col_name,
                    "source_table": meta["table"],
                    "expr": f"{al}.{col_name}",
                })
        ninfo["available_columns"] = avail_list

        for col_expr in sel.find_all(exp.Column):
            c_name = col_expr.name.lower()
            t_al = (col_expr.table or "").lower()
            if t_al and t_al in alias_map:
                src_nid = _resolve_source_nid(alias_map[t_al]["table"])
                if src_nid in used_by_consumers:
                    used_by_consumers[src_nid].setdefault(c_name, set()).add(ninfo["title"])
            elif not t_al:
                for meta in alias_map.values():
                    src_nid = _resolve_source_nid(meta["table"])
                    if c_name in known_node_cols.get(src_nid, []):
                        used_by_consumers[src_nid].setdefault(c_name, set()).add(ninfo["title"])

    # 3. Проставляем статус каждой колонке в SELECT
    has_outgoing_edges = {e["from"] for e in edges}
    for nid, ninfo in nodes.items():
        if ninfo["node_type"] == "staging":
            continue
        is_final_mart = nid not in has_outgoing_edges
        usage_map = used_by_consumers.get(nid, {})
        for proj in ninfo.get("projections", []):
            p_alias = proj["alias"].lower()
            consumers = sorted(usage_map.get(p_alias, set()))
            proj["used_by"] = consumers
            if is_final_mart:
                proj["usage_status"] = "final_output"
            elif consumers:
                proj["usage_status"] = "used"
            else:
                proj["usage_status"] = "unused"