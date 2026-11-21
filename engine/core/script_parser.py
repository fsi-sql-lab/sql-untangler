# Файл: engine/core/script_parser.py
# -*- coding: utf-8 -*-
"""
Парсер многоблочных SQL-скриптов (engine/core/script_parser.py):
- Разбивает скрипт на блоки с точными координатами строк и символов (пропуская ведущие комментарии).
- Поддерживает таблицы со схемами и каталогами (catalog.schema.table), CREATE TABLE ... AS,
  SELECT ... INTO <table_name> (T-SQL / Postgres), DROP TABLE и голые запросы.
- Выдаёт нейтральную диагностику синтаксических ошибок с точной строкой и позицией в редакторе.
- Явно помечает неподдерживаемые команды модификации (UPDATE, DELETE, ALTER и др.) в оглавлении.
"""

import re
from typing import Any, Dict, List, Tuple
import sqlglot
from sqlglot import exp


MAX_INSERTS_PER_TABLE = 100


def get_full_table_name(tbl_expr: exp.Expression) -> str:
    if isinstance(tbl_expr, exp.Schema):
        tbl_expr = tbl_expr.this
    if isinstance(tbl_expr, exp.Table):
        cat_part = f"{tbl_expr.catalog.lower()}." if getattr(tbl_expr, "catalog", None) else ""
        db_part = f"{tbl_expr.db.lower()}." if tbl_expr.db else ""
        clean_name = tbl_expr.name.lower().split("@")[0]
        return f"{cat_part}{db_part}{clean_name}"
    return tbl_expr.name.lower().split("@")[0] if hasattr(tbl_expr, "name") else ""


def _advance_past_leading_ws_and_comments(raw_sql: str, pos: int, end_limit: int) -> int:
    """Сдвигает начальный индекс блока мимо ведущих пробелов и комментариев до первого ключевого слова SQL."""
    i = pos
    while i < end_limit:
        while i < end_limit and raw_sql[i].isspace():
            i += 1
        if i + 1 < end_limit and raw_sql[i] == "-" and raw_sql[i + 1] == "-":
            i += 2
            while i < end_limit and raw_sql[i] != "\n":
                i += 1
            continue
        if i + 1 < end_limit and raw_sql[i] == "/" and raw_sql[i + 1] == "*":
            i += 2
            while i + 1 < end_limit and not (raw_sql[i] == "*" and raw_sql[i + 1] == "/"):
                i += 1
            i = min(end_limit, i + 2)
            continue
        break
    return i


def split_sql_with_spans(raw_sql: str) -> List[Tuple[int, int, str]]:
    spans: List[Tuple[int, int, str]] = []
    n = len(raw_sql)
    start = 0
    i = 0
    in_single = False
    in_double = False
    in_line_comment = False
    in_block_comment = False

    while i < n:
        ch = raw_sql[i]
        nxt = raw_sql[i + 1] if i + 1 < n else ""

        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
            i += 1
            continue

        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                i += 2
            else:
                i += 1
            continue

        if in_single:
            if ch == "'" and nxt == "'":
                i += 2
                continue
            if ch == "'":
                in_single = False
            i += 1
            continue

        if in_double:
            if ch == '"' and nxt == '"':
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue

        if ch == "-" and nxt == "-":
            in_line_comment = True
            i += 2
            continue

        if ch == "/" and nxt == "*":
            in_block_comment = True
            i += 2
            continue

        if ch == "'":
            in_single = True
            i += 1
            continue

        if ch == '"':
            in_double = True
            i += 1
            continue

        if ch == ";":
            chunk = raw_sql[start : i + 1].strip()
            if _has_executable_sql(chunk):
                s_pos = _advance_past_leading_ws_and_comments(raw_sql, start, i + 1)
                spans.append((s_pos, i + 1, raw_sql[s_pos : i + 1]))
            start = i + 1

        i += 1

    tail = raw_sql[start:].strip()
    if _has_executable_sql(tail):
        s_pos = _advance_past_leading_ws_and_comments(raw_sql, start, n)
        spans.append((s_pos, n, raw_sql[s_pos:n]))

    return spans


def _has_executable_sql(chunk: str) -> bool:
    no_block = re.sub(r"/\*[\s\S]*?\*/", "", chunk)
    no_line = re.sub(r"--[^\n]*", "", no_block)
    return bool(no_line.strip(" ;\t\r\n"))


def _diagnose_syntax_error(clean_sql: str, block_line_start: int, err: Exception) -> Dict[str, Any]:
    """
    Формирует нейтральную и точную подсказку по синтаксической ошибке SQL
    с указанием номера строки в редакторе и фрагмента кода.
    """
    err_str = str(err)
    if isinstance(err, ValueError):
        return {
            "error_line": block_line_start,
            "error_col": 1,
            "hint": f"⛔ {err_str}",
            "raw_error": err_str,
        }
    rel_line = 1
    col_num = 1

    m_line = re.search(r"Line\s+(\d+)", err_str, re.IGNORECASE)
    m_col = re.search(r"Col(?:umn)?\s+(\d+)", err_str, re.IGNORECASE)
    if m_line:
        rel_line = max(1, int(m_line.group(1)))
    if m_col:
        col_num = max(1, int(m_col.group(1)))

    global_line = block_line_start + rel_line - 1
    lines = clean_sql.splitlines()
    curr_line_txt = lines[rel_line - 1].strip() if 0 <= rel_line - 1 < len(lines) else ""

    open_parens = clean_sql.count("(")
    close_parens = clean_sql.count(")")

    if re.match(r"^(SETTINGS|FORMAT|INTO\s+OUTFILE|OPTION\s*\(|MODEL\b)", curr_line_txt, flags=re.IGNORECASE):
        unsup_hint = (
            f"🚫 Не поддерживается в SQLUntangler: диалектная секция «{curr_line_txt[:50]}» "
            f"(стр. {global_line}) не поддерживается парсером AST. Закомментируйте эту строку для построения графа."
        )
        return {
            "error_line": global_line,
            "error_col": col_num,
            "hint": unsup_hint,
            "raw_error": err_str.splitlines()[0] if err_str else "Unsupported syntax",
        }
    if open_parens > close_parens:
        hint = (
            f"⚠️ Нарушен баланс скобок (открыто «(»: {open_parens}, закрыто «)»: {close_parens}). "
            f"Проверьте район строки {global_line}: «{curr_line_txt[:45]}»"
        )
    elif close_parens > open_parens:
        hint = (
            f"⚠️ Лишняя закрывающая скобка «)» (открыто: {open_parens}, закрыто: {close_parens}). "
            f"Проверьте строку {global_line}: «{curr_line_txt[:45]}»"
        )
    else:
        hint = (
            f"⚠️ Проверьте синтаксис SQL в районе строки {global_line} (столбец {col_num}): "
            f"«{curr_line_txt[:50]}» (или конец предыдущей строки)."
        )

    return {
        "error_line": global_line,
        "error_col": col_num,
        "hint": hint,
        "raw_error": err_str.splitlines()[0] if err_str else "Syntax error",
    }


def _validate_strict_dialect_syntax(ast: exp.Expression, clean_sql: str, dialect: str) -> None:
    """
    Строгая валидация диалекта после всеядного парсера sqlglot:
    гарантирует, что чужеродный синтаксис (например schm.tab@dbl в Postgres,
    CONNECT BY в Postgres/ClickHouse или PREWHERE/FINAL вне ClickHouse)
    не проглатывается и не стирается молча, а вызывает честную ошибку синтаксиса!
    """
    d_low = (dialect or "postgres").lower()

    for tbl in ast.find_all(exp.Table):
        al_node = tbl.args.get("alias")
        if al_node is not None and (
            isinstance(al_node.this, exp.Parameter) or any(isinstance(x, exp.Parameter) for x in al_node.walk())
        ):
            param_s = al_node.sql(d_low)
            raise ValueError(
                f"Конструкция «@{param_s.lstrip('@')}» у имени таблицы не поддерживается в диалекте «{d_low}» "
                f"(синтаксис @dblink допустим только в диалекте Oracle)."
            )
        if d_low != "oracle" and "@" in (tbl.name or ""):
            raise ValueError(
                f"Синтаксис DBLink «{tbl.name}» не поддерживается в диалекте «{d_low}» (выберите диалект Oracle)."
            )

    for sel in ast.find_all(exp.Select):
        dist_node = sel.args.get("distinct")
        if dist_node and dist_node.args.get("on") and d_low not in ("postgres", "duckdb", "clickhouse"):
            raise ValueError(
                f"Конструкция DISTINCT ON (...) поддерживается только в диалектах PostgreSQL, DuckDB и ClickHouse "
                f"(текущий входной диалект: «{d_low}»). Для перевода запроса из Postgres выберите PostgreSQL в верхней шапке, "
                f"а целевой диалект переключите на вкладке «3. Diff и Финал -> Финальный скрипт»."
            )
        if d_low not in ("oracle", "snowflake") and sel.args.get("connect"):
            raise ValueError(
                f"Иерархическая конструкция START WITH / CONNECT BY не поддерживается в диалекте «{d_low}»."
            )
        if d_low != "clickhouse" and sel.args.get("prewhere"):
            raise ValueError(
                f"Секция PREWHERE поддерживается только в диалекте ClickHouse (текущий диалект: «{d_low}»)."
            )
        grp = sel.args.get("group")
        if d_low != "clickhouse" and grp and grp.args.get("totals"):
            raise ValueError(
                f"Конструкция GROUP BY ... WITH TOTALS поддерживается только в диалекте ClickHouse."
            )

    if d_low != "clickhouse" and list(ast.find_all(exp.Final)):
        raise ValueError(
            f"Модификатор таблицы FINAL поддерживается только в диалекте ClickHouse (текущий диалект: «{d_low}»)."
        )


def parse_script_to_workspace(raw_sql: str, dialect: str = "postgres") -> Dict[str, Any]:
    spans = split_sql_with_spans(raw_sql)
    outline: List[Dict[str, Any]] = []
    staging_ddl: Dict[str, str] = {}
    staging_inserts: Dict[str, List[str]] = {}
    queries: Dict[str, str] = {}
    create_counts: Dict[str, int] = {}
    insert_counts: Dict[str, int] = {}
    insert_limit_exceeded: Dict[str, int] = {}

    bare_query_seq = 0

    for idx, (s_char, e_char, chunk) in enumerate(spans):
        line_start = raw_sql.count("\n", 0, s_char) + 1
        line_end = raw_sql.count("\n", 0, e_char) + 1
        clean_sql = chunk.rstrip(";").strip()

        try:
            ast = sqlglot.parse_one(clean_sql, read=dialect)
            _validate_strict_dialect_syntax(ast, clean_sql, dialect)
        except Exception as ex:
            diag = _diagnose_syntax_error(clean_sql, line_start, ex)
            outline.append({
                "idx": idx,
                "kind": "error",
                "title": f"⛔ Ошибка синтаксиса (стр. {diag['error_line']})",
                "badge": f"Стр. {diag['error_line']}:{diag['error_col']}",
                "subtitle": diag["hint"],
                "error_line": diag["error_line"],
                "error_col": diag["error_col"],
                "error_detail": f"{diag['hint']}\nParser: {diag['raw_error']}",
                "table_name": None,
                "start_char": s_char,
                "end_char": e_char,
                "line_start": line_start,
                "line_end": line_end,
            })
            continue

        if isinstance(ast, exp.Create):
            if isinstance(ast.this, exp.Schema):
                t_name = get_full_table_name(ast.this)
                cols_cnt = len(ast.this.expressions)
                staging_ddl[t_name] = clean_sql
                create_counts[t_name] = create_counts.get(t_name, 0) + 1
                outline.append({
                    "idx": idx,
                    "kind": "ddl",
                    "title": f"Таблица: {t_name}",
                    "badge": "CREATE DDL",
                    "subtitle": f"Стейджинг / Источник (колонок: {cols_cnt}, стр. {line_start}–{line_end})",
                    "table_name": t_name,
                    "is_create": True,
                    "start_char": s_char,
                    "end_char": e_char,
                    "line_start": line_start,
                    "line_end": line_end,
                })
            else:
                t_name = get_full_table_name(ast.this)
                q_expr = ast.expression
                if isinstance(q_expr, exp.Subquery):
                    q_expr = q_expr.this
                if q_expr is not None:
                    queries[t_name] = q_expr.sql(dialect, pretty=True)
                create_counts[t_name] = create_counts.get(t_name, 0) + 1
                ctes = [c.alias_or_name.lower() for c in ast.find_all(exp.CTE)]
                cte_note = f", CTE: {len(ctes)}" if ctes else ""
                outline.append({
                    "idx": idx,
                    "kind": "mart",
                    "title": f"Витрина: {t_name}",
                    "badge": f"CTAS{cte_note}",
                    "subtitle": f"Расчётная таблица (стр. {line_start}–{line_end})",
                    "table_name": t_name,
                    "is_create": True,
                    "start_char": s_char,
                    "end_char": e_char,
                    "line_start": line_start,
                    "line_end": line_end,
                })

        elif isinstance(ast, exp.Insert):
            t_name = get_full_table_name(ast.this)
            val_node = ast.expression
            rows_cnt = len(val_node.expressions) if isinstance(val_node, exp.Values) else 1
            prev_cnt = insert_counts.get(t_name, 0)
            insert_counts[t_name] = prev_cnt + 1

            if prev_cnt < MAX_INSERTS_PER_TABLE:
                staging_inserts.setdefault(t_name, []).append(clean_sql)
                outline.append({
                    "idx": idx,
                    "kind": "insert",
                    "title": f"Вставка в: {t_name}",
                    "badge": f"+{rows_cnt} стр.",
                    "subtitle": f"Вставка данных (строк: {rows_cnt}, стр. {line_start}–{line_end})",
                    "table_name": t_name,
                    "start_char": s_char,
                    "end_char": e_char,
                    "line_start": line_start,
                    "line_end": line_end,
                })
            else:
                insert_limit_exceeded[t_name] = insert_limit_exceeded.get(t_name, 0) + 1
                outline.append({
                    "idx": idx,
                    "kind": "insert",
                    "title": f"Вставка в: {t_name} (пропущено)",
                    "badge": f"⚠️ Лимит {MAX_INSERTS_PER_TABLE}",
                    "subtitle": (
                        f"⚠️ Превышен лимит {MAX_INSERTS_PER_TABLE} INSERT на таблицу '{t_name}' "
                        f"— оператор #{prev_cnt + 1} пропущен в песочнице (стр. {line_start}–{line_end})"
                    ),
                    "table_name": t_name,
                    "limit_skipped": True,
                    "start_char": s_char,
                    "end_char": e_char,
                    "line_start": line_start,
                    "line_end": line_end,
                })

        elif isinstance(ast, exp.Drop):
            dropped_t = get_full_table_name(ast.this) if ast.this else ""
            outline.append({
                "idx": idx,
                "kind": "ddl",
                "title": f"Очистка: {dropped_t or 'DROP'}",
                "badge": "DROP TABLE",
                "subtitle": f"Удаление таблицы перед пересозданием (стр. {line_start}–{line_end})",
                "table_name": dropped_t or None,
                "start_char": s_char,
                "end_char": e_char,
                "line_start": line_start,
                "line_end": line_end,
            })

        elif isinstance(ast, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
            # Проверяем конструкцию SELECT ... INTO <table_name> (T-SQL / PostgreSQL)
            into_node = ast.args.get("into")
            if into_node is None and isinstance(ast, exp.Union):
                first_s = ast.find(exp.Select)
                if first_s is not None:
                    into_node = first_s.args.get("into")

            if isinstance(into_node, exp.Into) and into_node.this is not None:
                t_name = get_full_table_name(into_node.this).lstrip("#")
                ast_clean = ast.copy()
                ast_clean.set("into", None)
                for s_sub in ast_clean.find_all(exp.Select):
                    if s_sub.args.get("into"):
                        s_sub.set("into", None)
                queries[t_name] = ast_clean.sql(dialect, pretty=True)
                create_counts[t_name] = create_counts.get(t_name, 0) + 1
                ctes = [c.alias_or_name.lower() for c in ast_clean.find_all(exp.CTE)]
                cte_note = f", CTE: {len(ctes)}" if ctes else ""
                outline.append({
                    "idx": idx,
                    "kind": "mart",
                    "title": f"Витрина: {t_name}",
                    "badge": f"SELECT INTO{cte_note}",
                    "subtitle": f"Расчётная таблица SELECT INTO (стр. {line_start}–{line_end})",
                    "table_name": t_name,
                    "is_create": True,
                    "start_char": s_char,
                    "end_char": e_char,
                    "line_start": line_start,
                    "line_end": line_end,
                })
            else:
                bare_query_seq += 1
                t_name = "result_query" if bare_query_seq == 1 else f"result_query_{bare_query_seq}"
                queries[t_name] = ast.sql(dialect, pretty=True)
                ctes = [c.alias_or_name.lower() for c in ast.find_all(exp.CTE)]
                cte_note = f"WITH ({len(ctes)} CTE)" if ctes else "SELECT"
                outline.append({
                    "idx": idx,
                    "kind": "mart",
                    "title": f"Запрос: {t_name}",
                    "badge": cte_note,
                    "subtitle": f"Голый запрос без CREATE TABLE (стр. {line_start}–{line_end})",
                    "table_name": t_name,
                    "start_char": s_char,
                    "end_char": e_char,
                    "line_start": line_start,
                    "line_end": line_end,
                })

        else:
            stmt_type = ast.key.upper() if getattr(ast, "key", None) else "SQL"
            msg = (
                f"Команда {stmt_type} не поддерживается в SQLUntangler "
                f"(инструмент работает только с SELECT / WITH, CREATE TABLE и INSERT INTO)."
            )
            outline.append({
                "idx": idx,
                "kind": "error",
                "title": f"Блок #{idx + 1}: {stmt_type} (не поддерживается)",
                "badge": "🚫 НЕ ПОДДЕРЖИВАЕТСЯ",
                "subtitle": msg,
                "error_line": line_start,
                "error_col": 1,
                "error_detail": msg,
                "table_name": None,
                "start_char": s_char,
                "end_char": e_char,
                "line_start": line_start,
                "line_end": line_end,
            })

    for item in outline:
        t_n = item.get("table_name")
        if item.get("is_create") and t_n and create_counts.get(t_n, 0) > 1:
            cnt = create_counts[t_n]
            item["duplicate_create_count"] = cnt
            item["subtitle"] = f"⚠️ Дубликат CREATE ({cnt} раза в скрипте)! " + item["subtitle"]

    return {
        "outline": outline,
        "staging_ddl": staging_ddl,
        "staging_inserts": staging_inserts,
        "queries": queries,
        "insert_limit_exceeded": insert_limit_exceeded,
    }