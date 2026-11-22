# Файл: engine/formatter/ast_guard.py
# -*- coding: utf-8 -*-
"""
Канонический компаратор AST и комментариев для проверки форматера без потерь (Lossless AST Guard 2.0):
- Контур 1: Рекурсивная сверка всех узлов и атрибутов node.args до и после форматирования.
- Контур 2: Сверка сохранности всех комментариев (-- и /* */) во всём скрипте.
"""

from collections import Counter
from typing import Any, List, Optional
import sqlglot
from sqlglot import exp
import re

from engine.core.script_parser import split_sql_with_spans


def _normalize_comment_text(raw_c: str) -> str:
    return " ".join(raw_c.strip().split())


def extract_all_sql_comments(sql_text: str) -> List[str]:
    """
    Лексически извлекает все однострочные (--) и блочные (/* */) комментарии из SQL-текста
    (игнорируя последовательности внутри строковых литералов и кавыченных идентификаторов).
    """
    comments: List[str] = []
    i, n = 0, len(sql_text)
    while i < n:
        ch = sql_text[i]
        if ch == "-" and i + 1 < n and sql_text[i + 1] == "-":
            j = sql_text.find("\n", i + 2)
            if j == -1:
                body = sql_text[i + 2 :]
                i = n
            else:
                body = sql_text[i + 2 : j]
                i = j + 1
            norm = _normalize_comment_text(body)
            if norm:
                comments.append(norm)
            continue

        if ch == "/" and i + 1 < n and sql_text[i + 1] == "*":
            j = sql_text.find("*/", i + 2)
            if j == -1:
                body = sql_text[i + 2 :]
                i = n
            else:
                body = sql_text[i + 2 : j]
                i = j + 2
            if not body.startswith("+"):
                norm = _normalize_comment_text(body)
                if norm:
                    comments.append(norm)
            continue

        if ch == "$":
            m_dlr = re.match(r"^\$[a-zA-Z0-9_]*\$", sql_text[i:])
            if m_dlr:
                tag = m_dlr.group(0)
                end_pos = sql_text.find(tag, i + len(tag))
                if end_pos != -1:
                    i = end_pos + len(tag)
                    continue
        if ch in ("'", '"', "`"):
            q = ch
            i += 1
            while i < n:
                if sql_text[i] == "\\" and q in ("'", '"') and i + 1 < n:
                    i += 2
                    continue
                if sql_text[i] == q:
                    if i + 1 < n and sql_text[i + 1] == q:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            continue

        i += 1
    return comments


def _unwrap_redundant_paren(node: Optional[exp.Expression]) -> Optional[exp.Expression]:
    curr = node
    while True:
        if (
            isinstance(curr, exp.Paren)
            and curr.this is not None
            and not ({k for k, v in curr.args.items() if k not in ("this", "comments") and v})
        ):
            curr = curr.this
            continue
        # В T-SQL sqlglot (qualify_derived_table_outputs) при .sql('tsql') дописывает
        # избыточный самоалиас колонкам внутри CTE: deal_id -> deal_id AS deal_id, c.city -> c.city AS city
        if (
            isinstance(curr, exp.Alias)
            and isinstance(curr.this, exp.Column)
            and not ({k for k, v in curr.args.items() if k not in ("this", "alias", "comments") and v})
        ):
            al_node = curr.args.get("alias")
            col_ident = curr.this.this
            if isinstance(al_node, exp.Identifier) and isinstance(col_ident, exp.Identifier):
                al_quoted = bool(al_node.args.get("quoted"))
                col_quoted = bool(col_ident.args.get("quoted"))
                al_name = str(al_node.this or "")
                col_name = str(col_ident.this or "")
                same_name = (al_name == col_name) if al_quoted else (al_name.lower() == col_name.lower())
                if al_quoted == col_quoted and same_name:
                    curr = curr.this
                    continue
        # В T-SQL sqlglot оборачивает аргументы DATEDIFF/DATEADD в TimeStrToTime(x) -> CAST(x AS DATETIME2)
        if isinstance(curr, exp.TimeStrToTime) and curr.this is not None:
            curr = curr.this
            continue
        if (
            isinstance(curr, exp.Cast)
            and curr.this is not None
            and isinstance(curr.to, exp.DataType)
            and str(curr.to.this).split(".")[-1].upper() in ("DATETIME2", "DATETIME", "DATE", "TIMESTAMP")
            and isinstance(curr.parent, (exp.TimeStrToTime, exp.DateDiff, exp.DateAdd, exp.TsOrDsDiff))
        ):
            curr = curr.this
            continue
        break
    return curr


def _extract_is_not_null_target(node: Optional[exp.Expression]) -> Optional[exp.Expression]:
    """
    Распознаёт обе эквивалентные AST-формы для `X IS NOT NULL` и `NOT X IS NULL`
    независимо от внутреннего имени флага отрицания у exp.Is в текущей версии sqlglot.
    Двойное отрицание `NOT (X IS NOT NULL)` и обычный `X IS NULL` не трогает.
    """
    u = _unwrap_redundant_paren(node)
    if u is None:
        return None

    def _is_probe_sql(is_node: exp.Is) -> str:
        probe = is_node.copy()
        probe.set("this", exp.Var(this="__SQLU_X__"))
        for sub in probe.walk():
            sub.comments = None
        return " ".join(probe.sql().strip().upper().split())

    if isinstance(u, exp.Not):
        inner = _unwrap_redundant_paren(u.this)
        if isinstance(inner, exp.Is) and _is_probe_sql(inner) == "__SQLU_X__ IS NULL":
            return inner.this
        return None

    if isinstance(u, exp.Is):
        if _is_probe_sql(u) == "__SQLU_X__ IS NOT NULL":
            return u.this
        return None

    return None


def _flatten_and_chain(node: exp.Expression) -> List[exp.Expression]:
    u = _unwrap_redundant_paren(node)
    if isinstance(u, exp.And):
        return _flatten_and_chain(u.left) + _flatten_and_chain(u.right)
    return [u] if u is not None else []


def _canonicalize_join_arg(join_node: exp.Join, arg_name: str, val: Any) -> Any:
    side = (join_node.args.get("side") or "").upper()
    kind = (join_node.args.get("kind") or "").upper()
    if arg_name == "kind":
        if not side and kind in ("", "INNER"):
            return ""
        if side in ("LEFT", "RIGHT", "FULL") and kind in ("", "OUTER"):
            return ""
        return kind
    if arg_name == "side":
        return side
    if arg_name == "method":
        return str(val or "").upper()
    return val


def _compare_ast_nodes(
    orig: Optional[exp.Expression],
    fmt: Optional[exp.Expression],
    dialect: str,
    path: str = "root",
) -> Optional[str]:
    orig_u = _unwrap_redundant_paren(orig)
    fmt_u = _unwrap_redundant_paren(fmt)

    if orig_u is None and fmt_u is None:
        return None
    if orig_u is None or fmt_u is None:
        return (
            f"❌ FORMATTER AST LOSS in {path}: expected "
            f"{type(orig_u).__name__ if orig_u else 'None'} "
            f"({orig_u.sql(dialect) if orig_u else 'None'}), "
            f"got {type(fmt_u).__name__ if fmt_u else 'None'}"
        )

    orig_nn = _extract_is_not_null_target(orig_u)
    fmt_nn = _extract_is_not_null_target(fmt_u)
    if orig_nn is not None and fmt_nn is not None:
        return _compare_ast_nodes(orig_nn, fmt_nn, dialect, f"{path}.IsNotNull")

    if isinstance(orig_u, exp.And) and isinstance(fmt_u, exp.And):
        orig_parts = _flatten_and_chain(orig_u)
        fmt_parts = _flatten_and_chain(fmt_u)
        if len(orig_parts) != len(fmt_parts):
            return (
                f"❌ FORMATTER AST LOSS in And ({path}): lost condition in AND-chain "
                f"(had {len(orig_parts)}, got {len(fmt_parts)}: {orig_u.sql(dialect)})"
            )
        for idx, (op_a, op_b) in enumerate(zip(orig_parts, fmt_parts)):
            err = _compare_ast_nodes(op_a, op_b, dialect, f"{path}.And[{idx}]")
            if err:
                return err
        return None

    if isinstance(orig_u, exp.Identifier) and isinstance(fmt_u, exp.Identifier):
        orig_q = bool(orig_u.args.get("quoted"))
        fmt_q = bool(fmt_u.args.get("quoted"))
        if orig_q != fmt_q:
            return f"❌ FORMATTER AST LOSS in Identifier ({path}): quoted flag changed ({orig_u.sql(dialect)} vs {fmt_u.sql(dialect)})"
        orig_name = str(orig_u.this or "")
        fmt_name = str(fmt_u.this or "")
        if orig_q:
            if orig_name != fmt_name:
                return f"❌ FORMATTER AST LOSS in Identifier ({path}): quoted identifier case/text changed ('{orig_name}' vs '{fmt_name}')"
        else:
            if orig_name.lower() != fmt_name.lower():
                return f"❌ FORMATTER AST LOSS in Identifier ({path}): identifier changed ('{orig_name}' vs '{fmt_name}')"
        return None

    if isinstance(orig_u, exp.Literal) and isinstance(fmt_u, exp.Literal):
        if bool(orig_u.is_string) != bool(fmt_u.is_string):
            return f"❌ FORMATTER AST LOSS in Literal ({path}): literal type changed ({orig_u.sql(dialect)} vs {fmt_u.sql(dialect)})"
        if orig_u.is_string:
            if str(orig_u.this) != str(fmt_u.this):
                return f"❌ FORMATTER AST LOSS in Literal ({path}): string literal modified ('{orig_u.this}' vs '{fmt_u.this}')"
        else:
            if str(orig_u.this).lower() != str(fmt_u.this).lower():
                return f"❌ FORMATTER AST LOSS in Literal ({path}): numeric literal modified ({orig_u.this} vs {fmt_u.this})"
        return None

    if isinstance(orig_u, exp.Var) and isinstance(fmt_u, exp.Var):
        if str(orig_u.this or "").lower() != str(fmt_u.this or "").lower():
            return f"❌ FORMATTER AST LOSS in Var ({path}): '{orig_u.this}' vs '{fmt_u.this}'"
        return None

    if type(orig_u) is not type(fmt_u):
        return (
            f"❌ FORMATTER AST LOSS in {type(orig_u).__name__} ({path}): "
            f"node type changed to {type(fmt_u).__name__} ({orig_u.sql(dialect)} -> {fmt_u.sql(dialect)})"
        )

    all_keys = (set(orig_u.args.keys()) | set(fmt_u.args.keys())) - {"comments", "variant_extract"}
    for k in sorted(all_keys):
        v_orig = orig_u.args.get(k)
        v_fmt = fmt_u.args.get(k)

        if isinstance(orig_u, exp.Join):
            v_orig = _canonicalize_join_arg(orig_u, k, v_orig)
            v_fmt = _canonicalize_join_arg(fmt_u, k, v_fmt)

            # Канонические синонимы типов данных в sqlglot (STRING/TEXT <-> VARCHAR, INT <-> INTEGER, DECIMAL <-> NUMERIC)
        if isinstance(orig_u, exp.DataType) and k == "this":
            t_orig = str(v_orig).split(".")[-1].upper()
            t_fmt = str(v_fmt).split(".")[-1].upper()
            type_synonym_groups = (
                {"TEXT", "VARCHAR", "STRING", "NVARCHAR", "CHAR", "NCHAR"},
                {"INT", "INTEGER", "INT4"},
                {"BIGINT", "INT8"},
                {"SMALLINT", "INT2"},
                {"DECIMAL", "NUMERIC", "NUMBER", "DEC"},
                {"FLOAT", "DOUBLE", "FLOAT8", "REAL"},
                {"BOOLEAN", "BOOL"},
            )
            if any(t_orig in grp and t_fmt in grp for grp in type_synonym_groups):
                continue

            # В ClickHouse/DuckDB пустой count() при генерации нормализуется в count(*)
        if isinstance(orig_u, exp.Count) and k == "this":
            if (v_orig is None and isinstance(v_fmt, exp.Star)) or (isinstance(v_orig, exp.Star) and v_fmt is None):
                continue

        if v_orig is not None and v_orig not in ("", [], False) and v_fmt in (None, "", [], False):
            frag = v_orig.sql(dialect) if isinstance(v_orig, exp.Expression) else str(v_orig)
            return f"❌ FORMATTER AST LOSS in {type(orig_u).__name__}: lost arg '{k}' ({frag})"

        if v_fmt is not None and v_fmt not in ("", [], False) and v_orig in (None, "", [], False):
            frag = v_fmt.sql(dialect) if isinstance(v_fmt, exp.Expression) else str(v_fmt)
            return f"❌ FORMATTER AST LOSS in {type(orig_u).__name__}: unexpected extra arg '{k}' ({frag})"

        if isinstance(v_orig, list) or isinstance(v_fmt, list):
            list_o = v_orig if isinstance(v_orig, list) else ([v_orig] if v_orig is not None else [])
            list_f = v_fmt if isinstance(v_fmt, list) else ([v_fmt] if v_fmt is not None else [])
            if len(list_o) != len(list_f):
                frag = orig_u.sql(dialect)
                return f"❌ FORMATTER AST LOSS in {type(orig_u).__name__}: lost arg '{k}' item (expected {len(list_o)}, got {len(list_f)} in {frag})"
            for idx, (item_o, item_f) in enumerate(zip(list_o, list_f)):
                if isinstance(item_o, exp.Expression) or isinstance(item_f, exp.Expression):
                    err = _compare_ast_nodes(item_o, item_f, dialect, f"{path}.{type(orig_u).__name__}.{k}[{idx}]")
                    if err:
                        return err
                elif str(item_o).lower() != str(item_f).lower():
                    return f"❌ FORMATTER AST LOSS in {type(orig_u).__name__}: arg '{k}[{idx}]' changed ({item_o} vs {item_f})"
            continue

        if isinstance(v_orig, exp.Expression) or isinstance(v_fmt, exp.Expression):
            err = _compare_ast_nodes(v_orig, v_fmt, dialect, f"{path}.{type(orig_u).__name__}.{k}")
            if err:
                return err
            continue

        if isinstance(v_orig, bool) or isinstance(v_fmt, bool):
            if bool(v_orig) != bool(v_fmt):
                return f"❌ FORMATTER AST LOSS in {type(orig_u).__name__}: boolean arg '{k}' changed ({v_orig} vs {v_fmt})"
            continue

        if str(v_orig).lower() != str(v_fmt).lower():
            return f"❌ FORMATTER AST LOSS in {type(orig_u).__name__}: arg '{k}' changed ('{v_orig}' vs '{v_fmt}')"

    return None


def check_lossless_ast(raw_sql: str, formatted_sql: str, dialect: str = "postgres") -> List[str]:
    errors: List[str] = []

    orig_comments = extract_all_sql_comments(raw_sql)
    fmt_comments = extract_all_sql_comments(formatted_sql)

    orig_counter = Counter(orig_comments)
    fmt_counter = Counter(fmt_comments)
    for comm_txt, cnt in orig_counter.items():
        if fmt_counter[comm_txt] < cnt:
            errors.append(f"❌ FORMATTER COMMENT LOSS: lost comment '{comm_txt}'")

    orig_spans = split_sql_with_spans(raw_sql)
    fmt_spans = split_sql_with_spans(formatted_sql)

    if len(orig_spans) != len(fmt_spans):
        errors.append(
            f"❌ FORMATTER AST LOSS in Script: statement count changed ({len(orig_spans)} vs {len(fmt_spans)})"
        )
        return errors

    for idx, ((_, _, o_chunk), (_, _, f_chunk)) in enumerate(zip(orig_spans, fmt_spans)):
        o_clean = o_chunk.rstrip(";").strip()
        f_clean = f_chunk.rstrip(";").strip()
        if not o_clean and not f_clean:
            continue
        try:
            o_ast = sqlglot.parse_one(o_clean, read=dialect)
        except Exception as ex:
            errors.append(f"❌ FORMATTER SOURCE PARSE ERROR in stmt #{idx + 1}: {ex}")
            continue

        try:
            f_ast = sqlglot.parse_one(f_clean, read=dialect)
        except Exception as ex:
            errors.append(f"❌ FORMATTER OUTPUT PARSE ERROR in stmt #{idx + 1}: {ex}\nFormatted SQL:\n{f_clean}")
            continue

        ast_err = _compare_ast_nodes(o_ast, f_ast, dialect, path=f"stmt[{idx + 1}]")
        if ast_err:
            errors.append(ast_err)

    return errors


def assert_lossless_ast(raw_sql: str, formatted_sql: str, dialect: str = "postgres") -> None:
    errs = check_lossless_ast(raw_sql, formatted_sql, dialect=dialect)
    if errs:
        raise AssertionError("\n".join(errs) + f"\n\n--- Formatted SQL ({dialect}) ---\n{formatted_sql}")