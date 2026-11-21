# Файл: engine/core/dialect_adapter.py
# -*- coding: utf-8 -*-
"""
Адаптер семантики СУБД для песочницы DuckDB (Post-Mortem AST Diagnostics):
1) НЕ блокирует запросы заранее — отдаёт максимум возможностей связке sqlglot + DuckDB
   (нативно работают SAMPLE, PIVOT/UNPIVOT, GROUPING SETS/ROLLUP/CUBE, QUALIFY, JSONB и др.).
2) Выполняет на копии AST только математически эквивалентные и безопасные адаптации:
   - PostgreSQL ('postgres'): литералы массивов в фигурных скобках '{a,b,c}'::varchar[] -> ARRAY['a','b','c']::varchar[],
     а также голое определение колонки 'x array' в CREATE TABLE -> 'x TEXT[]'.
   - ClickHouse: перенос условия из PREWHERE в WHERE (через AND), count() -> COUNT(*), -If комбинаторы.
   - Oracle: пустая строка '' как NULL, FROM dual (без CONNECT BY), SYSDATE, NVL2.
   - MS SQL ('tsql'), ClickHouse ('clickhouse'), MySQL ('mysql'):
     порядок NULL в ORDER BY по умолчанию (ASC -> NULLS FIRST, DESC -> NULLS LAST).
   - PostgreSQL ('postgres') и MS SQL ('tsql'): целочисленное деление 5 / 2 -> 2.
   - PostgreSQL ('postgres'): табличная функция FROM generate_series(...) без обёртки UNNEST.
   - Очистка не влияющих на данные блокировок и хинтов (FOR UPDATE / FOR SHARE, табличные хинты WITH NOLOCK).
3) Пост-диагностика (diagnose_duckdb_execution_error):
   если sqlglot или DuckDB упал на специфичной для СУБД конструкции или функции, которой нет в DuckDB,
   возвращает понятный статус SandboxUnsupportedError.
"""

import re
from typing import List, Optional, Tuple, Union
import sqlglot
from sqlglot import exp
from sqlglot.errors import UnsupportedError


class SandboxUnsupportedError(Exception):
    """Исключение для конструкций, которые валидны в исходной СУБД, но не смогли выполниться в локальном DuckDB."""


def _is_integer_expr(node: exp.Expression) -> bool:
    if isinstance(node, exp.Paren):
        return _is_integer_expr(node.this)
    if isinstance(node, exp.Neg):
        return _is_integer_expr(node.this)
    if isinstance(node, exp.Literal) and node.is_number:
        val_s = str(node.this).strip()
        return "." not in val_s and "e" not in val_s.lower()
    if isinstance(node, exp.Cast) and node.to:
        type_s = node.to.sql().upper()
        return any(t in type_s for t in ("INT", "BIGINT", "SMALLINT", "TINYINT", "SERIAL"))
    return False


def _parse_pg_brace_array_items(inner_str: str, is_numeric_elem: bool = False) -> List[exp.Expression]:
    s = inner_str.strip()
    if not s:
        return []

    tokens: List[Tuple[str, bool]] = []
    cur: List[str] = []
    in_quotes = False
    was_quoted = False
    i = 0
    n = len(s)

    while i < n:
        ch = s[i]
        if in_quotes:
            if ch == "\\" and i + 1 < n:
                cur.append(s[i + 1])
                i += 2
                continue
            if ch == '"':
                if i + 1 < n and s[i + 1] == '"':
                    cur.append('"')
                    i += 2
                    continue
                in_quotes = False
                i += 1
                continue
            cur.append(ch)
            i += 1
            continue

        if ch == '"':
            in_quotes = True
            was_quoted = True
            i += 1
            continue
        if ch == ",":
            tokens.append(("".join(cur), was_quoted))
            cur = []
            was_quoted = False
            i += 1
            continue
        cur.append(ch)
        i += 1

    tokens.append(("".join(cur), was_quoted))

    exprs: List[exp.Expression] = []
    for raw_tok, quoted in tokens:
        tok = raw_tok if quoted else raw_tok.strip()
        if not quoted and tok.upper() == "NULL":
            exprs.append(exp.Null())
        elif is_numeric_elem and not quoted:
            try:
                float(tok)
                exprs.append(exp.Literal.number(tok))
            except ValueError:
                exprs.append(exp.Literal.string(tok))
        else:
            exprs.append(exp.Literal.string(tok))
    return exprs


def _adapt_postgres_arrays(ast: exp.Expression, dialect: str) -> exp.Expression:
    for dt in list(ast.find_all(exp.DataType)):
        if dt.this in (exp.DataType.Type.ARRAY, exp.DataType.Type.LIST) and not dt.expressions:
            dt.set("expressions", [exp.DataType.build("TEXT")])

    if dialect not in ("postgres", "duckdb"):
        return ast

    for cast_node in list(ast.find_all((exp.Cast, exp.TryCast))):
        to_type = cast_node.to
        if not isinstance(to_type, exp.DataType):
            continue
        if to_type.this not in (exp.DataType.Type.ARRAY, exp.DataType.Type.LIST):
            continue

        lit = cast_node.this
        while isinstance(lit, exp.Paren) and lit.this is not None:
            lit = lit.this

        if isinstance(lit, exp.Literal) and lit.is_string:
            raw_s = str(lit.this or "").strip()
            if raw_s.startswith("{") and raw_s.endswith("}"):
                elem_sql = to_type.sql().upper()
                is_num = any(
                    k in elem_sql
                    for k in ("INT", "DEC", "NUM", "FLOAT", "DOUBLE", "REAL", "BIGINT", "SMALLINT")
                )
                items = _parse_pg_brace_array_items(raw_s[1:-1], is_numeric_elem=is_num)
                cast_node.set("this", exp.Array(expressions=items))

    return ast


def collect_dialect_specific_features(ast: Optional[exp.Expression], dialect: str) -> List[str]:
    if ast is None:
        return []
    reasons: List[str] = []

    if list(ast.find_all(exp.Final)):
        reasons.append("ClickHouse FINAL")

    params = [p.sql(dialect) for p in ast.find_all((exp.Parameter, exp.Placeholder))]
    if params:
        reasons.append(f"Внешние bind-параметры ({', '.join(params[:3])})")

    for sel in ast.find_all(exp.Select):
        if sel.args.get("connect"):
            reasons.append("START WITH / CONNECT BY")
        if sel.args.get("laterals"):
            reasons.append("ARRAY JOIN / LATERAL VIEW")
        if sel.args.get("sample") or list(sel.find_all(exp.TableSample)):
            reasons.append("SAMPLE / TABLESAMPLE")
        if sel.args.get("settings"):
            reasons.append("SETTINGS")
        grp = sel.args.get("group")
        if grp and grp.args.get("totals"):
            reasons.append("GROUP BY ... WITH TOTALS")
        if not sel.expressions:
            reasons.append(
                "SELECT без списка выбираемых полей (укажите поля после SELECT / DISTINCT ON (...), например: select distinct on (a) a, b ...)"
            )

    for tbl in ast.find_all(exp.Table):
        if tbl.args.get("pivots"):
            reasons.append("PIVOT / UNPIVOT")
        if tbl.args.get("when") or tbl.args.get("version"):
            reasons.append("Time Travel (AT / BEFORE / VERSIONS)")
        t_sql = tbl.sql(dialect)
        if "@" in t_sql:
            reasons.append(f"DBLink ({t_sql})")

    uniq: List[str] = []
    for r in reasons:
        if r not in uniq:
            uniq.append(r)
    return uniq


def collect_untranslatable_features(
    ast: Optional[exp.Expression], source_dialect: str, target_dialect: str
) -> List[str]:
    """
    Возвращает список конструкций исходного диалекта, которые не имеют точного
    автоматического эквивалента в целевом диалекте при транспиляции (Вкладка 3).
    """
    if ast is None:
        return []
    src_d = (source_dialect or "postgres").lower()
    tgt_d = (target_dialect or src_d).lower()
    if src_d == tgt_d:
        return []

    reasons: List[str] = []

    if tgt_d != "clickhouse" and list(ast.find_all(exp.Final)):
        reasons.append("ClickHouse FINAL")

    for sel in ast.find_all(exp.Select):
        if tgt_d not in ("oracle", "snowflake") and sel.args.get("connect"):
            reasons.append("START WITH / CONNECT BY (требуется WITH RECURSIVE)")
        if tgt_d != "clickhouse" and sel.args.get("settings"):
            reasons.append("ClickHouse SETTINGS")
        grp = sel.args.get("group")
        if tgt_d != "clickhouse" and grp and grp.args.get("totals"):
            reasons.append("GROUP BY ... WITH TOTALS")
        if src_d in ("clickhouse", "spark") and tgt_d not in ("clickhouse", "spark") and sel.args.get("laterals"):
            reasons.append("ARRAY JOIN / LATERAL VIEW")

    for tbl in ast.find_all(exp.Table):
        if tgt_d != "oracle":
            t_sql = tbl.sql(src_d)
            al_node = tbl.args.get("alias")
            has_param_dblink = al_node is not None and (
                isinstance(al_node.this, exp.Parameter)
                or any(isinstance(x, exp.Parameter) for x in al_node.walk())
            )
            if "@" in t_sql or has_param_dblink:
                reasons.append(f"Oracle DBLink ({t_sql})")
        if tbl.args.get("when") or tbl.args.get("version"):
            reasons.append("Time Travel (AT / BEFORE / VERSIONS)")
        if tgt_d in ("postgres", "clickhouse") and tbl.args.get("pivots"):
            reasons.append("PIVOT / UNPIVOT")

    uniq: List[str] = []
    for r in reasons:
        if r not in uniq:
            uniq.append(r)
    return uniq

def diagnose_duckdb_execution_error(
    err: Exception, ast: Optional[exp.Expression], dialect: str
) -> Optional[SandboxUnsupportedError]:
    if isinstance(err, SandboxUnsupportedError):
        return err

    d_upper = (dialect or "postgres").upper()
    features = collect_dialect_specific_features(ast, dialect)
    if features:
        joined = ", ".join(features)
        return SandboxUnsupportedError(
            f"🚫 Не поддерживается песочницей DuckDB (доступен граф и рефакторинг): "
            f"конструкция [{joined}] специфична для СУБД {d_upper} и не исполняется в локальной песочнице."
        )

    err_str = str(err)
    err_low = err_str.lower()

    if isinstance(err, UnsupportedError) or "unsupported expression type" in err_low:
        return SandboxUnsupportedError(
            f"🚫 Не поддерживается песочницей DuckDB (доступен граф и рефакторинг): "
            f"синтаксис СУБД {d_upper} не транспилируется в локальную песочницу ({err_str})."
        )

    unsupported_duck_patterns = (
        "scalar function with name",
        "table function with name",
        "macro function with name",
        "aggregate function with name",
        "type with name",
        "not implemented error",
        "not supported in duckdb",
    )
    if any(pat in err_low for pat in unsupported_duck_patterns):
        first_line = err_str.splitlines()[0] if err_str else err_str
        return SandboxUnsupportedError(
            f"🚫 Не поддерживается песочницей DuckDB (доступен граф и рефакторинг): "
            f"функция или тип СУБД {d_upper} отсутствует в локальной песочнице ({first_line})."
        )

    return None


def _strip_non_data_locks_and_hints(ast: exp.Expression) -> exp.Expression:
    for sel in ast.find_all(exp.Select):
        if sel.args.get("locks"):
            sel.set("locks", None)
        if sel.args.get("hints"):
            sel.set("hints", None)

    for tbl in ast.find_all(exp.Table):
        if tbl.args.get("hints"):
            tbl.set("hints", None)

    return ast


def _adapt_oracle_ast(ast: exp.Expression) -> exp.Expression:
    for sel in ast.find_all(exp.Select):
        from_c = sel.args.get("from_") or sel.args.get("from")
        if (
            from_c
            and isinstance(from_c.this, exp.Table)
            and (from_c.this.name or "").lower() == "dual"
            and not sel.args.get("joins")
            and not sel.args.get("connect")
        ):
            sel.set("from_", None)
            sel.set("from", None)

    for col in list(ast.find_all(exp.Column)):
        if not col.table and (col.name or "").lower() == "sysdate":
            col.replace(exp.CurrentTimestamp())

    for lit in list(ast.find_all(exp.Literal)):
        if lit.is_string and lit.this == "":
            if isinstance(lit.parent, (exp.Like, exp.ILike)):
                continue
            parent = lit.parent
            if isinstance(parent, exp.EQ):
                other = parent.right if parent.left is lit else parent.left
                parent.replace(exp.Is(this=other.copy(), expression=exp.Null()))
            elif isinstance(parent, exp.NEQ):
                other = parent.right if parent.left is lit else parent.left
                parent.replace(exp.Not(this=exp.Is(this=other.copy(), expression=exp.Null())))
            else:
                lit.replace(exp.Null())

    for fn in list(ast.find_all(exp.Anonymous)):
        if (fn.name or "").upper() == "NVL2" and len(fn.expressions) == 3:
            a_expr, b_expr, c_expr = [e.copy() for e in fn.expressions]
            cond = exp.Not(this=exp.Is(this=a_expr, expression=exp.Null()))
            case_node = exp.Case(ifs=[exp.If(this=cond, true=b_expr)], default=c_expr)
            fn.replace(case_node)

    return ast


def _adapt_table_valued_generate_series(ast: exp.Expression) -> exp.Expression:
    for gs in list(ast.find_all(exp.GenerateSeries)):
        if isinstance(gs.parent, (exp.Table, exp.From, exp.Join)):
            args: List[exp.Expression] = []
            if gs.args.get("start") is not None:
                args.append(gs.args["start"].copy())
            if gs.args.get("end") is not None:
                args.append(gs.args["end"].copy())
            if gs.args.get("step") is not None:
                args.append(gs.args["step"].copy())
            if not args and gs.expressions:
                args = [e.copy() for e in gs.expressions]
            gs.replace(exp.Anonymous(this="generate_series", expressions=args))
    return ast


def _adapt_null_ordering(ast: exp.Expression, dialect: str, raw_sql_hint: str = "") -> exp.Expression:
    if dialect not in ("tsql", "clickhouse", "mysql"):
        return ast

    raw_upper = raw_sql_hint.upper()
    if "NULLS FIRST" in raw_upper or "NULLS LAST" in raw_upper:
        return ast

    for ord_node in ast.find_all(exp.Ordered):
        is_desc = bool(ord_node.args.get("desc"))
        ord_node.set("nulls_first", not is_desc)

    return ast


def _adapt_integer_division(ast: exp.Expression, dialect: str) -> exp.Expression:
    if dialect not in ("postgres", "tsql"):
        return ast

    for div_node in list(ast.find_all(exp.Div)):
        left, right = div_node.left, div_node.right
        if left is not None and right is not None and _is_integer_expr(left) and _is_integer_expr(right):
            trunc_call = exp.Anonymous(this="trunc", expressions=[div_node.copy()])
            cast_int = exp.Cast(this=trunc_call, to=exp.DataType.build("BIGINT"))
            div_node.replace(cast_int)

    return ast


def _adapt_clickhouse_ast(ast: exp.Expression) -> exp.Expression:
    for sel in ast.find_all(exp.Select):
        pre_c = sel.args.get("prewhere")
        if pre_c and pre_c.this is not None:
            where_c = sel.args.get("where")
            if where_c and where_c.this is not None:
                combined = exp.and_(pre_c.this.copy(), where_c.this.copy())
                sel.set("where", exp.Where(this=combined))
            else:
                sel.set("where", exp.Where(this=pre_c.this.copy()))
            sel.set("prewhere", None)

    for cnt_node in list(ast.find_all(exp.Count)):
        if cnt_node.this is None and not cnt_node.expressions:
            cnt_node.set("this", exp.Star())

    for fn in list(ast.find_all(exp.Anonymous)):
        fn_name = (fn.name or "").lower()
        args = list(fn.expressions or [])
        if fn_name == "countif" and len(args) == 1:
            cond = args[0].copy()
            case_e = exp.Case(ifs=[exp.If(this=cond, true=exp.Literal.number(1))])
            fn.replace(exp.Count(this=case_e))
        elif fn_name in ("sumif", "avgif", "minif", "maxif") and len(args) == 2:
            val_e, cond_e = args[0].copy(), args[1].copy()
            case_e = exp.Case(ifs=[exp.If(this=cond_e, true=val_e)])
            agg_cls = {
                "sumif": exp.Sum,
                "avgif": exp.Avg,
                "minif": exp.Min,
                "maxif": exp.Max,
            }[fn_name]
            agg_node = agg_cls(this=case_e)
            if fn_name == "sumif":
                fn.replace(exp.Coalesce(this=agg_node, expressions=[exp.Literal.number(0)]))
            else:
                fn.replace(agg_node)
        elif fn_name == "empty" and len(args) == 1:
            arg = args[0].copy()
            fn.replace(
                exp.Paren(
                    this=exp.or_(
                        exp.Is(this=arg.copy(), expression=exp.Null()),
                        exp.EQ(this=arg.copy(), expression=exp.Literal.string("")),
                    )
                )
            )
        elif fn_name == "notempty" and len(args) == 1:
            arg = args[0].copy()
            fn.replace(
                exp.Paren(
                    this=exp.and_(
                        exp.Not(this=exp.Is(this=arg.copy(), expression=exp.Null())),
                        exp.NEQ(this=arg.copy(), expression=exp.Literal.string("")),
                    )
                )
            )

    for node in list(ast.walk()):
        cls_name = node.__class__.__name__.lower()
        fn_key = (node.name or "").lower() if cls_name == "combinedaggfunc" else cls_name
        if fn_key == "countif":
            cond_src = node.this if node.this is not None else (node.expressions[0] if node.expressions else None)
            if cond_src is not None:
                case_e = exp.Case(ifs=[exp.If(this=cond_src.copy(), true=exp.Literal.number(1))])
                node.replace(exp.Count(this=case_e))
        elif fn_key in ("sumif", "avgif", "minif", "maxif"):
            if node.this is not None and node.expression is not None:
                val_e, cond_e = node.this.copy(), node.expression.copy()
            elif len(node.expressions or []) == 2:
                val_e, cond_e = node.expressions[0].copy(), node.expressions[1].copy()
            else:
                continue
            case_e = exp.Case(ifs=[exp.If(this=cond_e, true=val_e)])
            agg_cls = {"sumif": exp.Sum, "avgif": exp.Avg, "minif": exp.Min, "maxif": exp.Max}[fn_key]
            agg_node = agg_cls(this=case_e)
            if fn_key == "sumif":
                node.replace(exp.Coalesce(this=agg_node, expressions=[exp.Literal.number(0)]))
            else:
                node.replace(agg_node)

    return ast


def adapt_ast_for_duckdb(
    ast: exp.Expression, dialect: str = "postgres", raw_sql_hint: str = ""
) -> exp.Expression:
    d_clean = (dialect or "postgres").lower()
    adapted = ast.copy()
    adapted = _strip_non_data_locks_and_hints(adapted)
    adapted = _adapt_postgres_arrays(adapted, d_clean)

    if d_clean == "oracle":
        adapted = _adapt_oracle_ast(adapted)
    elif d_clean == "clickhouse":
        adapted = _adapt_clickhouse_ast(adapted)

    adapted = _adapt_table_valued_generate_series(adapted)
    adapted = _adapt_null_ordering(adapted, d_clean, raw_sql_hint=raw_sql_hint)
    adapted = _adapt_integer_division(adapted, d_clean)
    return adapted


def to_duckdb_sql(
    ast_or_sql: Union[exp.Expression, str], dialect: str = "postgres"
) -> str:
    d_clean = (dialect or "postgres").lower()
    if isinstance(ast_or_sql, str):
        raw_hint = ast_or_sql
        parsed = sqlglot.parse_one(ast_or_sql, read=d_clean)
    else:
        raw_hint = ast_or_sql.sql(d_clean)
        parsed = ast_or_sql

    adapted = adapt_ast_for_duckdb(parsed, dialect=d_clean, raw_sql_hint=raw_hint)
    try:
        return adapted.sql("duckdb", unsupported_level=sqlglot.ErrorLevel.RAISE)
    except UnsupportedError as u_err:
        diag_err = diagnose_duckdb_execution_error(u_err, parsed, d_clean)
        if diag_err is not None:
            raise diag_err from u_err
        raise SandboxUnsupportedError(
            f"🚫 Не поддерживается песочницей DuckDB (доступен граф и рефакторинг): {u_err}"
        ) from u_err


def transpile_ctas_for_target_dialect(
    table_name: str,
    query_sql: str,
    source_dialect: str,
    target_dialect: str,
    fmt_config: Optional[dict] = None,
    include_drop: Optional[bool] = None,
) -> str:
    """
    Генерирует создание расчётной таблицы из SELECT для всех 9 диалектов:
    - include_drop=True:  DROP TABLE IF EXISTS t; + CREATE TABLE t AS ... (для tsql: SELECT ... INTO t)
    - include_drop=False: без DROP TABLE (tsql: SELECT ... INTO t, postgres/oracle: CREATE TABLE t AS,
                          остальные 6: CREATE OR REPLACE TABLE t AS)
    - include_drop=None:  авто-режим (DROP TABLE для tsql/postgres/oracle, CREATE OR REPLACE для остальных).
    """
    from engine.formatter import CustomSqlFormatter

    src_d = (source_dialect or "postgres").lower()
    tgt_d = (target_dialect or src_d).lower()
    t_clean = table_name.strip()
    is_upper = bool(fmt_config and fmt_config.get("keyword_case") == "upper")
    formatter = CustomSqlFormatter(dialect=tgt_d, config=fmt_config)

    try:
        ast = sqlglot.parse_one(query_sql, read=src_d)
        formatted_select = formatter.format_statement(ast).rstrip(";").strip()
    except Exception:
        formatted_select = query_sql.rstrip(";").strip()

    formatted_select = re.sub(
        r"\b(where)\s*\n\s+([^\n;]+)$",
        r"\1 \2",
        formatted_select,
        flags=re.IGNORECASE,
    )

    drop_kw = "DROP TABLE IF EXISTS" if is_upper else "drop table if exists"
    create_kw = "CREATE TABLE" if is_upper else "create table"
    cr_kw = "CREATE OR REPLACE TABLE" if is_upper else "create or replace table"
    as_kw = "AS" if is_upper else "as"
    into_kw = "INTO" if is_upper else "into"

    if tgt_d == "tsql":
        matches = list(re.finditer(r"^(\s*)(from\b)", formatted_select, flags=re.IGNORECASE | re.MULTILINE))
        if matches:
            last_m = matches[-1]
            idx = last_m.start()
            indent = last_m.group(1) or "  "
            tsql_body = (
                formatted_select[:idx]
                + f"{indent}{into_kw} {t_clean}\n"
                + formatted_select[idx:]
            )
        else:
            tsql_body = formatted_select
        if include_drop is False:
            return f"{tsql_body};"
        return f"{drop_kw} {t_clean};\n{tsql_body};"

    if include_drop is True:
        return f"{drop_kw} {t_clean};\n{create_kw} {t_clean} {as_kw}\n{formatted_select};"

    if include_drop is False:
        if tgt_d in ("postgres", "oracle"):
            return f"{create_kw} {t_clean} {as_kw}\n{formatted_select};"
        return f"{cr_kw} {t_clean} {as_kw}\n{formatted_select};"

    # include_drop is None (авто-режим по умолчанию)
    if tgt_d in ("postgres", "oracle"):
        return f"{drop_kw} {t_clean};\n{create_kw} {t_clean} {as_kw}\n{formatted_select};"

    return f"{cr_kw} {t_clean} {as_kw}\n{formatted_select};"