# Файл: engine/formatter/sql_formatter.py
# -*- coding: utf-8 -*-
"""
Координатор настраиваемого SQL-форматера (CustomSqlFormatter).
"""

import re
import sys
from typing import Any, Dict, List, Optional, Set, Tuple
import sqlglot
from sqlglot import exp

from engine.core.script_parser import split_sql_with_spans
from engine.formatter.comments import BLOCK_COMMENT_TAG, SqlCommentMixin
from engine.formatter.expr_formatter import SqlExprFormatterMixin
from engine.formatter.presets import (
    DEFAULT_FMT_CONFIG,
    FMT_PRESETS,
    HANDLED_SELECT_ARGS,
    LIVE_PREVIEW_SAMPLE_SQL,
)

__all__ = [
    "CustomSqlFormatter",
    "DEFAULT_FMT_CONFIG",
    "FMT_PRESETS",
    "LIVE_PREVIEW_SAMPLE_SQL",
]

HANDLED_JOIN_ARGS: Set[str] = {
    "this", "on", "side", "kind", "using", "method",
    "global", "global_", "expressions", "match_condition",
    "pivots", "hints", "comments",
}

HANDLED_CREATE_ARGS: Set[str] = {
    "this", "kind", "expression", "exists", "replace",
    "temporary", "properties", "comments",
}

HANDLED_INSERT_ARGS: Set[str] = {
    "this", "expression", "overwrite", "exists",
    "conflict", "returning", "where", "settings", "comments",
}


class CustomSqlFormatter(SqlCommentMixin, SqlExprFormatterMixin):
    def __init__(self, dialect: str = "postgres", config: Optional[Dict[str, Any]] = None) -> None:
        self.dialect = dialect
        self.cfg = dict(DEFAULT_FMT_CONFIG)
        if config:
            if config.get("preset") in FMT_PRESETS and len(config) == 1:
                self.cfg.update(FMT_PRESETS[config["preset"]])
            else:
                self.cfg.update(config)
        self.last_warnings: List[str] = []

    def _kw(self, text: str) -> str:
        return text.upper() if self.cfg.get("keyword_case") == "upper" else text.lower()

    def _ident(self, text: str) -> str:
        if not text:
            return ""
        if text[0] in ('"', "`", "["):
            return text
        id_case = self.cfg.get("identifier_case", "lower")
        if id_case == "upper":
            return text.upper()
        if id_case == "preserve":
            return text
        return text.lower()

    def _align_kw(self, kw_text: str, base_indent: int = 0) -> str:
        pad = " " * base_indent
        k = self._kw(kw_text)
        if self.cfg.get("align_mode") == "left_standard":
            return pad + k

        low = kw_text.strip().lower()
        if low in ("group by", "order by"):
            return pad + " " + k
        return pad + k.rjust(6)

    def format_script(self, raw_sql: str, preserve_semicolon: bool = False) -> str:
        spans = split_sql_with_spans(raw_sql)
        if not spans:
            return raw_sql.strip()

        formatted_blocks: List[str] = []
        prev_end = 0
        for s_pos, e_pos, chunk in spans:
            leading_comments = raw_sql[prev_end:s_pos].strip()
            prev_end = e_pos
            has_semicolon = chunk.rstrip().endswith(";")
            clean_chunk = chunk.rstrip(";").strip()
            sfx = ";" if (not preserve_semicolon or has_semicolon) else ""
            try:
                tagged_chunk = self._tag_block_comments_in_sql(clean_chunk)
                ast = sqlglot.parse_one(tagged_chunk, read=self.dialect)
                stmt_sql = self.format_statement(ast) + sfx
            except Exception:
                stmt_sql = chunk if (preserve_semicolon or chunk.endswith(";")) else chunk + ";"

            if leading_comments:
                stmt_sql = f"{leading_comments}\n{stmt_sql}"
            formatted_blocks.append(stmt_sql)

        trailing_comments = raw_sql[prev_end:].strip()
        if trailing_comments:
            formatted_blocks.append(trailing_comments)

        res = "\n\n".join(formatted_blocks)
        return "\n".join(line.rstrip() for line in res.replace("\t", "    ").splitlines())

    def format_statement(self, ast: exp.Expression, base_indent: int = 0) -> str:
        work_ast = ast.copy()
        if isinstance(work_ast, exp.Create):
            out = self._format_create(work_ast, base_indent)
        elif isinstance(work_ast, exp.Insert):
            out = self._format_insert(work_ast, base_indent)
        elif isinstance(work_ast, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
            out = self._format_query(work_ast, base_indent)
        else:
            out = self._apply_casing_outside_quotes(work_ast.sql(self.dialect, pretty=True))
        return self._untag_leftover_block_comments(out)

    def _format_create(self, ast: exp.Create, base_indent: int) -> str:
        pad = " " * base_indent
        top_comms = self._pop_own_comments(ast)
        top_prefix = (self._format_comment_list_lines(top_comms, pad) + "\n") if top_comms else ""

        # В sqlglot TEMP / TEMPORARY хранится либо в ast.args['temporary'], либо в ast.args['properties'] как TemporaryProperty
        has_temp_prop = False
        remaining_props: List[exp.Expression] = []
        props_comm_str = ""
        extra_props = ast.args.get("properties")
        if extra_props:
            clean_pr, props_comm_str = self._pop_all_comments(extra_props, stop_at_compound=False)
            for p_expr in clean_pr.expressions or []:
                if isinstance(p_expr, exp.TemporaryProperty):
                    has_temp_prop = True
                else:
                    remaining_props.append(p_expr)

        replace_kw = " or replace" if ast.args.get("replace") else ""
        raw_tbl_sql = ast.this.sql(self.dialect) if ast.this is not None else ""
        is_hash_temp = self.dialect == "tsql" or "#" in raw_tbl_sql
        is_temp = bool((ast.args.get("temporary") or has_temp_prop) and not is_hash_temp)
        temp_kw = " temp" if is_temp else ""
        kind_kw = (ast.kind or "table").lower()
        exists_kw = " if not exists" if ast.args.get("exists") else ""
        header_kw = self._kw(f"create{replace_kw}{temp_kw} {kind_kw}{exists_kw}")

        props_suffix = ""
        if remaining_props:
            rem_node = exp.Properties(expressions=remaining_props)
            props_suffix = f"\n{pad}{self._apply_casing_outside_quotes(rem_node.sql(self.dialect))}{props_comm_str}"
        elif props_comm_str:
            props_suffix = props_comm_str

        extra_tail_parts: List[str] = []
        for arg_k, arg_v in ast.args.items():
            if arg_k in HANDLED_CREATE_ARGS or not arg_v:
                continue
            items = arg_v if isinstance(arg_v, list) else [arg_v]
            for it in items:
                if isinstance(it, exp.Expression):
                    clean_it, it_comm = self._pop_all_comments(it, stop_at_compound=False)
                    extra_tail_parts.append(f"{self._apply_casing_outside_quotes(clean_it.sql(self.dialect))}{it_comm}")

        extra_tail_sfx = ("\n" + f"\n{pad}".join(extra_tail_parts)) if extra_tail_parts else ""

        if isinstance(ast.this, exp.Schema):
            clean_tbl, tbl_comm = self._pop_all_comments(ast.this.this, stop_at_compound=False)
            tbl_name = self._apply_casing_outside_quotes(clean_tbl.sql(self.dialect))
            schema_comms = self._pop_own_comments(ast.this)
            hdr_comm = self._format_comment_list_inline(schema_comms) + (f" {tbl_comm.strip()}" if tbl_comm else "")
            cols_items: List[Tuple[str, str]] = []
            for c in ast.this.expressions:
                clean_c, comm_s = self._pop_all_comments(c, stop_at_compound=False)
                cols_items.append((f"{pad}    {self._apply_casing_outside_quotes(clean_c.sql(self.dialect))}", comm_s))
            lines: List[str] = []
            for idx, (col_str, comm_s) in enumerate(cols_items):
                comma = "," if idx < len(cols_items) - 1 else ""
                lines.append(f"{col_str}{comma}{comm_s}")
            return (
                f"{top_prefix}{pad}{header_kw} {tbl_name}{hdr_comm} (\n"
                + "\n".join(lines)
                + f"\n{pad}){props_suffix}{extra_tail_sfx}"
            )

        clean_target, target_comm = self._pop_all_comments(ast.this, stop_at_compound=False)
        tbl_name = self._apply_casing_outside_quotes(clean_target.sql(self.dialect))
        q_expr = ast.expression
        if isinstance(q_expr, exp.Subquery):
            q_expr = q_expr.this
        if q_expr is not None:
            body = self._format_query(q_expr, base_indent)
            return f"{top_prefix}{pad}{header_kw} {tbl_name}{props_suffix} {self._kw('as')}{target_comm}\n{body}{extra_tail_sfx}"
        return f"{top_prefix}{self._apply_casing_outside_quotes(ast.sql(self.dialect, pretty=True))}"

    def _format_insert(self, ast: exp.Insert, base_indent: int) -> str:
        pad = " " * base_indent
        top_comms = self._pop_own_comments(ast)
        top_prefix = (self._format_comment_list_lines(top_comms, pad) + "\n") if top_comms else ""

        if isinstance(ast.this, exp.Schema):
            clean_tbl, tbl_comm = self._pop_all_comments(ast.this.this, stop_at_compound=False)
            tbl_name = self._apply_casing_outside_quotes(clean_tbl.sql(self.dialect))
            col_parts: List[str] = []
            for c in ast.this.expressions:
                col_comms = self._pop_own_comments(c)
                c_s = self._apply_casing_outside_quotes(c.sql(self.dialect))
                if col_comms:
                    c_s += self._format_comment_list_inline(col_comms)
                col_parts.append(c_s)
            target_str = f"{tbl_name} ({', '.join(col_parts)}){tbl_comm}"
        else:
            clean_t, t_comm = self._pop_all_comments(ast.this, stop_at_compound=False)
            target_str = f"{self._apply_casing_outside_quotes(clean_t.sql(self.dialect))}{t_comm}"

        is_overwrite = bool(ast.args.get("overwrite"))
        into_kw = self._kw("overwrite table" if is_overwrite else "into")
        exists_str = f" {self._kw('if not exists')}" if ast.args.get("exists") else ""
        ins_line = f"{top_prefix}{self._align_kw('insert', base_indent)} {into_kw}{exists_str} {target_str}"

        tail_parts: List[str] = []
        for tail_key in ("where", "conflict", "returning", "settings"):
            t_node = ast.args.get(tail_key)
            if t_node:
                clean_tn, tn_comm = self._pop_all_comments(t_node, stop_at_compound=False)
                tail_parts.append(f"{pad}{self._apply_casing_outside_quotes(clean_tn.sql(self.dialect))}{tn_comm}")

        for arg_k, arg_v in ast.args.items():
            if arg_k in HANDLED_INSERT_ARGS or not arg_v:
                continue
            items = arg_v if isinstance(arg_v, list) else [arg_v]
            for it in items:
                if isinstance(it, exp.Expression):
                    clean_it, it_comm = self._pop_all_comments(it, stop_at_compound=False)
                    tail_parts.append(f"{pad}{self._apply_casing_outside_quotes(clean_it.sql(self.dialect))}{it_comm}")

        tail_sfx = ("\n" + "\n".join(tail_parts)) if tail_parts else ""

        expr = ast.expression
        if isinstance(expr, exp.Values):
            val_comms = self._pop_own_comments(expr)
            val_comm_sfx = self._format_comment_list_eol(val_comms)
            tuples_items: List[Tuple[str, str]] = []
            has_tup_comm = bool(val_comm_sfx)
            for t in expr.expressions:
                clean_t, t_comm = self._pop_all_comments(t, stop_at_compound=True)
                if t_comm:
                    has_tup_comm = True
                tup_s = f"({', '.join(self._format_expr(v, base_indent + 4) for v in clean_t.expressions)})"
                tuples_items.append((tup_s, t_comm))

            val_kw = self._align_kw("values", base_indent)
            if (
                len(tuples_items) == 1
                and not has_tup_comm
                and len(val_kw) + 1 + len(tuples_items[0][0]) <= int(self.cfg.get("max_line_len", 100))
            ):
                return f"{ins_line}\n{val_kw} {tuples_items[0][0]}{tuples_items[0][1]}{tail_sfx}"

            t_lines: List[str] = []
            for idx, (t_str, t_c) in enumerate(tuples_items):
                comma = "," if idx < len(tuples_items) - 1 else ""
                t_lines.append(f"{pad}    {t_str}{comma}{t_c}")
            return f"{ins_line}\n{val_kw}{val_comm_sfx}\n" + "\n".join(t_lines) + tail_sfx

        if expr is not None:
            return f"{ins_line}\n{self._format_query(expr, base_indent)}{tail_sfx}"
        return f"{top_prefix}{self._apply_casing_outside_quotes(ast.sql(self.dialect, pretty=True))}"

    def _format_group_or_order_clause(
        self,
        kw_name: str,
        expressions: List[exp.Expression],
        base_indent: int,
        clause_comments: Optional[List[str]] = None,
    ) -> str:
        max_len = int(self.cfg.get("max_line_len", 100))
        g_kw = self._align_kw(kw_name, base_indent)
        if self.cfg.get("group_order_align") == "indent_4":
            g_col_indent = base_indent + 4
        else:
            g_col_indent = len(g_kw) + 1

        hdr_inline_comm = self._format_comment_list_inline(clause_comments or [])
        if hdr_inline_comm:
            g_kw = f"{g_kw}{hdr_inline_comm}"

        g_items: List[Tuple[str, str]] = []
        has_comments = False
        for g in expressions:
            clean_g, g_comm = self._pop_all_comments(g, stop_at_compound=True)
            if g_comm:
                has_comments = True
            g_items.append((self._format_expr(clean_g, g_col_indent), g_comm))

        g_strs = [s for s, _ in g_items]
        g_one_line = f"{g_kw} {', '.join(g_strs)}"
        if not has_comments and len(g_one_line) <= max_len and not any("\n" in s for s in g_strs):
            return g_one_line

        if self.cfg.get("comma_style") == "leading":
            first_s, first_c = g_items[0]
            first = f"{g_kw} {first_s}{first_c}"
            lead_pad = " " * max(0, g_col_indent - 2)
            rest = [f"{lead_pad}, {s}{c}" for s, c in g_items[1:]]
            return "\n".join([first] + rest)

        g_pad = " " * g_col_indent
        out_lines: List[str] = []
        for idx, (s, c) in enumerate(g_items):
            comma = "," if idx < len(g_items) - 1 else ""
            prefix = f"{g_kw} " if idx == 0 else g_pad
            out_lines.append(f"{prefix}{s}{comma}{c}")
        return "\n".join(out_lines)

    def _format_order_limit_offset_tail(self, node: exp.Expression, base_indent: int, skip_top: bool = False) -> List[str]:
        tail_lines: List[str] = []
        pad = " " * base_indent

        order_c = node.args.get("order")
        if order_c and order_c.expressions:
            ord_comms = self._pop_own_comments(order_c)
            tail_lines.append(
                self._format_group_or_order_clause("order by", order_c.expressions, base_indent, clause_comments=ord_comms)
            )

        limit_c = node.args.get("limit")
        fetch_c = node.args.get("fetch")
        offset_c = node.args.get("offset")
        is_fetch_style = isinstance(limit_c, exp.Fetch) or (fetch_c is not None)

        def _append_offset() -> None:
            if offset_c and offset_c.expression:
                off_own = self._pop_own_comments(offset_c)
                clean_off, off_comm = self._pop_all_comments(offset_c.expression, stop_at_compound=True)
                all_off_comm = self._format_comment_list_inline(off_own) + off_comm
                rows_sfx = f" {self._kw('rows')}" if (self.dialect == "oracle" or is_fetch_style) else ""
                tail_lines.append(
                    f"{self._align_kw('offset', base_indent)} {self._Downcase_Outside_Quotes(clean_off.sql(self.dialect))}{rows_sfx}{all_off_comm}"
                )

        # В синтаксисе OFFSET ... FETCH FIRST ... сначала идёт OFFSET, а в LIMIT ... OFFSET — наоборот
        if is_fetch_style:
            _append_offset()

        if isinstance(limit_c, exp.Fetch) and not skip_top:
            clean_f, f_comm = self._pop_all_comments(limit_c, stop_at_compound=True)
            tail_lines.append(f"{pad}{self._Downcase_Outside_Quotes(clean_f.sql(self.dialect))}{f_comm}")
        elif limit_c and limit_c.expression and not skip_top:
            lim_own = self._pop_own_comments(limit_c)
            clean_lim, lim_comm = self._pop_all_comments(limit_c.expression, stop_at_compound=True)
            all_lim_comm = self._format_comment_list_inline(lim_own) + lim_comm
            lim_val = self._Downcase_Outside_Quotes(clean_lim.sql(self.dialect))
            if self.dialect == "oracle":
                tail_lines.append(f"{pad}{self._kw('fetch first')} {lim_val} {self._kw('rows only')}{all_lim_comm}")
            else:
                lim_by = limit_c.args.get("expressions")
                by_sfx = ""
                if lim_by:
                    by_sfx = f" {self._kw('by')} " + ", ".join(self._format_expr(e, base_indent) for e in lim_by)
                tail_lines.append(
                    f"{self._align_kw('limit', base_indent)} {lim_val}{by_sfx}{all_lim_comm}"
                )

        if fetch_c:
            clean_f, f_comm = self._pop_all_comments(fetch_c, stop_at_compound=True)
            tail_lines.append(f"{pad}{self._Downcase_Outside_Quotes(clean_f.sql(self.dialect))}{f_comm}")

        if not is_fetch_style:
            _append_offset()

        return tail_lines

    def _format_query(self, ast: exp.Expression, base_indent: int) -> str:
        pad = " " * base_indent
        lines: List[str] = []

        extra_subq_args = {
            k for k, v in ast.args.items()
            if k not in ("this", "comments", "order", "limit", "fetch", "offset") and v
        }
        if isinstance(ast, (exp.Subquery, exp.Paren)) and not ast.alias and not extra_subq_args:
            sub_comms = self._pop_own_comments(ast)
            if sub_comms:
                lines.append(self._format_comment_list_lines(sub_comms, pad))
            inner_s = self._format_query(ast.this, base_indent + 2)
            lines.append(f"{pad}(\n{inner_s}\n{pad})")
            lines.extend(self._format_order_limit_offset_tail(ast, base_indent))
            return "\n".join(lines)

        with_c = ast.args.get("with_") or ast.args.get("with")
        if with_c and with_c.expressions:
            with_comms = self._pop_own_comments(with_c)
            if with_comms:
                lines.append(self._format_comment_list_lines(with_comms, pad))
            rec_str = f" {self._kw('recursive')}" if with_c.args.get("recursive") else ""
            cte_indent = int(self.cfg.get("cte_indent", 6))
            cte_blocks: List[str] = []
            for idx, cte in enumerate(with_c.expressions):
                cte_comms = self._pop_own_comments(cte)
                al_node = cte.args.get("alias")
                al_inline_comm = ""
                if al_node is not None:
                    clean_al, al_comm = self._pop_all_comments(al_node, stop_at_compound=False)
                    if al_comm:
                        al_inline_comm = f" {al_comm.strip()}"
                    if isinstance(clean_al, exp.TableAlias) and clean_al.columns:
                        col_list_str = ", ".join(self._format_alias_node(col_id) for col_id in clean_al.columns)
                        c_header = f"{self._ident(cte.alias_or_name)}({col_list_str})"
                    else:
                        c_header = self._ident(cte.alias_or_name)
                else:
                    c_header = self._ident(cte.alias_or_name)

                cte_hdr_comm = (self._format_comment_list_lines(cte_comms, pad) + "\n") if cte_comms else ""
                mat_arg = cte.args.get("materialized")
                mat_str = ""
                if mat_arg is True:
                    mat_str = f" {self._kw('materialized')}"
                elif mat_arg is False:
                    mat_str = f" {self._kw('not materialized')}"

                c_body = self._format_query(cte.this, base_indent + cte_indent)
                if self.cfg.get("align_mode") == "left_standard":
                    prefix = f"{pad}{self._kw('with')}{rec_str} " if idx == 0 else f"{pad}"
                    close_paren = f"{pad})"
                else:
                    prefix = f"{pad}{self._kw('with')}{rec_str} " if idx == 0 else f"{pad}     "
                    close_paren = f"{pad}  )"
                cte_blocks.append(
                    f"{cte_hdr_comm}{prefix}{c_header} {self._kw('as')}{mat_str} ({al_inline_comm}\n{c_body}\n{close_paren}"
                )
            lines.append(",\n".join(cte_blocks))

        body_copy = ast.copy()
        body_copy.set("with_", None)
        body_copy.set("with", None)

        if isinstance(body_copy, (exp.Union, exp.Intersect, exp.Except)):
            u_comms = self._pop_own_comments(body_copy) + self._pop_setop_comments(body_copy.right)
            left_sql = self._format_query(body_copy.left, base_indent)
            right_sql = self._format_query(body_copy.right, base_indent)
            is_dist = body_copy.args.get("distinct", True)
            dist_sfx = " distinct" if (is_dist and self.dialect == "bigquery") else ""
            if isinstance(body_copy, exp.Intersect):
                op_base = f"intersect{dist_sfx}" if is_dist else "intersect all"
            elif isinstance(body_copy, exp.Except):
                exc_kw = "minus" if self.dialect == "oracle" else "except"
                op_base = f"{exc_kw}{dist_sfx}" if is_dist else f"{exc_kw} all"
            else:
                op_base = f"union{dist_sfx}" if is_dist else "union all"
            if body_copy.args.get("by_name"):
                op_base += " by name"
            u_kw = self._kw(op_base) + self._format_comment_list_eol(u_comms)
            lines.append(f"{left_sql}\n{pad}{u_kw}\n{right_sql}")
            lines.extend(self._format_order_limit_offset_tail(body_copy, base_indent))
            return "\n".join(lines)

        if isinstance(body_copy, exp.Select):
            lines.append(self._format_select_core(body_copy, base_indent))
            return "\n".join(lines)

        lines.append(self._apply_casing_outside_quotes(body_copy.sql(self.dialect, pretty=True)))
        return "\n".join(lines)

    def _format_select_core(self, sel: exp.Select, base_indent: int) -> str:
        lines: List[str] = []
        max_len = int(self.cfg.get("max_line_len", 100))
        pad = " " * base_indent

        sel_own_comms = self._pop_own_comments(sel)
        if sel_own_comms:
            lines.append(self._format_comment_list_lines(sel_own_comms, pad))

        sel_kw = self._align_kw("select", base_indent)

        hint_c = sel.args.get("hint")
        if hint_c:
            clean_h, h_comm = self._pop_all_comments(hint_c, stop_at_compound=False)
            sel_kw = f"{sel_kw} {self._apply_casing_outside_quotes(clean_h.sql(self.dialect))}{h_comm}"

        dist = sel.args.get("distinct")
        if dist:
            dist_comms = self._pop_own_comments(dist)
            clean_d, _ = self._pop_all_comments(dist, stop_at_compound=True)
            dist_sql = self._apply_casing_outside_quotes(clean_d.sql(self.dialect))
            if dist_comms:
                dist_sql += self._format_comment_list_inline(dist_comms)
            sel_kw = f"{sel_kw} {dist_sql}"

        limit_c = sel.args.get("limit")
        offset_c = sel.args.get("offset")
        is_tsql_top = bool(
            self.dialect == "tsql"
            and limit_c
            and limit_c.expression
            and not offset_c
        )
        if is_tsql_top:
            top_comms = self._pop_own_comments(limit_c) + self._pop_own_comments(limit_c.expression)
            clean_top_expr, _ = self._pop_all_comments(limit_c.expression, stop_at_compound=True)
            top_val = self._apply_casing_outside_quotes(clean_top_expr.sql(self.dialect)).strip()
            if not (top_val.startswith("(") and top_val.endswith(")")):
                top_val = f"({top_val})"

            lim_opts = limit_c.args.get("limit_options")
            opts_sql = ""
            if isinstance(lim_opts, exp.Expression):
                clean_lo, lo_comm = self._pop_all_comments(lim_opts, stop_at_compound=True)
                opts_raw = self._apply_casing_outside_quotes(clean_lo.sql(self.dialect)).strip()
                if opts_raw:
                    opts_sql = f" {opts_raw}"
                if lo_comm:
                    opts_sql += lo_comm
            else:
                if limit_c.args.get("percent"):
                    opts_sql += f" {self._kw('percent')}"
                if limit_c.args.get("with_ties"):
                    opts_sql += f" {self._kw('with ties')}"

            top_sql = f"{self._kw('top')} {top_val}{opts_sql}"
            if top_comms:
                top_sql += self._format_comment_list_inline(top_comms)
            sel_kw = f"{sel_kw} {top_sql}"

        first_col_nl = bool(self.cfg.get("select_first_col_newline", False))
        wrap_always = self.cfg.get("select_wrap_mode") == "always_newline"

        if first_col_nl and self.cfg.get("align_mode") == "left_standard":
            proj_indent = base_indent + 4
        else:
            proj_indent = base_indent + 7
        proj_pad = " " * proj_indent

        proj_items: List[Tuple[str, str]] = []
        has_proj_comments = False
        for p in sel.expressions:
            proj_items: List[Tuple[str, str]] = []
            has_proj_comments = False
            for idx, p in enumerate(sel.expressions):
                clean_p, p_comm = self._pop_all_comments(p, stop_at_compound=True)
                if p_comm:
                    has_proj_comments = True
                item_indent = (
                    len(sel_kw.splitlines()[-1]) + 1
                    if (idx == 0 and not first_col_nl)
                    else proj_indent
                )
                proj_items.append((self._format_expr(clean_p, item_indent), p_comm))

        proj_strs = [s for s, _ in proj_items]
        has_calc = (
            has_proj_comments
            or any(self._is_complex_projection(p) for p in sel.expressions)
            or any("\n" in s for s in proj_strs)
        )
        one_line = f"{sel_kw} {', '.join(proj_strs)}"

        if not proj_items:
            lines.append(sel_kw)
        elif not wrap_always and not first_col_nl and not has_calc and len(one_line) <= max_len:
            lines.append(one_line)
        else:
            lead_comma_pad = " " * max(0, proj_indent - 2)
            if self.cfg.get("comma_style") == "leading":
                first_s, first_c = proj_items[0]
                if first_col_nl:
                    first = f"{sel_kw}\n{proj_pad}{first_s}{first_c}"
                else:
                    first = f"{sel_kw} {first_s}{first_c}"
                rest = [f"{lead_comma_pad}, {s}{c}" for s, c in proj_items[1:]]
                lines.append("\n".join([first] + rest))
            else:
                p_lines: List[str] = []
                if first_col_nl:
                    p_lines.append(sel_kw)
                for idx, (s, c) in enumerate(proj_items):
                    comma = "," if idx < len(proj_items) - 1 else ""
                    prefix = (f"{sel_kw} " if not first_col_nl else proj_pad) if idx == 0 else proj_pad
                    p_lines.append(f"{prefix}{s}{comma}{c}")
                lines.append("\n".join(p_lines))

        from_c = sel.args.get("from_") or sel.args.get("from")
        if from_c and from_c.this:
            from_own_comms = self._pop_own_comments(from_c)
            clean_ft, ft_comm = self._pop_all_comments(from_c.this, stop_at_compound=True)
            from_hdr_comm = self._format_comment_list_inline(from_own_comms)
            lines.append(
                f"{self._align_kw('from', base_indent)}{from_hdr_comm} {self._format_table_ref(clean_ft, base_indent + 7)}{ft_comm}"
            )

        for j in sel.args.get("joins") or []:
            lines.append(self._format_join(j, base_indent))

        for lat in sel.args.get("laterals") or []:
            clean_lat, lat_comm = self._pop_all_comments(lat, stop_at_compound=True)
            lines.append(f"{pad}{self._apply_casing_outside_quotes(clean_lat.sql(self.dialect))}{lat_comm}")

        prewhere_c = sel.args.get("prewhere")
        if prewhere_c and prewhere_c.this:
            pw_comms = self._pop_own_comments(prewhere_c)
            lines.append(self._format_where_or_having("prewhere", prewhere_c.this, base_indent, pw_comms))

        where_c = sel.args.get("where")
        if where_c and where_c.this:
            w_comms = self._pop_own_comments(where_c)
            lines.append(self._format_where_or_having("where", where_c.this, base_indent, w_comms))

        start_c = sel.args.get("start")
        if start_c:
            clean_st, st_comm = self._pop_all_comments(start_c, stop_at_compound=True)
            lines.append(f"{pad}{self._apply_casing_outside_quotes(clean_st.sql(self.dialect))}{st_comm}")

        connect_c = sel.args.get("connect")
        if connect_c:
            clean_conn, conn_comm = self._pop_all_comments(connect_c, stop_at_compound=True)
            conn_s = self._apply_casing_outside_quotes(clean_conn.sql(self.dialect))
            lines.append(f"{pad}{conn_s}{conn_comm}")

        group_c = sel.args.get("group")
        group_c = sel.args.get("group")
        if group_c:
            if group_c.args.get("all"):
                clean_gc, gc_comm = self._pop_all_comments(group_c, stop_at_compound=True)
                lines.append(f"{self._align_kw('group by', base_indent)} {self._kw('all')}{gc_comm}")
            else:
                has_special_grp = any(
                    group_c.args.get(k) for k in ("grouping_sets", "cube", "rollup", "totals")
                )
                if has_special_grp:
                    clean_gc, gc_comm = self._pop_all_comments(group_c, stop_at_compound=True)
                    lines.append(f"{pad}{self._apply_casing_outside_quotes(clean_gc.sql(self.dialect))}{gc_comm}")
                elif group_c.expressions:
                    grp_comms = self._pop_own_comments(group_c)
                    lines.append(
                        self._format_group_or_order_clause("group by", group_c.expressions, base_indent,
                                                           clause_comments=grp_comms)
                    )

        having_c = sel.args.get("having")
        if having_c and having_c.this:
            h_comms = self._pop_own_comments(having_c)
            lines.append(self._format_where_or_having("having", having_c.this, base_indent, h_comms))

        qualify_c = sel.args.get("qualify")
        if qualify_c and qualify_c.this:
            q_comms = self._pop_own_comments(qualify_c)
            lines.append(self._format_where_or_having("qualify", qualify_c.this, base_indent, q_comms))

        windows_list = sel.args.get("windows") or []
        if windows_list:
            win_defs_str: List[str] = []
            for win_def in windows_list:
                clean_w, w_comm = self._pop_all_comments(win_def, stop_at_compound=True)
                w_sql = self._apply_casing_outside_quotes(clean_w.sql(self.dialect)).strip()
                w_sql = re.sub(
                    r"^(\S+)\s+over\s*\(",
                    f"\\1 {self._kw('as')} (",
                    w_sql,
                    count=1,
                    flags=re.IGNORECASE,
                )
                win_defs_str.append(f"{w_sql}{w_comm}")
            lines.append(f"{self._align_kw('window', base_indent)} " + ", ".join(win_defs_str))

        lines.extend(self._format_order_limit_offset_tail(sel, base_indent, skip_top=is_tsql_top))

        settings_list = sel.args.get("settings") or []
        if settings_list:
            s_parts: List[str] = []
            for st_item in settings_list:
                clean_st, st_comm = self._pop_all_comments(st_item, stop_at_compound=True)
                s_parts.append(f"{self._apply_casing_outside_quotes(clean_st.sql(self.dialect)).strip()}{st_comm}")
            lines.append(f"{self._align_kw('settings', base_indent)} " + ", ".join(s_parts))

        format_c = sel.args.get("format")
        if format_c:
            clean_fmt, fmt_comm = self._pop_all_comments(format_c, stop_at_compound=True)
            lines.append(
                f"{self._align_kw('format', base_indent)} {self._apply_casing_outside_quotes(clean_fmt.sql(self.dialect)).strip()}{fmt_comm}"
            )

        handled_sel = set(HANDLED_SELECT_ARGS) | {"hint", "laterals", "start", "settings", "format"}
        for arg_k, arg_val in sel.args.items():
            if arg_k in handled_sel or not arg_val:
                continue
            items = arg_val if isinstance(arg_val, list) else [arg_val]
            for it in items:
                if isinstance(it, exp.Expression):
                    clean_it, it_comm = self._pop_all_comments(it, stop_at_compound=True)
                    it_sql = self._apply_casing_outside_quotes(clean_it.sql(self.dialect)).strip()
                    if it_sql:
                        lines.append(f"{pad}{it_sql}{it_comm}")

        return "\n".join(lines)

    def _format_join(self, j: exp.Join, base_indent: int) -> str:
        pad = " " * base_indent
        j_own_comms = self._pop_own_comments(j)
        lead_comm_lines = (self._format_comment_list_lines(j_own_comms, pad) + "\n") if j_own_comms else ""

        extra_join_args = {k for k, v in j.args.items() if k not in HANDLED_JOIN_ARGS and v}
        if j.args.get("expressions") or j.args.get("match_condition") or j.args.get("pivots") or j.args.get("hints") or extra_join_args:
            clean_j, j_comm = self._pop_all_comments(j, stop_at_compound=True)
            return f"{lead_comm_lines}{pad}{self._apply_casing_outside_quotes(clean_j.sql(self.dialect)).strip()}{j_comm}"

        is_global = bool(j.args.get("global") or j.args.get("global_"))
        glob_part = "global" if is_global else ""
        side = (j.side or "").lower()
        kind = (j.kind or "").lower()
        method = (j.args.get("method") or "").lower()
        is_lat = isinstance(j.this, exp.Lateral) or (method == "lateral")

        # В T-SQL ( и Oracle 12c+) LATERAL-соединения с CROSS/OUTER записываются как CROSS APPLY / OUTER APPLY
        is_apply = bool(
            (self.dialect == "tsql" and is_lat)
            or (isinstance(j.this, exp.Lateral) and j.this.args.get("cross_apply") is not None)
        )

        if is_apply:
            apply_mod = side or kind or ("cross" if getattr(j.this, "args", {}).get("cross_apply") else "outer")
            if self.cfg.get("align_mode") == "left_standard":
                j_prefix = f"{pad}{self._kw(f'{apply_mod} apply')}"
            else:
                j_prefix = f"{pad}{self._kw(apply_mod).rjust(6)} {self._kw('apply')}"
        else:
            mod_parts = [p for p in (glob_part, method if method != "lateral" else "", side, kind) if p]
            mod_phrase = " ".join(mod_parts)

            if self.cfg.get("align_mode") == "left_standard":
                j_phrase = " ".join(p for p in [mod_phrase, "join"] if p)
                j_prefix = f"{pad}{self._kw(j_phrase)}"
            else:
                if mod_phrase:
                    j_prefix = f"{pad}{self._kw(mod_phrase).rjust(6)} {self._kw('join')}"
                else:
                    j_prefix = f"{pad}{' ' * 7}{self._kw('join')}"

            if is_lat and "lateral" not in j_prefix.lower():
                j_prefix += f" {self._kw('lateral')}"

        if isinstance(j.this, exp.Lateral):
            lat_comms = self._pop_own_comments(j.this)
            inner_q = j.this.this
            subq_al_node = None
            if isinstance(inner_q, exp.Subquery):
                subq_al_node = inner_q.args.get("alias")
                lat_comms.extend(self._pop_own_comments(inner_q))
                inner_q = inner_q.this
            al_node = j.this.args.get("alias") or subq_al_node or j.args.get("alias")
            lat_al = (
                self._format_alias_node(al_node)
                if al_node
                else self._ident(j.this.alias or j.alias or "")
            )
            if isinstance(inner_q, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
                tbl_str = (
                        self._format_subquery_block(inner_q, base_indent + 8, alias=lat_al)
                        + self._format_comment_list_eol(lat_comms)
                )
            else:
                fn_s = self._format_expr(inner_q, base_indent + 8)
                as_sep = " " if self.dialect == "oracle" else f" {self._kw('as')} "
                al_s = f"{as_sep}{lat_al}" if lat_al else ""
                tbl_str = f"{fn_s}{al_s}{self._format_comment_list_eol(lat_comms)}"
        else:
            clean_jt, jt_comm = self._pop_all_comments(j.this, stop_at_compound=True)
            tbl_str = f"{self._format_table_ref(clean_jt, base_indent + 8)}{jt_comm}"

        join_on_mode = self.cfg.get("join_on_align", "under_join")
        max_len = int(self.cfg.get("max_line_len", 100))
        on_expr = j.args.get("on")
        using_list = j.args.get("using")

        if join_on_mode == "inline" and "\n" not in tbl_str and " -- " not in tbl_str and "/*" not in tbl_str:
            if on_expr and not using_list:
                clean_on, on_comm = self._pop_all_comments(on_expr, stop_at_compound=True)
                on_inline_s = self._format_expr(clean_on, base_indent + 8)
                cand_line = f"{j_prefix} {tbl_str} {self._kw('on')} {on_inline_s}{on_comm}"
                if "\n" not in on_inline_s and len(cand_line) <= max_len:
                    return f"{lead_comm_lines}{cand_line}"
            elif using_list and not on_expr:
                u_parts: List[str] = []
                for u in using_list:
                    u_comms = self._pop_own_comments(u)
                    u_s = self._format_expr(u, base_indent + 8)
                    if u_comms:
                        u_s += self._format_comment_list_inline(u_comms)
                    u_parts.append(u_s)
                cand_u = f"{j_prefix} {tbl_str} {self._kw('using')} ({', '.join(u_parts)})"
                if len(cand_u) <= max_len:
                    return f"{lead_comm_lines}{cand_u}"

        if join_on_mode == "indent_4":
            on_prefix = f"{pad}    {self._kw('on')}"
            and_prefix = f"{pad}    {self._kw('and')}"
            or_prefix = f"{pad}    {self._kw('or')}"
            using_prefix = f"{pad}    {self._kw('using')}"
            expr_indent = base_indent + 7
            trailing_cont_indent = base_indent + 4
        elif self.cfg.get("align_mode") == "left_standard":
            join_end = len(j_prefix)
            on_prefix = f"{' ' * max(base_indent + 2, join_end - 2)}{self._kw('on')}"
            and_prefix = f"{' ' * max(base_indent + 2, join_end - 3)}{self._kw('and')}"
            or_prefix = f"{' ' * max(base_indent + 2, join_end - 2)}{self._kw('or')}"
            using_prefix = f"{' ' * max(base_indent + 2, join_end - 5)}{self._kw('using')}"
            expr_indent = join_end + 1
            trailing_cont_indent = len(on_prefix) + 1
        else:
            on_prefix = f"{pad}{' ' * 9}{self._kw('on')}"
            and_prefix = f"{pad}{' ' * 8}{self._kw('and')}"
            or_prefix = f"{pad}{' ' * 9}{self._kw('or')}"
            using_prefix = f"{pad}{' ' * 6}{self._kw('using')}"
            expr_indent = base_indent + 12
            trailing_cont_indent = len(on_prefix) + 1

        j_lines = [f"{lead_comm_lines}{j_prefix} {tbl_str}"]

        if on_expr:
            is_trailing = self.cfg.get("logic_op_style", "leading") == "trailing"
            op_cls = exp.Or if isinstance(on_expr, exp.Or) else exp.And
            op_kw = self._kw("or" if op_cls is exp.Or else "and")
            if op_cls is exp.Or and not is_trailing and not self._has_any_comments(on_expr):
                preds = [on_expr.copy()]
            else:
                preds = self._split_logic_flat(on_expr, op_cls)

            if is_trailing:
                cont_pad = " " * trailing_cont_indent
                for idx, p in enumerate(preds):
                    is_last = idx == len(preds) - 1
                    trailing_sfx = f" {op_kw}" if not is_last else ""
                    item_indent = (len(on_prefix) + 1) if idx == 0 else trailing_cont_indent
                    item_sql = self._format_predicate_item(p, item_indent, trailing_op_suffix=trailing_sfx)
                    prefix = f"{on_prefix} " if idx == 0 else cont_pad
                    j_lines.append(f"{prefix}{item_sql}")
            else:
                cont_kw_prefix = or_prefix if op_cls is exp.Or else and_prefix
                for idx, p in enumerate(preds):
                    kw_p = on_prefix if idx == 0 else cont_kw_prefix
                    item_indent = (len(kw_p) + 1) if self._is_paren_logic_group(p) else expr_indent
                    item_sql = self._format_predicate_item(p, item_indent, trailing_op_suffix="")
                    j_lines.append(f"{kw_p} {item_sql}")

        if using_list:
            u_parts = []
            for u in using_list:
                u_comms = self._pop_own_comments(u)
                u_s = self._format_expr(u, expr_indent)
                if u_comms:
                    u_s += self._format_comment_list_inline(u_comms)
                u_parts.append(u_s)
            j_lines.append(f"{using_prefix} ({', '.join(u_parts)})")

        return "\n".join(j_lines)

    @staticmethod
    def _is_paren_logic_group(node: exp.Expression) -> bool:
        if not isinstance(node, exp.Paren) or node.this is None:
            return False
        extra_args = {k for k, v in node.args.items() if k not in ("this", "comments") and v}
        if extra_args:
            return False
        return isinstance(node.this, (exp.Or, exp.And))

    @staticmethod
    def _has_any_comments(node: exp.Expression) -> bool:
        for sub in node.walk():
            comms = getattr(sub, "comments", None)
            if comms and any(c and c.replace(BLOCK_COMMENT_TAG, "").strip() for c in comms):
                return True
        return False

    def _format_logic_group_lines(self, expr: exp.Expression, inner_indent: int) -> str:
        is_trailing = self.cfg.get("logic_op_style", "leading") == "trailing"
        op_cls = exp.Or if isinstance(expr, exp.Or) else exp.And
        op_kw = self._kw("or" if op_cls is exp.Or else "and")
        parts = self._split_logic_flat(expr, op_cls)
        pad = " " * inner_indent
        lines: List[str] = []

        for idx, part in enumerate(parts):
            is_last = idx == len(parts) - 1
            if is_trailing:
                trailing_sfx = f" {op_kw}" if not is_last else ""
                item_sql = self._format_predicate_item(part, inner_indent, trailing_op_suffix=trailing_sfx)
                lines.append(f"{pad}{item_sql}")
            else:
                if idx == 0:
                    item_sql = self._format_predicate_item(part, inner_indent, trailing_op_suffix="")
                    lines.append(f"{pad}{item_sql}")
                else:
                    op_pad = " " * max(0, inner_indent - len(op_kw) - 1)
                    item_sql = self._format_predicate_item(part, inner_indent, trailing_op_suffix="")
                    lines.append(f"{op_pad}{op_kw} {item_sql}")
        return "\n".join(lines)

    def _format_predicate_item(
            self,
            pred: exp.Expression,
            item_indent: int,
            trailing_op_suffix: str = "",
    ) -> str:
        """
        Форматирует предикат и безопасно ставит trailing-оператор (and/or) строго ДО комментария.
        Для сгруппированных в скобки логических выражений (a = 1 OR b = 2) поддерживает
        многострочное форматирование с сохранением комментариев на каждой ветке.
        """
        is_trailing = self.cfg.get("logic_op_style", "leading") == "trailing"
        max_len = int(self.cfg.get("max_line_len", 100))

        if self._is_paren_logic_group(pred):
            paren_copy = pred.copy()
            paren_own_comms = self._pop_own_comments(paren_copy)
            paren_comm_eol = self._format_comment_list_eol(paren_own_comms)
            inner_has_comms = self._has_any_comments(paren_copy.this)

            should_multiline = is_trailing or inner_has_comms
            if not should_multiline:
                one_line_inner = self._format_expr(paren_copy.this, item_indent + 1)
                if "\n" in one_line_inner or (
                        item_indent + 2 + len(one_line_inner) + len(trailing_op_suffix)) > max_len:
                    should_multiline = True
                else:
                    return f"({one_line_inner}){trailing_op_suffix}{paren_comm_eol}"

            inner_indent = item_indent + 2
            inner_lines = self._format_logic_group_lines(paren_copy.this, inner_indent)
            close_pad = " " * item_indent
            return f"(\n{inner_lines}\n{close_pad}){trailing_op_suffix}{paren_comm_eol}"

        clean_p, p_comm = self._pop_all_comments(pred, stop_at_compound=True)
        expr_sql = self._format_expr(clean_p, item_indent)
        return f"{expr_sql}{trailing_op_suffix}{p_comm}"

    def _format_where_or_having(
            self,
            clause_name: str,
            expr: exp.Expression,
            base_indent: int,
            clause_comments: Optional[List[str]] = None,
    ) -> str:
        is_trailing = self.cfg.get("logic_op_style", "leading") == "trailing"
        is_left = self.cfg.get("align_mode") == "left_standard"
        op_cls = exp.Or if isinstance(expr, exp.Or) else exp.And
        op_word = "or" if op_cls is exp.Or else "and"
        op_kw = self._kw(op_word)

        if op_cls is exp.Or and not is_trailing and not self._has_any_comments(expr):
            preds = [expr.copy()]
        else:
            preds = self._split_logic_flat(expr, op_cls)

        hdr_inline = self._format_comment_list_inline(clause_comments or [])
        first_kw_aligned = self._align_kw(clause_name, base_indent)
        first_kw_with_comm = f"{first_kw_aligned}{hdr_inline}" if hdr_inline else first_kw_aligned
        first_expr_indent = len(first_kw_with_comm) + 1

        if is_trailing:
            cont_indent = (base_indent + 4) if is_left else (len(first_kw_aligned) + 1)
            cont_pad = " " * cont_indent
            out: List[str] = []
            for idx, p in enumerate(preds):
                is_last = idx == len(preds) - 1
                trailing_sfx = f" {op_kw}" if not is_last else ""
                item_indent = first_expr_indent if idx == 0 else cont_indent
                item_sql = self._format_predicate_item(p, item_indent, trailing_op_suffix=trailing_sfx)
                prefix = f"{first_kw_with_comm} " if idx == 0 else cont_pad
                out.append(f"{prefix}{item_sql}")
            return "\n".join(out)

        out = []
        for idx, p in enumerate(preds):
            kw_str = first_kw_with_comm if idx == 0 else self._align_kw(op_word, base_indent)
            item_indent = (len(kw_str) + 1) if self._is_paren_logic_group(p) else (base_indent + 7)
            item_sql = self._format_predicate_item(p, item_indent, trailing_op_suffix="")
            out.append(f"{kw_str} {item_sql}")
        return "\n".join(out)

    def _split_logic_flat(self, expr: exp.Expression, op_cls: type = exp.And) -> List[exp.Expression]:
        if isinstance(expr, op_cls):
            expr_copy = expr.copy()
            op_comms = self._pop_own_comments(expr_copy)
            left_parts = self._split_logic_flat(expr_copy.left, op_cls)
            if op_comms and left_parts:
                last_left = left_parts[-1].copy()
                existing = list(getattr(last_left, "comments", None) or [])
                last_left.comments = existing + op_comms
                left_parts[-1] = last_left
            right_parts = self._split_logic_flat(expr_copy.right, op_cls)
            return left_parts + right_parts
        return [expr.copy()]

    def _split_and_flat(self, expr: exp.Expression) -> List[exp.Expression]:
        return self._split_logic_flat(expr, exp.And)

    def _split_and_flat(self, expr: exp.Expression) -> List[exp.Expression]:
        if isinstance(expr, exp.And):
            and_comms = self._pop_own_comments(expr)
            left_copy = expr.left.copy()
            if and_comms:
                existing = list(getattr(left_copy, "comments", None) or [])
                left_copy.comments = existing + and_comms
            return self._split_and_flat(left_copy) + self._split_and_flat(expr.right)
        return [expr]


if __name__ == "__main__":
    raw_in = sys.stdin.read()
    sys.stdout.write(CustomSqlFormatter().format_script(raw_in))