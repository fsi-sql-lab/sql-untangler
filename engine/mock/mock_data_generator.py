# Файл: engine/mock/mock_data_generator.py
# -*- coding: utf-8 -*-
"""
Генератор тестовых строк (generate_random_rows_for_columns), сборщик SQL (CREATE TABLE + INSERT INTO)
и точка входа в обратный синтезатор (preview_reverse_dependencies).
Инспекция схемы и TLL/CLL-подсказок выделена в engine/mock/mock_schema_inspector.py.
"""

from datetime import date, timedelta
from typing import Any, Dict, List, Optional
import re
import sqlglot
from sqlglot import exp

from engine.core.script_parser import get_full_table_name, split_sql_with_spans
from engine.mock.mock_schema_inspector import (
    SUPPORTED_DUCKDB_TYPES,
    _collect_ast_type_hints,
    _collect_ctas_dependencies,
    _collect_filter_value_hints,
    _get_exclusive_upstream_chain,
    _infer_ctas_projection_types,
    infer_column_type,
    inspect_source_tables_schema,
)


MAX_INSERTS_PER_TABLE = 100


def preview_reverse_dependencies(
    engine: Any,
    target_table: str,
    target_rows: List[Dict[str, Any]],
    working_tables: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    from engine.mock.reverse_data_synth import synthesize_reverse_dependencies

    target_low = (target_table or "").strip().lower()
    if target_low not in engine.queries:
        raise ValueError(f"Таблица «{target_table}» не является вычисляемой таблицей (CTAS).")

    direct_sources_by_ctas, consumers_by_source = _collect_ctas_dependencies(engine)
    direct_srcs = direct_sources_by_ctas.get(target_low, [])
    exclusive_srcs = _get_exclusive_upstream_chain(
        target_low, direct_sources_by_ctas, consumers_by_source, engine.queries
    )
    shared_srcs = [
        {"table_name": s, "used_by": consumers_by_source.get(s, [])}
        for s in direct_srcs
        if s not in exclusive_srcs
    ]
    schema_snapshot = inspect_source_tables_schema(engine)

    return synthesize_reverse_dependencies(
        engine=engine,
        target_table=target_low,
        target_rows=target_rows,
        working_tables=working_tables,
        schema_snapshot=schema_snapshot,
        direct_srcs=direct_srcs,
        exclusive_srcs=exclusive_srcs,
        shared_srcs=shared_srcs,
        generate_random_fn=generate_random_rows_for_columns,
        build_sql_fn=build_sql_for_table_data,
    )


def generate_random_rows_for_columns(
    columns: List[Dict[str, str]],
    count: int = 5,
    start_offset: int = 0,
    filter_hints: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    count = max(0, min(int(count), MAX_INSERTS_PER_TABLE))
    rows: List[Dict[str, Any]] = []
    base_dt = date(2026, 10, 1)
    hints = filter_hints or {}
    null_when_map = hints.get("__null_when__") or {}

    for i in range(count):
        seq = start_offset + i + 1
        row: Dict[str, Any] = {}
        for col_idx, col in enumerate(columns):
            c_name = col["name"]
            c_type = (col.get("type") or "VARCHAR(100)").upper()
            c_low = c_name.lower()
            col_hints = hints.get(c_low, []) if isinstance(hints.get(c_low), list) else []
            hint_pos = i if col_idx % 2 == 0 else (i // 2 + i)

            if "DATE" in c_type and "TIME" not in c_type:
                d_val = base_dt + timedelta(days=(seq - 1) % 28)
                row[c_name] = d_val.isoformat()
            elif "TIME" in c_type:
                d_val = base_dt + timedelta(days=(seq - 1) % 28)
                row[c_name] = f"{d_val.isoformat()} 12:00:00"
            elif any(k in c_type for k in ("DEC", "NUM", "FLOAT", "DOUBLE", "REAL")):
                num_hints = [x for x in col_hints if isinstance(x, (int, float))]
                if num_hints:
                    row[c_name] = round(float(num_hints[hint_pos % len(num_hints)]), 2)
                else:
                    row[c_name] = round(seq * 100.0, 2)
            elif "BOOL" in c_type:
                row[c_name] = "true" if seq % 2 == 1 else "false"
            elif "JSON" in c_type:
                row[c_name] = f'{{"channel": "web", "seq": {seq}}}'
            elif "INT" in c_type or "SERIAL" in c_type:
                if c_low.startswith(("is_", "has_", "flg_")) or c_low.endswith(("_flg", "_flag")):
                    row[c_name] = 1 if seq % 2 == 1 else 0
                elif any(w in c_low for w in ("salary", "amount", "price", "sum", "budget", "bonus", "income")):
                    row[c_name] = seq * 1000
                else:
                    row[c_name] = seq
            else:
                str_hints = [str(x) for x in col_hints if not isinstance(x, (int, float))]
                if str_hints:
                    row[c_name] = str_hints[hint_pos % len(str_hints)]
                elif "email" in c_low:
                    row[c_name] = f"user_{seq}@mail.ru"
                else:
                    row[c_name] = f"{c_name}_{seq}"

        if null_when_map:
            row_low = {k.lower(): v for k, v in row.items()}
            for col in columns:
                c_low = col["name"].lower()
                for rule in null_when_map.get(c_low, []):
                    disc_col = rule.get("col", "").lower()
                    disc_val = rule.get("val", "")
                    if disc_col in row_low and str(row_low[disc_col]).lower() == str(disc_val).lower():
                        row[col["name"]] = ""

        rows.append(row)
    return rows


def _format_array_literal_sql(raw_v: Any, c_type: str) -> str:
    if isinstance(raw_v, list):
        items = raw_v
    else:
        s = str(raw_v).strip()
        if s.upper().startswith("ARRAY[") and s.endswith("]"):
            return s
        if (s.startswith("[") and s.endswith("]")) or (s.startswith("{") and s.endswith("}")):
            inner = s[1:-1].strip()
            items = [x.strip().strip("'\"") for x in inner.split(",") if x.strip()] if inner else []
        else:
            items = [x.strip().strip("'\"") for x in s.split(",") if x.strip()]

    is_num_arr = any(k in c_type.upper() for k in ("INT", "DEC", "NUM", "FLOAT", "DOUBLE"))
    if not items:
        return "'{}'"
    if is_num_arr:
        clean_nums = []
        for it in items:
            try:
                float(str(it).replace(",", "."))
                clean_nums.append(str(it).replace(",", "."))
            except ValueError:
                clean_nums.append("0")
        return f"ARRAY[{', '.join(clean_nums)}]"
    escaped_items = [f"'{str(it).replace(chr(39), chr(39) * 2)}'" for it in items]
    return f"ARRAY[{', '.join(escaped_items)}]"


def build_sql_for_table_data(
    table_name: str,
    columns: List[Dict[str, str]],
    rows: List[Dict[str, Any]],
    include_create: bool = True,
) -> str:
    t_clean = table_name.strip().lower()
    blocks: List[str] = []

    if include_create and columns:
        col_defs = [
            f"    {c['name'].strip().lower()} {(c.get('type') or 'varchar(100)').strip().lower()}"
            for c in columns
        ]
        blocks.append(f"create table {t_clean} (\n" + ",\n".join(col_defs) + "\n);")

    if rows and columns:
        truncated_note = ""
        if len(rows) > MAX_INSERTS_PER_TABLE:
            rows = rows[:MAX_INSERTS_PER_TABLE]
            truncated_note = f"-- ⚠️ Ограничено до {MAX_INSERTS_PER_TABLE} строк (лимит INSERT на таблицу)\n"
        col_names_csv = ", ".join(c["name"].strip().lower() for c in columns)
        tuples_sql: List[str] = []
        for r in rows:
            vals: List[str] = []
            for c in columns:
                c_name = c["name"]
                c_type = (c.get("type") or "VARCHAR").upper()
                raw_v = r.get(c_name)
                if raw_v is None or str(raw_v).strip().upper() in (
                    "",
                    "NULL",
                    "[NULL]",
                    "<NULL>",
                    "(NULL)",
                    "\\N",
                ):
                    vals.append("null")
                elif "[]" in c_type or "ARRAY" in c_type or "LIST" in c_type:
                    vals.append(_format_array_literal_sql(raw_v, c_type))
                elif "BOOL" in c_type:
                    vals.append(
                        "true"
                        if str(raw_v).strip().lower() in ("true", "1", "yes", "t")
                        else "false"
                    )
                elif any(
                    t in c_type
                    for t in ("INT", "DEC", "NUM", "FLOAT", "DOUBLE", "REAL", "SERIAL")
                ):
                    try:
                        clean_num = str(raw_v).strip().replace(",", ".")
                        float(clean_num)
                        vals.append(clean_num)
                    except ValueError:
                        vals.append("0")
                else:
                    s_raw = str(raw_v).strip()
                    if re.match(r"^'.*'::[a-zA-Z0-9_]+$", s_raw, flags=re.DOTALL):
                        vals.append(s_raw)
                    else:
                        escaped = str(raw_v).replace("'", "''")
                        vals.append(f"'{escaped}'")
            tuples_sql.append(f"({', '.join(vals)})")

        if len(tuples_sql) == 1:
            blocks.append(f"{truncated_note}insert into {t_clean} ({col_names_csv})\nvalues {tuples_sql[0]};")
        else:
            joined = ",\n    ".join(tuples_sql)
            blocks.append(f"{truncated_note}insert into {t_clean} ({col_names_csv})\nvalues\n    {joined};")

    return "\n\n".join(blocks)


def _split_leading_sql_comments(chunk: str) -> tuple[str, str]:
    """
    Отделяет ведущие SQL-комментарии (-- ... и /* ... */) от тела оператора,
    чтобы при перезаписи CREATE TABLE / INSERT комментарии над ними не удалялись.
    """
    idx = 0
    n = len(chunk)
    while idx < n:
        while idx < n and chunk[idx].isspace():
            idx += 1
        if idx >= n:
            break
        if chunk.startswith("--", idx):
            nl = chunk.find("\n", idx + 2)
            idx = n if nl == -1 else nl + 1
        elif chunk.startswith("/*", idx):
            end_c = chunk.find("*/", idx + 2)
            idx = n if end_c == -1 else end_c + 2
        else:
            break
    return chunk[:idx].strip(), chunk[idx:].strip()


def apply_all_mock_tables_to_script(
    raw_script: str,
    tables_payload: List[Dict[str, Any]],
    dialect: str = "postgres",
) -> str:
    modified_map: Dict[str, Dict[str, Any]] = {
        t["table_name"].strip().lower(): t
        for t in tables_payload
        if t.get("table_name")
        and not t.get("is_computed", False)
        and bool(t.get("_is_dirty", True))
    }
    if not modified_map:
        return raw_script

    def _build_modified_table_sql(t_name: str) -> str:
        t_data = modified_map[t_name]
        cols = t_data.get("columns") or []
        rows = t_data.get("rows") or []
        need_create = bool(
            t_data.get("include_create", True) or t_data.get("has_create_in_script", False)
        )
        return build_sql_for_table_data(t_name, cols, rows, include_create=need_create).strip()

    spans = split_sql_with_spans(raw_script)
    if not spans:
        generated_only = [
            _build_modified_table_sql(t_n)
            for t_n in modified_map
            if _build_modified_table_sql(t_n)
        ]
        tail_comm = raw_script.strip()
        if tail_comm:
            return "\n\n".join([tail_comm] + generated_only)
        return "\n\n".join(generated_only)

    out_chunks: List[str] = []
    emitted_tables: set[str] = set()
    inserted_unseen_before_calc = False
    prev_end = 0

    for s_char, e_char, chunk in spans:
        # 1. Сохраняем любые комментарии в промежутке между предыдущим и текущим спаном
        gap_text = raw_script[prev_end:s_char].strip()
        if gap_text:
            out_chunks.append(gap_text)
        prev_end = e_char

        leading_comments, stmt_body = _split_leading_sql_comments(chunk)
        stmt = None
        if stmt_body:
            try:
                stmt = sqlglot.parse_one(stmt_body.rstrip(";").strip(), read=dialect)
            except Exception:
                stmt = None

        if isinstance(stmt, exp.Create):
            t_name = get_full_table_name(stmt.this)
            is_calc = stmt.expression is not None and (
                isinstance(stmt.expression, exp.Query) or stmt.expression.find(exp.Select)
            )
            if not is_calc and t_name in modified_map:
                if leading_comments:
                    out_chunks.append(leading_comments)
                if t_name not in emitted_tables:
                    built = _build_modified_table_sql(t_name)
                    if built:
                        out_chunks.append(built)
                    emitted_tables.add(t_name)
                continue

            if is_calc and not inserted_unseen_before_calc:
                # Перед первой вычисляемой витриной вставляем новые стейджи, которых ещё не было в скрипте
                for m_name in modified_map:
                    if m_name not in emitted_tables:
                        built = _build_modified_table_sql(m_name)
                        if built:
                            out_chunks.append(built)
                        emitted_tables.add(m_name)
                inserted_unseen_before_calc = True

            out_chunks.append(chunk if chunk.rstrip().endswith(";") else chunk.rstrip() + ";")

        elif isinstance(stmt, exp.Insert):
            t_name = get_full_table_name(stmt.this)
            if t_name in modified_map:
                if leading_comments:
                    out_chunks.append(leading_comments)
                if t_name not in emitted_tables:
                    built = _build_modified_table_sql(t_name)
                    if built:
                        out_chunks.append(built)
                    emitted_tables.add(t_name)
                continue
            out_chunks.append(chunk if chunk.rstrip().endswith(";") else chunk.rstrip() + ";")

        else:
            if not inserted_unseen_before_calc:
                for m_name in modified_map:
                    if m_name not in emitted_tables:
                        built = _build_modified_table_sql(m_name)
                        if built:
                            out_chunks.append(built)
                        emitted_tables.add(m_name)
                inserted_unseen_before_calc = True
            out_chunks.append(chunk if chunk.rstrip().endswith(";") else chunk.rstrip() + ";")

    # Если в скрипте не было расчётных запросов, дописываем оставшиеся таблицы
    for m_name in modified_map:
        if m_name not in emitted_tables:
            built = _build_modified_table_sql(m_name)
            if built:
                out_chunks.append(built)
            emitted_tables.add(m_name)

    # 2. Сохраняем хвостовые комментарии в конце скрипта (после последней ';')
    trailing_tail = raw_script[prev_end:].strip()
    if trailing_tail:
        out_chunks.append(trailing_tail)

    return "\n\n".join(out_chunks)