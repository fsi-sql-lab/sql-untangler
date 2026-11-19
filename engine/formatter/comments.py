# Файл: engine/formatter/comments.py
# -*- coding: utf-8 -*-
"""
Модуль работы с комментариями для CustomSqlFormatter:
- Сохранение оригинального типа комментариев (/* ... */ vs -- ...).
- Защита комментариев на строках UNION / INTERSECT / EXCEPT от потери парсером sqlglot.
- Игнорирование комментариев внутри строковых литералов и долларовых строк $$...$$.
"""

import re
from typing import List, Optional, Tuple
from sqlglot import exp

BLOCK_COMMENT_TAG = "__SQLU_BLK__"
SETOP_LINE_TAG = "__SQLU_SETOP_LINE__"
SETOP_BLK_TAG = "__SQLU_SETOP_BLK__"


class SqlCommentMixin:
    @staticmethod
    def _tag_block_comments_in_sql(raw_sql: str) -> str:
        """
        1) Спасает строчные и блочные комментарии на строках UNION / INTERSECT / EXCEPT [ALL | DISTINCT] [BY NAME],
           перенося их со спец-тегом перед правым SELECT (так как парсер sqlglot теряет комментарии на токенах UNION/ALL).
        2) Помечает блочные комментарии /* ... */ (кроме хинтов /*+ ... */) тегом __SQLU_BLK__.
        """
        # 1а. Строчный комментарий после UNION / INTERSECT / EXCEPT
        sql_step1 = re.sub(
            r"(?im)^([ \t]*(?:union|intersect|except|minus)(?:[ \t]+(?:all|distinct))?(?:[ \t]+by[ \t]+name)?)[ \t]*--[ \t]*([^\n]*)$",
            rf"\1\n/*{SETOP_LINE_TAG}\2*/",
            raw_sql,
        )
        # 1б. Блочный комментарий после UNION / INTERSECT / EXCEPT
        sql_step1 = re.sub(
            r"(?im)^([ \t]*(?:union|intersect|except|minus)(?:[ \t]+(?:all|distinct))?(?:[ \t]+by[ \t]+name)?)[ \t]*/\*(?!\+)([\s\S]*?)\*/[ \t]*$",
            rf"\1\n/*{SETOP_BLK_TAG}\2*/",
            sql_step1,
        )

        if "/*" not in sql_step1:
            return sql_step1

        out: List[str] = []
        i, n = 0, len(sql_step1)
        while i < n:
            ch = sql_step1[i]
            # Однострочный комментарий --
            if ch == "-" and i + 1 < n and sql_step1[i + 1] == "-":
                j = sql_step1.find("\n", i + 2)
                if j == -1:
                    out.append(sql_step1[i:])
                    break
                out.append(sql_step1[i:j])
                i = j
                continue

            # Долларовые строки PostgreSQL $$...$$ или $tag$...$tag$
            if ch == "$":
                m_dlr = re.match(r"^\$[a-zA-Z0-9_]*\$", sql_step1[i:])
                if m_dlr:
                    tag = m_dlr.group(0)
                    end_pos = sql_step1.find(tag, i + len(tag))
                    if end_pos != -1:
                        out.append(sql_step1[i : end_pos + len(tag)])
                        i = end_pos + len(tag)
                        continue

            # Блочный комментарий /* ... */
            if ch == "/" and i + 1 < n and sql_step1[i + 1] == "*":
                j = sql_step1.find("*/", i + 2)
                if j == -1:
                    out.append(sql_step1[i:])
                    break
                inner = sql_step1[i + 2 : j]
                if inner.startswith("+") or inner.startswith(SETOP_LINE_TAG) or inner.startswith(SETOP_BLK_TAG):
                    out.append(sql_step1[i : j + 2])
                else:
                    out.append(f"/*{BLOCK_COMMENT_TAG}{inner}*/")
                i = j + 2
                continue

            # Строковые литералы и кавычки
            if ch in ("'", '"', "`"):
                q = ch
                out.append(q)
                i += 1
                while i < n:
                    out.append(sql_step1[i])
                    if sql_step1[i] == "\\" and q in ("'", '"') and i + 1 < n:
                        out.append(sql_step1[i + 1])
                        i += 2
                        continue
                    if sql_step1[i] == q:
                        if i + 1 < n and sql_step1[i + 1] == q:
                            out.append(sql_step1[i + 1])
                            i += 2
                            continue
                        i += 1
                        break
                    i += 1
                continue

            out.append(ch)
            i += 1

        return "".join(out)

    @classmethod
    def _pop_setop_comments(cls, right_node: Optional[exp.Expression]) -> List[str]:
        """
        Извлекает комментарии с тегами SETOP_LINE_TAG / SETOP_BLK_TAG из правой ветки
        оператора UNION / INTERSECT / EXCEPT и возвращает их обратно на строку оператора.
        """
        if right_node is None:
            return []

        setop_comms: List[str] = []

        def _scan_target(node: exp.Expression) -> None:
            raw_comms = getattr(node, "comments", None)
            if raw_comms:
                rem_comms: List[str] = []
                for c in raw_comms:
                    c_str = str(c or "").strip()
                    if c_str.startswith(SETOP_LINE_TAG):
                        setop_comms.append(c_str[len(SETOP_LINE_TAG):].strip())
                    elif c_str.startswith(SETOP_BLK_TAG):
                        inner_blk = c_str[len(SETOP_BLK_TAG):].strip()
                        setop_comms.append(f"{BLOCK_COMMENT_TAG} {inner_blk} ")
                    else:
                        rem_comms.append(c)
                node.comments = rem_comms if rem_comms else None

            # Если правая ветка — это составной SetOp (из-за приоритета INTERSECT над UNION),
            # комментарий текущего оператора лежит в самой левой листовой ветке (.left)
            if isinstance(node, (exp.Union, exp.Intersect, exp.Except)):
                if node.left is not None:
                    _scan_target(node.left)
                return

            if isinstance(node, (exp.Subquery, exp.Paren)) and node.this is not None:
                _scan_target(node.this)
                return

            # Проверяем также первый токен внутри Select (например колонки/таблицу), если sqlglot повесил коммент туда
            for child in node.iter_expressions():
                if isinstance(child, (exp.Subquery, exp.Union, exp.Intersect, exp.Except)):
                    continue
                _scan_target(child)

        _scan_target(right_node)
        return setop_comms

    @staticmethod
    def _untag_leftover_block_comments(sql_text: str) -> str:
        out = sql_text
        if BLOCK_COMMENT_TAG in out:
            out = re.sub(
                rf"/\*\s*{BLOCK_COMMENT_TAG}(.*?)\*/",
                r"/*\1*/",
                out,
                flags=re.DOTALL,
            )
            out = re.sub(
                rf"--\s*{BLOCK_COMMENT_TAG}([^\n]*)",
                r"/*\1*/",
                out,
            )
            out = out.replace(BLOCK_COMMENT_TAG, "")
        if SETOP_LINE_TAG in out:
            out = re.sub(rf"{SETOP_LINE_TAG}[ \t]*", "", out)
        if SETOP_BLK_TAG in out:
            out = re.sub(rf"--[ \t]*{SETOP_BLK_TAG}[ \t]*([^\n]*)", r"/* \1 */", out)
            out = re.sub(rf"{SETOP_BLK_TAG}[ \t]*", "", out)
        return out

    @staticmethod
    def _render_single_comment_token(raw_c: str, force_block: bool = False) -> str:
        c = raw_c.replace("\n", " ")
        if c.startswith(BLOCK_COMMENT_TAG):
            inner = c[len(BLOCK_COMMENT_TAG) :]
            return f"/*{inner}*/"
        c_strip = c.strip()
        if force_block:
            return f"/* {c_strip} */"
        return f"-- {c_strip}"

    @classmethod
    def _format_comment_list_eol(cls, comments: List[str]) -> str:
        valid = [c for c in comments if c and c.replace(BLOCK_COMMENT_TAG, "").strip()]
        if not valid:
            return ""
        parts: List[str] = []
        for idx, c in enumerate(valid):
            is_last = idx == len(valid) - 1
            parts.append(cls._render_single_comment_token(c, force_block=not is_last))
        return " " + " ".join(parts)

    @classmethod
    def _format_comment_list_inline(cls, comments: List[str]) -> str:
        valid = [c for c in comments if c and c.replace(BLOCK_COMMENT_TAG, "").strip()]
        if not valid:
            return ""
        parts = [cls._render_single_comment_token(c, force_block=True) for c in valid]
        return " " + " ".join(parts)

    @classmethod
    def _format_comment_list_lines(cls, comments: List[str], pad: str = "") -> str:
        valid = [c for c in comments if c and c.replace(BLOCK_COMMENT_TAG, "").strip()]
        if not valid:
            return ""
        return "\n".join(f"{pad}{cls._render_single_comment_token(c, force_block=False)}" for c in valid)

    @staticmethod
    def _pop_own_comments(node: Optional[exp.Expression]) -> List[str]:
        if node is None or not getattr(node, "comments", None):
            return []
        res = [c for c in node.comments if c and c.replace(BLOCK_COMMENT_TAG, "").strip()]
        node.comments = None
        return res

    @classmethod
    def _pop_all_comments(
            cls,
            node: Optional[exp.Expression],
            stop_at_compound: bool = True,
    ) -> Tuple[Optional[exp.Expression], str]:
        if node is None:
            return None, ""
        cloned = node.copy()
        collected: List[str] = []

        def _walk_collect(curr: exp.Expression, is_root: bool = False) -> None:
            if getattr(curr, "comments", None):
                for c in curr.comments:
                    if c and c.replace(BLOCK_COMMENT_TAG, "").strip():
                        collected.append(c)
                curr.comments = None

            if stop_at_compound and isinstance(curr, exp.Case):
                return

            if stop_at_compound and isinstance(curr, exp.Subquery):
                al_node = curr.args.get("alias")
                if isinstance(al_node, exp.Expression):
                    _walk_collect(al_node, is_root=False)
                return

            for child in curr.iter_expressions():
                _walk_collect(child, is_root=False)

        _walk_collect(cloned, is_root=True)
        return cloned, cls._format_comment_list_eol(collected)