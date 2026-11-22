# Файл: engine/formatter/expr_formatter.py
# -*- coding: utf-8 -*-
"""
Модуль форматирования выражений, ссылок на таблицы, CASE и лексера регистра:
- Сохранение ::type для Postgres / DuckDB / Snowflake (без потери точности типов).
- Прижатие JSON-операторов ->, ->>, #>, #>> без пробелов.
- Сохранение табличных функций (generate_series(1, 10) as g), @dblink и всех табличных аргументов.
"""

import re
from typing import List, Optional, Tuple
from sqlglot import exp

from engine.formatter.presets import (
    AGG_OR_MATH_CLASSES,
    SIMPLE_TABLE_ARGS,
    SQL_KEYWORDS_AND_FUNCS,
)


class SqlExprFormatterMixin:
    @staticmethod
    def _is_complex_projection(proj: exp.Expression) -> bool:
        inner = proj.this if isinstance(proj, exp.Alias) else proj
        return any(isinstance(sub, AGG_OR_MATH_CLASSES) for sub in inner.walk())

    def _format_alias_node(self, al_node: Optional[exp.Expression]) -> str:
        if al_node is None:
            return ""
        if isinstance(al_node, exp.TableAlias):
            if al_node.columns:
                raw_al = self._apply_casing_outside_quotes(al_node.sql(self.dialect)).strip()
                return re.sub(r"^as\s+", "", raw_al, flags=re.IGNORECASE)
            if isinstance(al_node.this, exp.Identifier) and al_node.this.quoted:
                return al_node.this.sql(self.dialect)
            return self._ident(al_node.name)
        if isinstance(al_node, exp.Identifier):
            return al_node.sql(self.dialect) if al_node.quoted else self._ident(al_node.name)
        raw_s = self._apply_casing_outside_quotes(al_node.sql(self.dialect)).strip()
        return re.sub(r"^as\s+", "", raw_s, flags=re.IGNORECASE)

    def _format_subquery_block(
        self, query_expr: exp.Expression, inner_indent: int, alias: str = ""
    ) -> str:
        close_pad = " " * max(0, inner_indent - 2)
        clean_alias = re.sub(r"^as\s+", "", alias.strip(), flags=re.IGNORECASE) if alias else ""
        as_sep = " " if self.dialect == "oracle" else f" {self._kw('as')} "
        al_str = f"{as_sep}{clean_alias}" if clean_alias else ""
        if isinstance(query_expr, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
            body = self._format_query(query_expr, inner_indent)
            return f"(\n{body}\n{close_pad}){al_str}"
        raw_s = self._apply_casing_outside_quotes(self._render_expr_with_pg_casts(query_expr))
        return f"({raw_s}){al_str}"

    def _format_table_ref(self, tbl_expr: exp.Expression, col_offset: int = 7) -> str:
        if isinstance(tbl_expr, exp.Table):
            extra_table_args = {
                k for k, v in tbl_expr.args.items() if k not in SIMPLE_TABLE_ARGS and v
            }
            if extra_table_args:
                raw_tbl = self._apply_casing_outside_quotes(tbl_expr.sql(self.dialect))
                return re.sub(r"\s+as\s+@", "@", raw_tbl, flags=re.IGNORECASE)

            if tbl_expr.this is not None and not isinstance(tbl_expr.this, (exp.Identifier, exp.Var)):
                fn_sql = self._format_expr(tbl_expr.this, col_offset)
                al_node = tbl_expr.args.get("alias")
                if al_node:
                    as_sep = " " if self.dialect == "oracle" else f" {self._kw('as')} "
                    return f"{fn_sql}{as_sep}{self._format_alias_node(al_node)}"
                return fn_sql

            t_name = self._ident(tbl_expr.name)
            al_node = tbl_expr.args.get("alias")

            if isinstance(al_node, exp.TableAlias) and isinstance(al_node.this, exp.Parameter):
                cat_prefix = f"{self._ident(tbl_expr.catalog)}." if tbl_expr.catalog else ""
                db_prefix = f"{self._ident(tbl_expr.db)}." if tbl_expr.db else ""
                param_inner = al_node.this.this
                raw_dl = param_inner.name if param_inner is not None else al_node.this.name
                dblink_name = self._ident(raw_dl)
                return f"{cat_prefix}{db_prefix}{t_name}@{dblink_name}"

            if al_node is not None and (
                (isinstance(al_node, exp.TableAlias) and al_node.columns)
                or not tbl_expr.alias
            ):
                raw_tbl = self._apply_casing_outside_quotes(tbl_expr.sql(self.dialect))
                return re.sub(r"\s+as\s+@", "@", raw_tbl, flags=re.IGNORECASE)

            has_quoted_part = any(
                isinstance(p, exp.Identifier) and p.quoted
                for p in (
                        [tbl_expr.this, tbl_expr.args.get("db"), tbl_expr.args.get("catalog")]
                        + list(tbl_expr.parts or [])
                )
                if p is not None
            )
            if has_quoted_part or (
                    al_node and isinstance(al_node.this, exp.Identifier) and al_node.this.quoted
            ):
                return self._apply_casing_outside_quotes(tbl_expr.sql(self.dialect))

            cat_prefix = f"{self._ident(tbl_expr.catalog)}." if tbl_expr.catalog else ""
            db_prefix = f"{self._ident(tbl_expr.db)}." if tbl_expr.db else ""
            al = self._ident(tbl_expr.alias) if tbl_expr.alias else ""
            if al:
                as_sep = " " if self.dialect == "oracle" else f" {self._kw('as')} "
                return f"{cat_prefix}{db_prefix}{t_name}{as_sep}{al}"
            return f"{cat_prefix}{db_prefix}{t_name}"

        if isinstance(tbl_expr, exp.Subquery):
            al_node = tbl_expr.args.get("alias")
            al = self._format_alias_node(al_node)
            sub_s = self._format_subquery_block(tbl_expr.this, col_offset + 2, alias=al)
            tail_parts: List[str] = []
            for arg_k, arg_v in tbl_expr.args.items():
                if arg_k in ("this", "alias", "comments") or not arg_v:
                    continue
                items = arg_v if isinstance(arg_v, list) else [arg_v]
                for it in items:
                    if isinstance(it, exp.Expression):
                        clean_it, it_comm = self._pop_all_comments(it, stop_at_compound=False)
                        tail_parts.append(
                            f"{self._apply_casing_outside_quotes(clean_it.sql(self.dialect)).strip()}{it_comm}"
                        )
            if tail_parts:
                return f"{sub_s} " + " ".join(tail_parts)
            return sub_s

        return self._format_expr(tbl_expr, col_offset)

    @staticmethod
    def _can_attach_double_colon_directly(inner_node: exp.Expression, inner_sql: str) -> bool:
        if isinstance(inner_node, (exp.Column, exp.Paren, exp.Array, exp.Subquery, exp.Var)):
            return True
        if isinstance(inner_node, exp.Literal):
            return bool(inner_node.is_string or not str(inner_node.this).strip().startswith("-"))
        if isinstance(inner_node, (exp.Func, exp.Anonymous)) and not isinstance(
            inner_node, (exp.Binary, exp.Unary, exp.Case, exp.Between, exp.In, exp.Is)
        ):
            return inner_sql.rstrip().endswith(")")
        return False

    def _render_expr_with_pg_casts(self, expr: exp.Expression) -> str:
        if self.dialect not in ("postgres", "duckdb", "snowflake"):
            return expr.sql(self.dialect)

        if not any(isinstance(sub, exp.Cast) for sub in expr.walk()):
            return expr.sql(self.dialect)

        cloned = expr.copy()

        def _rewrite_casts_bottom_up(node: exp.Expression) -> exp.Expression:
            for k, v in list(node.args.items()):
                if isinstance(v, exp.Expression):
                    node.set(k, _rewrite_casts_bottom_up(v))
                elif isinstance(v, list):
                    node.set(
                        k,
                        [_rewrite_casts_bottom_up(it) if isinstance(it, exp.Expression) else it for it in v],
                    )

            if (
                isinstance(node, exp.Cast)
                and not isinstance(node, exp.TryCast)
                and not node.args.get("safe")
                and not node.args.get("format")
                and node.this is not None
                and node.to is not None
            ):
                if (
                    isinstance(node.this, exp.Literal)
                    and node.this.is_string
                    and isinstance(node.to, exp.DataType)
                    and node.to.this in (exp.DataType.Type.DATE, exp.DataType.Type.TIMESTAMP, exp.DataType.Type.TIMESTAMPTZ)
                    and re.match(r"^\d{4}-\d{2}-\d{2}", str(node.this.this or ""))
                ):
                    return node

                inner_sql = node.this.sql(self.dialect)
                to_sql = node.to.sql(self.dialect)
                if not self._can_attach_double_colon_directly(node.this, inner_sql):
                    inner_sql = f"({inner_sql})"
                return exp.Var(this=f"{inner_sql}::{to_sql}")

            return node

        rewritten = _rewrite_casts_bottom_up(cloned)
        return rewritten.sql(self.dialect)

    def _format_expr(self, expr: exp.Expression, col_offset: int) -> str:
        if isinstance(expr, exp.Alias):
            left_s = self._format_expr(expr.this, col_offset)
            al_node = expr.args.get("alias")
            if isinstance(al_node, exp.Identifier) and al_node.quoted:
                al_s = al_node.sql(self.dialect)
            else:
                al_s = self._ident(al_node.name if al_node else expr.alias)
            return f"{left_s} {self._kw('as')} {al_s}"

        if isinstance(expr, exp.Case):
            return self._format_case(expr, col_offset)

        if isinstance(expr, exp.Window):
            return self._format_window(expr, col_offset)

        if isinstance(expr, exp.Subquery):
            extra_sub_args = {
                k for k, v in expr.args.items() if k not in ("this", "alias", "comments") and v
            }
            if extra_sub_args:
                return self._apply_casing_outside_quotes(self._render_expr_with_pg_casts(expr))
            al_node = expr.args.get("alias")
            al = self._format_alias_node(al_node)
            return self._format_subquery_block(expr.this, col_offset + 2, alias=al)

        if isinstance(expr, exp.In):
            left_s = self._format_expr(expr.this, col_offset)
            q_node = expr.args.get("query")
            if isinstance(q_node, exp.Subquery):
                sub_s = self._format_subquery_block(q_node.this, col_offset + 4)
                return f"{left_s} {self._kw('in')} {sub_s}"
            if q_node is not None and isinstance(q_node, (exp.Select, exp.Union)):
                sub_s = self._format_subquery_block(q_node, col_offset + 4)
                return f"{left_s} {self._kw('in')} {sub_s}"

        if isinstance(expr, exp.Not) and isinstance(expr.this, exp.In):
            in_node = expr.this
            left_s = self._format_expr(in_node.this, col_offset)
            q_node = in_node.args.get("query")
            if isinstance(q_node, exp.Subquery):
                sub_s = self._format_subquery_block(q_node.this, col_offset + 4)
                return f"{left_s} {self._kw('not in')} {sub_s}"

        if (
                isinstance(expr, exp.Not)
                and isinstance(expr.this, exp.Is)
                and isinstance(expr.this.expression, exp.Null)
                and not any(
            v for k, v in expr.this.args.items() if k not in ("this", "expression", "comments")
        )
        ):
            inner_target = expr.this.this
            left_s = self._format_expr(inner_target, col_offset)
            if isinstance(inner_target, (exp.And, exp.Or, exp.Not)):
                left_s = f"({left_s})"
            return f"{left_s} {self._kw('is not null')}"

        if isinstance(expr, exp.Binary):
            if any(isinstance(sub, exp.Subquery) for sub in expr.walk()):
                op_map = {
                    exp.EQ: "=",
                    exp.NEQ: "<>",
                    exp.GT: ">",
                    exp.GTE: ">=",
                    exp.LT: "<",
                    exp.LTE: "<=",
                }
                op_str = op_map.get(type(expr))
                if op_str and expr.left and expr.right:
                    l_s = self._format_expr(expr.left, col_offset)
                    r_s = self._format_expr(expr.right, col_offset + 2)
                    return f"{l_s} {op_str} {r_s}"

        raw = self._render_expr_with_pg_casts(expr)
        return self._apply_casing_outside_quotes(raw)

    def _format_case(self, case_expr: exp.Case, case_col: int) -> str:
        is_flat = self.cfg.get("case_style") == "flat"
        when_pad = " " * (case_col + 2)
        then_pad = " " * (case_col + 4)
        end_pad = " " * (case_col if is_flat else (case_col + 1))

        case_own_comms = self._pop_own_comments(case_expr)
        head = self._kw("case")
        if case_expr.this:
            clean_ct, ct_comm = self._pop_all_comments(case_expr.this, stop_at_compound=True)
            head += f" {self._format_expr(clean_ct, case_col + 5)}{ct_comm}"
        elif case_own_comms:
            head += self._format_comment_list_eol(case_own_comms)

        lines = [head]
        for ifs in case_expr.args.get("ifs") or []:
            ifs_own = self._pop_own_comments(ifs)
            clean_cond, cond_comm = self._pop_all_comments(ifs.this, stop_at_compound=True)
            clean_true, true_comm = self._pop_all_comments(ifs.args.get("true"), stop_at_compound=True)
            if ifs_own:
                cond_comm = self._format_comment_list_inline(ifs_own) + cond_comm

            cond_s = self._format_expr(clean_cond, case_col + 7)
            true_s = self._format_expr(clean_true, case_col + 9)
            if is_flat and "\n" not in cond_s and "\n" not in true_s and not cond_comm:
                lines.append(f"{when_pad}{self._kw('when')} {cond_s} {self._kw('then')} {true_s}{true_comm}")
            else:
                lines.append(f"{when_pad}{self._kw('when')} {cond_s}{cond_comm}")
                lines.append(f"{then_pad}{self._kw('then')} {true_s}{true_comm}")

        default_val = case_expr.args.get("default")
        if default_val is not None:
            clean_def, def_comm = self._pop_all_comments(default_val, stop_at_compound=True)
            else_s = self._format_expr(clean_def, case_col + 9)
            else_pad = when_pad if is_flat else then_pad
            lines.append(f"{else_pad}{self._kw('else')} {else_s}{def_comm}")

        lines.append(f"{end_pad}{self._kw('end')}")
        return "\n".join(lines)

    def _format_window(self, win_expr: exp.Window, col_offset: int) -> str:
        """
        Форматирует оконную функцию OVER (...):
        - В стиле «Река» (right_column / group_order_align='under_cols'): выравнивает 'by' под 'by'
          (partition by ... / order by ... со сдвигом +4 пробела от partition).
        - В стиле left_standard + indent_4 (classic_ide / dbt_leading): переносит секции с отступом +4.
        - В compact (join_on_align='inline'): сохраняет в одну строку, если влезает в max_line_len.
        - Одиночные секции (только PARTITION BY, только ORDER BY, OVER (), OVER w) оставляет в одну строку.
        """
        handled_win_args = {"this", "partition_by", "order", "spec", "over", "comments"}
        extra_win_args = {k for k, v in win_expr.args.items() if k not in handled_win_args and v}
        over_raw = win_expr.args.get("over")
        if (
                extra_win_args
                or win_expr.args.get("alias")
                or (over_raw and str(over_raw).upper() != "OVER")
                or any(getattr(sub, "comments", None) for sub in win_expr.walk())
        ):
            return self._apply_casing_outside_quotes(self._render_expr_with_pg_casts(win_expr))

        part_list = win_expr.args.get("partition_by") or []
        order_c = win_expr.args.get("order")
        if order_c and {k for k, v in order_c.args.items() if k not in ("expressions", "comments") and v}:
            return self._apply_casing_outside_quotes(self._render_expr_with_pg_casts(win_expr))
        order_exprs = list(order_c.expressions) if (order_c and order_c.expressions) else []
        spec_c = win_expr.args.get("spec")

        clauses_cnt = int(bool(part_list)) + int(bool(order_exprs)) + int(bool(spec_c))
        if clauses_cnt < 2:
            return self._apply_casing_outside_quotes(self._render_expr_with_pg_casts(win_expr))

        max_len = int(self.cfg.get("max_line_len", 100))
        is_compact = self.cfg.get("preset") == "compact" or self.cfg.get("join_on_align") == "inline"
        if is_compact:
            single_line = self._apply_casing_outside_quotes(self._render_expr_with_pg_casts(win_expr))
            if "\n" not in single_line and (col_offset + len(single_line)) <= max_len:
                return single_line

        func_sql = self._format_expr(win_expr.this, col_offset)
        over_open = f" {self._kw('over')} ("

        if "\n" in func_sql:
            open_col = len(func_sql.splitlines()[-1]) + len(over_open)
        else:
            open_col = col_offset + len(func_sql) + len(over_open)

        use_indent_block = (
                self.cfg.get("align_mode") == "left_standard"
                and self.cfg.get("group_order_align") == "indent_4"
        )

        if use_indent_block:
            inner_col = col_offset + 4
            inner_pad = " " * inner_col
            close_pad = " " * col_offset
            w_lines: List[str] = [f"{func_sql}{over_open}"]
            if part_list:
                part_sql = ", ".join(self._format_expr(e, inner_col + 13) for e in part_list)
                w_lines.append(f"{inner_pad}{self._kw('partition by')} {part_sql}")
            if order_exprs:
                ord_sql = ", ".join(self._format_expr(e, inner_col + 9) for e in order_exprs)
                w_lines.append(f"{inner_pad}{self._kw('order by')} {ord_sql}")
            if spec_c is not None:
                spec_sql = self._apply_casing_outside_quotes(spec_c.sql(self.dialect)).strip()
                w_lines.append(f"{inner_pad}{spec_sql}")
            w_lines.append(f"{close_pad})")
            return "\n".join(w_lines)

        # Выравнивание «by под by» (partition by ... / order by ... со сдвигом +4 от partition)
        w_lines = []
        if part_list:
            part_sql = ", ".join(self._format_expr(e, open_col + 13) for e in part_list)
            w_lines.append(f"{func_sql}{over_open}{self._kw('partition by')} {part_sql}")
            order_col = open_col + 4
            order_pad = " " * order_col
            if order_exprs:
                ord_sql = ", ".join(self._format_expr(e, order_col + 9) for e in order_exprs)
                w_lines.append(f"{order_pad}{self._kw('order by')} {ord_sql}")
            if spec_c is not None:
                spec_sql = self._apply_casing_outside_quotes(spec_c.sql(self.dialect)).strip()
                w_lines.append(f"{order_pad}{spec_sql}")
        else:
            ord_sql = ", ".join(self._format_expr(e, open_col + 9) for e in order_exprs)
            w_lines.append(f"{func_sql}{over_open}{self._kw('order by')} {ord_sql}")
            if spec_c is not None:
                spec_sql = self._apply_casing_outside_quotes(spec_c.sql(self.dialect)).strip()
                w_lines.append(f"{' ' * open_col}{spec_sql}")

        w_lines[-1] = f"{w_lines[-1]})"
        return "\n".join(w_lines)

    def _apply_casing_outside_quotes(self, s: str) -> str:
        kw_case = self.cfg.get("keyword_case", "lower")
        id_case = self.cfg.get("identifier_case", "lower")

        segments: List[Tuple[bool, str]] = []
        out: List[str] = []
        i, n = 0, len(s)
        while i < n:
            ch = s[i]
            if ch == "-" and i + 1 < n and s[i + 1] == "-":
                if out:
                    segments.append((True, "".join(out)))
                    out = []
                j = s.find("\n", i + 2)
                if j == -1:
                    segments.append((False, s[i:]))
                    break
                segments.append((False, s[i:j]))
                i = j
                continue

            if ch == "/" and i + 1 < n and s[i + 1] == "*":
                if out:
                    segments.append((True, "".join(out)))
                    out = []
                j = s.find("*/", i + 2)
                if j == -1:
                    segments.append((False, s[i:]))
                    break
                segments.append((False, s[i : j + 2]))
                i = j + 2
                continue

            if ch == "$":
                m_dlr = re.match(r"^\$[a-zA-Z0-9_]*\$", s[i:])
                if m_dlr:
                    tag = m_dlr.group(0)
                    end_tag_pos = s.find(tag, i + len(tag))
                    if end_tag_pos != -1:
                        if out:
                            segments.append((True, "".join(out)))
                            out = []
                        segments.append((False, s[i : end_tag_pos + len(tag)]))
                        i = end_tag_pos + len(tag)
                        continue

            if ch in ("'", '"', "`"):
                if out:
                    segments.append((True, "".join(out)))
                    out = []
                q = ch
                q_buf = [q]
                i += 1
                while i < n:
                    q_buf.append(s[i])
                    if s[i] == "\\" and q in ("'", '"') and i + 1 < n:
                        q_buf.append(s[i + 1])
                        i += 2
                        continue
                    if s[i] == q:
                        if i + 1 < n and s[i + 1] == q:
                            q_buf.append(s[i + 1])
                            i += 2
                            continue
                        i += 1
                        break
                    i += 1
                segments.append((False, "".join(q_buf)))
            elif ch == "[":
                if out:
                    segments.append((True, "".join(out)))
                    out = []
                b_buf = [ch]
                i += 1
                while i < n:
                    b_buf.append(s[i])
                    if s[i] == "]":
                        i += 1
                        break
                    i += 1
                segments.append((False, "".join(b_buf)))
            elif ch.isalpha() or ch == "_":
                prev_non_space = out[-1][-1] if out and out[-1] else ""
                j = i + 1
                while j < n and (s[j].isalnum() or s[j] == "_"):
                    j += 1
                word = s[i:j]
                is_kw = (prev_non_space != ".") and (word.upper() in SQL_KEYWORDS_AND_FUNCS)
                is_ch_case_sensitive_fn = (
                    self.dialect == "clickhouse"
                    and j < n
                    and s[j] == "("
                    and not is_kw
                )
                if is_ch_case_sensitive_fn:
                    out.append(word)
                elif kw_case == "lower" and id_case == "lower":
                    out.append(word.lower())
                elif kw_case == "upper" and id_case == "upper":
                    out.append(word.upper())
                elif is_kw:
                    out.append(word.upper() if kw_case == "upper" else word.lower())
                else:
                    if id_case == "upper":
                        out.append(word.upper())
                    elif id_case == "preserve":
                        out.append(word)
                    else:
                        out.append(word.lower())
                i = j
            else:
                out.append(ch)
                i += 1

        if out:
            segments.append((True, "".join(out)))

        final_parts: List[str] = []
        for is_code, txt in segments:
            if is_code:
                txt = re.sub(r"[ \t]*(->>|#>>|#>)[ \t]*", r"\1", txt)
                txt = re.sub(r"[ \t]*(->)[ \t]*(?=[0-9']|$)", r"\1", txt)
            final_parts.append(txt)

        joined = "".join(final_parts)
        return re.sub(r"[ \t]*(->>|->|#>>|#>)[ \t]*(?=['0-9])", r"\1", joined)

    _Downcase_Outside_Quotes = _apply_casing_outside_quotes