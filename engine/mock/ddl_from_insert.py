# Файл: engine/ddl_from_insert.py
# -*- coding: utf-8 -*-
"""
Генератор CREATE TABLE по существующим INSERT INTO (Пункт 5)
и анализатор реально используемых в SELECT-запросах колонок (Пункт 6):
- Если в INSERT указаны колонки: INSERT INTO tbl (a, b) VALUES (...), берёт имена оттуда.
- Если INSERT без списка колонок: ищет имена колонок таблицы tbl по SELECT-запросам скрипта,
  а недостающие дополняет как col_1, col_2.
- Типы колонок выводятся из фактических литералов VALUES + подсказок AST запросов.
"""

import re
from typing import Any, Dict, List, Set, Tuple
import sqlglot
from sqlglot import exp

from engine.core.script_parser import get_full_table_name, split_sql_with_spans


def collect_used_columns_by_table(queries_map: Dict[str, str], dialect: str = "postgres") -> Dict[str, List[str]]:
    """Возвращает для каждой входной таблицы упорядоченный список колонок, реально используемых в запросах."""
    used: Dict[str, List[str]] = {}
    for raw_sql in queries_map.values():
        try:
            root_ast = sqlglot.parse_one(raw_sql, read=dialect)
        except Exception:
            continue
        cte_names = {c.alias_or_name.lower() for c in root_ast.find_all(exp.CTE)}
        for sel in root_ast.find_all(exp.Select):
            alias_to_tbl: Dict[str, str] = {}
            from_c = sel.args.get("from_") or sel.args.get("from")
            if from_c and isinstance(from_c.this, exp.Table):
                t_full = get_full_table_name(from_c.this)
                al = (from_c.this.alias or from_c.this.name).lower()
                alias_to_tbl[al] = t_full
                alias_to_tbl[t_full] = t_full
            for j in sel.args.get("joins") or []:
                if isinstance(j.this, exp.Table):
                    t_full = get_full_table_name(j.this)
                    al = (j.this.alias or j.this.name).lower()
                    alias_to_tbl[al] = t_full
                    alias_to_tbl[t_full] = t_full

            for col in sel.find_all(exp.Column):
                c_name = col.name.lower()
                if not c_name or c_name == "*":
                    continue
                t_al = (col.table or "").lower()
                target_t = (
                    alias_to_tbl.get(t_al)
                    if t_al
                    else (next(iter(alias_to_tbl.values())) if len(set(alias_to_tbl.values())) == 1 else None)
                )
                if target_t and target_t not in cte_names and target_t not in queries_map:
                    lst = used.setdefault(target_t, [])
                    if c_name not in lst:
                        lst.append(c_name)
    return used


def infer_type_from_sql_literals(
    col_name: str,
    lit_nodes: List[exp.Expression],
    numeric_hints: Set[str],
    boolean_hints: Set[str],
) -> str:
    c_low = col_name.lower()
    non_null = [n for n in lit_nodes if not isinstance(n, exp.Null)]

    for n in non_null:
        sql_s = n.sql("postgres").strip()
        val_s = n.name if isinstance(n, exp.Literal) else sql_s.strip("'")
        if sql_s.upper().startswith("TIMESTAMP") or re.match(r"^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}", val_s):
            return "TIMESTAMP"
        if sql_s.upper().startswith("DATE") or re.match(r"^\d{4}-\d{2}-\d{2}$", val_s):
            return "DATE"
        if isinstance(n, exp.Boolean) or sql_s.upper() in ("TRUE", "FALSE"):
            return "BOOLEAN"

    if non_null and all(isinstance(n, exp.Literal) and n.is_number for n in non_null):
        has_dot = any("." in str(n.this) for n in non_null)
        return "DECIMAL(12, 2)" if (has_dot or c_low in numeric_hints) else "INTEGER"

    if c_low in boolean_hints or c_low.startswith(("is_", "has_")):
        return "BOOLEAN"
    if c_low.endswith(("_at", "_ts", "_timestamp")):
        return "TIMESTAMP"
    if c_low.endswith(("_dt", "_date")):
        return "DATE"
    if c_low in ("id", "rn", "qty", "quantity", "cnt") or c_low.endswith(("_id", "_cnt", "_qty")):
        return "INTEGER"
    if c_low in numeric_hints or any(w in c_low for w in ("amount", "sum", "price", "rate", "cost", "budget", "total")):
        return "DECIMAL(12, 2)"
    return "VARCHAR(100)"


def generate_create_table_for_insert_in_script(
    engine: Any, target_table: str
) -> str:
    """
    Пункт 5: Находит все INSERT INTO <target_table> в текущем скрипте,
    выводит имена колонок (из INSERT или из SELECT-запросов) и их типы,
    и вставляет CREATE TABLE <target_table> (...) прямо перед первым INSERT этой таблицы!
    """
    from engine.mock.mock_data_generator import _collect_ast_type_hints

    t_clean = target_table.strip().lower()
    raw_script = engine.raw_script_text
    spans = split_sql_with_spans(raw_script)

    used_cols_map = collect_used_columns_by_table(engine.queries, engine.dialect)
    numeric_hints, boolean_hints = _collect_ast_type_hints(engine.queries, engine.dialect)

    explicit_cols: List[str] = []
    values_by_col_idx: Dict[int, List[exp.Expression]] = {}
    max_tuple_len = 0
    first_insert_char_pos = None

    for s_pos, _, chunk in spans:
        clean_c = chunk.rstrip(";").strip()
        try:
            ast = sqlglot.parse_one(clean_c, read=engine.dialect)
        except Exception:
            continue
        if isinstance(ast, exp.Insert):
            ins_tbl = get_full_table_name(ast.this)
            if ins_tbl != t_clean:
                continue
            if first_insert_char_pos is None:
                first_insert_char_pos = s_pos
            if isinstance(ast.this, exp.Schema) and ast.this.expressions and not explicit_cols:
                explicit_cols = [c.name.lower() for c in ast.this.expressions if hasattr(c, "name")]
            val_node = ast.expression
            if isinstance(val_node, exp.Values):
                for tup in val_node.expressions:
                    exprs = tup.expressions
                    max_tuple_len = max(max_tuple_len, len(exprs))
                    for idx, lit in enumerate(exprs):
                        values_by_col_idx.setdefault(idx, []).append(lit)

    if max_tuple_len == 0 and not explicit_cols:
        raise ValueError(f"В скрипте не найдены строки INSERT INTO для таблицы '{t_clean}'.")

    ast_cols = used_cols_map.get(t_clean, [])
    num_cols = max(len(explicit_cols), max_tuple_len, len(ast_cols), 1)

    final_col_names: List[str] = []
    for idx in range(num_cols):
        if idx < len(explicit_cols):
            c_n = explicit_cols[idx]
        elif idx < len(ast_cols):
            c_n = ast_cols[idx]
        else:
            c_n = "id" if idx == 0 else f"col_{idx + 1}"
        if c_n in final_col_names:
            c_n = f"{c_n}_{idx + 1}"
        final_col_names.append(c_n)

    col_defs: List[str] = []
    for idx, c_n in enumerate(final_col_names):
        lits = values_by_col_idx.get(idx, [])
        c_type = infer_type_from_sql_literals(c_n, lits, numeric_hints, boolean_hints)
        col_defs.append(f"    {c_n} {c_type}")

    create_sql = f"CREATE TABLE {t_clean} (\n" + ",\n".join(col_defs) + "\n);\n\n"

    if first_insert_char_pos is not None:
        return raw_script[:first_insert_char_pos] + create_sql + raw_script[first_insert_char_pos:]
    return create_sql + raw_script