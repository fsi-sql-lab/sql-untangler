# Файл: tests/test_dialects_and_ui_contracts.py
# -*- coding: utf-8 -*-
"""
Тесты семантического адаптера диалектов (engine/core/dialect_adapter.py),
междиалектной транспиляции и контрактов JavaScript-фронтенда (static/js/).
"""

import os
import re
import unittest
from collections import Counter
from engine.core.graph_engine import SQLUntanglerEngine
from engine.detective.detective_engine import SQLDetectiveEngine
import shutil
import subprocess

class TestDialectsAndUiContracts(unittest.TestCase):
    def setUp(self) -> None:
        self.eng = SQLUntanglerEngine(dialect="postgres")

    def test_dialect_adapter_oracle_tsql_postgres_clickhouse_semantics(self) -> None:
        """
        Проверка семантического адаптера диалектов:
        1) Oracle: пустая строка '' в INSERT равна NULL (срабатывает NVL/NVL2).
        2) MS SQL (tsql) vs Postgres: разный порядок NULL в ROW_NUMBER() OVER (ORDER BY score DESC).
        3) Postgres: целочисленное деление 5 / 2 даёт 2 без мутации пользовательского SQL.
        4) ClickHouse: комбинаторы countIf и sumIf выполняются в DuckDB.
        """
        self.eng.set_sql_dialect("oracle")
        st_ora = self.eng.sync_script_text("""
            CREATE TABLE ora_items (id INT, title VARCHAR(50));
            INSERT INTO ora_items (id, title) VALUES (1, '');
            SELECT id, NVL(title, 'was_null') AS clean_title, NVL2(title, 'has_val', 'no_val') AS flag
            FROM ora_items;
        """)
        ora_rows = st_ora["execution"]["result_query"]["rows"]
        self.assertEqual(len(ora_rows), 1)
        self.assertEqual(ora_rows[0]["clean_title"], "was_null")
        self.assertEqual(ora_rows[0]["flag"], "no_val")

        win_sql = """
            CREATE TABLE scores (item_id INT, grp INT, score INT);
            INSERT INTO scores (item_id, grp, score) VALUES (1, 10, NULL), (2, 10, 500);
            WITH ranked AS (
                SELECT item_id, grp, score,
                       ROW_NUMBER() OVER (PARTITION BY grp ORDER BY score DESC) AS rn
                FROM scores
            )
            SELECT item_id, score FROM ranked WHERE rn = 1;
        """
        self.eng.set_sql_dialect("postgres")
        st_pg = self.eng.sync_script_text(win_sql)
        self.assertEqual(st_pg["execution"]["result_query"]["rows"][0]["item_id"], 1)

        self.eng.set_sql_dialect("tsql")
        st_tsql = self.eng.sync_script_text(win_sql)
        self.assertEqual(st_tsql["execution"]["result_query"]["rows"][0]["item_id"], 2)

        self.eng.set_sql_dialect("postgres")
        st_div = self.eng.sync_script_text("SELECT 5 / 2 AS half_val;")
        self.assertEqual(st_div["execution"]["result_query"]["rows"][0]["half_val"], 2)
        self.assertNotIn("trunc", st_div["queries"]["result_query"].lower())

        self.eng.set_sql_dialect("clickhouse")
        st_ch = self.eng.sync_script_text("""
            CREATE TABLE ch_events (id INT, amount INT);
            INSERT INTO ch_events (id, amount) VALUES (1, 50), (2, 200), (3, 300);
            SELECT countIf(amount > 100) AS high_cnt, sumIf(amount, amount > 100) AS high_sum
            FROM ch_events;
        """)
        ch_row = st_ch["execution"]["result_query"]["rows"][0]
        self.assertEqual(ch_row["high_cnt"], 2)
        self.assertEqual(ch_row["high_sum"], 500)

    def test_postgres_generate_series_and_oracle_connect_by_level(self) -> None:
        """
        1) PostgreSQL: 'select 1 from generate_series(1, 10) as t' выполняется в DuckDB (10 строк).
        2) Oracle: 'select 1 from dual connect by level < 10' сохраняет CONNECT BY и помечает unsupported_sandbox.
        """
        self.eng.set_sql_dialect("postgres")
        st_pg = self.eng.sync_script_text("select 1 as val from generate_series(1, 10) as t;")
        self.assertIsNone(st_pg["execution"]["result_query"]["error"])
        self.assertEqual(st_pg["execution"]["result_query"]["count"], 10)

        self.eng.set_sql_dialect("oracle")
        st_ora = self.eng.sync_script_text("select 1 as val from dual connect by level < 10;")
        self.assertIn("connect by", st_ora["queries"]["result_query"].lower())
        self.assertTrue(st_ora["execution"]["result_query"]["unsupported_sandbox"])
        self.assertIn("Не поддерживается песочницей DuckDB", st_ora["execution"]["result_query"]["error"])

    def test_lossless_clauses_and_cross_dialect_transpilation(self) -> None:
        """
        Проверка сохранения USING, WINDOW, OFFSET, ClickHouse PREWHERE, PostgreSQL DISTINCT ON
        и транспиляции в Oracle / MS SQL (T-SQL).
        """
        self.eng.set_sql_dialect("postgres")
        sql = """
        CREATE TABLE a (id INT, val INT);
        CREATE TABLE b (id INT, name VARCHAR);
        INSERT INTO a (id, val) VALUES (1, 10), (2, 20), (3, 30);
        INSERT INTO b (id, name) VALUES (1, 'one'), (2, 'two'), (3, 'three');

        SELECT a.id, a.val, b.name, SUM(a.val) OVER w AS running_sum
        FROM a
        INNER JOIN b USING (id)
        WINDOW w AS (ORDER BY a.id)
        ORDER BY a.id
        LIMIT 2 OFFSET 1;
        """
        st = self.eng.sync_script_text(sql)
        formatted_q = st["queries"]["result_query"].lower()
        self.assertIn("using (id)", formatted_q)
        self.assertIn("window w as", formatted_q)
        self.assertIn("offset 1", formatted_q)
        self.assertEqual(st["execution"]["result_query"]["count"], 2)
        self.assertEqual(st["execution"]["result_query"]["rows"][0]["id"], 2)

        self.eng.set_sql_dialect("clickhouse")
        ch_sql = """
        CREATE TABLE a (id INT, val INT);
        INSERT INTO a (id, val) VALUES (1, 10), (2, 20), (3, 30);
        SELECT id FROM a PREWHERE val > 10 WHERE id > 0;
        """
        st_ch = self.eng.sync_script_text(ch_sql)
        self.assertIn("prewhere", st_ch["queries"]["result_query"].lower())
        self.assertEqual(st_ch["execution"]["result_query"]["count"], 2)

        st_upd = self.eng.sync_script_text("UPDATE a SET val = 99 WHERE id = 1;")
        self.assertEqual(st_upd["script_outline"][0]["badge"], "🚫 НЕ ПОДДЕРЖИВАЕТСЯ")

        self.eng.set_sql_dialect("oracle")
        self.eng.sync_script_text("SELECT id, NVL(name, 'empty') AS clean_name FROM users;")
        transpiled = self.eng.transpile_final_script("postgres", hide_ddl=True)
        self.assertIn("coalesce(name, 'empty')", transpiled["final_sql"].lower())

        self.eng.set_sql_dialect("postgres")
        self.eng.sync_script_text("SELECT DISTINCT ON (a) a, b FROM t ORDER BY a, b;")
        ora_out = self.eng.transpile_final_script("oracle", hide_ddl=True)["final_sql"].lower()
        tsql_out = self.eng.transpile_final_script("tsql", hide_ddl=True)["final_sql"].lower()
        self.assertIn("row_number() over (partition by a order by a, b)", " ".join(ora_out.split()))
        self.assertIn("where _row_number = 1", tsql_out)

    def test_strict_dialect_rejects_dblink_in_postgres_and_marks_unsupported_sandbox_in_oracle_and_clickhouse(self) -> None:
        """
        Проверка строгой валидации диалектов для Oracle @dbl и ClickHouse FINAL / SAMPLE / WITH TOTALS.
        """
        self.eng.set_sql_dialect("postgres")
        st_pg = self.eng.sync_script_text("select * from schm.tab@dbl;")
        self.assertEqual(st_pg["script_outline"][0]["kind"], "error")
        self.assertIn("@dbl", st_pg["script_outline"][0]["subtitle"])

        self.eng.set_sql_dialect("oracle")
        st_ora = self.eng.sync_script_text("select * from schm.tab@dbl;")
        self.assertEqual(st_ora["script_outline"][0]["kind"], "mart")
        self.assertIn("@dbl", st_ora["queries"]["result_query"].lower())
        self.assertTrue(st_ora["execution"]["result_query"]["unsupported_sandbox"])

        self.eng.set_sql_dialect("clickhouse")
        ch_sql = """
        WITH base AS (
            SELECT user_id, count() AS cnt
            FROM events FINAL
            SAMPLE 0.1
            PREWHERE dt >= '2026-01-01'
            WHERE status = 1
            GROUP BY user_id WITH TOTALS
        )
        SELECT * FROM base;
        """
        st_ch = self.eng.sync_script_text(ch_sql)
        self.assertTrue(st_ch["execution"]["result_query::cte::base"]["unsupported_sandbox"])
        st_unrolled = self.eng.unroll_cte("result_query", "base")
        q_base_low = st_unrolled["queries"]["base"].lower()
        self.assertIn("final", q_base_low)
        self.assertIn("prewhere", q_base_low)
        self.assertIn("with totals", q_base_low)

    @staticmethod
    def _validate_js_syntax_and_brackets_pure_python(js_code: str, filename: str = "") -> list:
        """
        Лексер-валидатор JavaScript на чистом Python (без Node.js):
        1) Проверяет точный баланс и правильную парность скобок (), {}, [] (включая вложенные ${...} в шаблонах).
        2) Проверяет отсутствие незакрытых кавычек ('...', "..."), шаблонных строк (`...`) и комментариев (/* ... */).
        3) Проверяет отсутствие случайных ключевых слов Python (True, False, None, elif) в JS-коде.
        """
        errors = []
        mode_stack = [("code", 1)]
        bracket_stack = []
        matching_open = {")": "(", "}": "{", "]": "["}
        forbidden_py_words = {"True", "False", "None", "elif"}

        prev_sig_char = ";"
        line_num = 1
        i = 0
        n = len(js_code)

        while i < n:
            top_mode, _ = mode_stack[-1]
            ch = js_code[i]

            if top_mode == "template":
                if ch == "\n":
                    line_num += 1
                    i += 1
                    continue
                if ch == "\\":
                    if i + 1 < n and js_code[i + 1] == "\n":
                        line_num += 1
                    i += 2
                    continue
                if ch == "$" and i + 1 < n and js_code[i + 1] == "{":
                    mode_stack.append(("template_expr", line_num))
                    bracket_stack.append(("${", line_num))
                    prev_sig_char = "{"
                    i += 2
                    continue
                if ch == "`":
                    mode_stack.pop()
                    prev_sig_char = "`"
                    i += 1
                    continue
                i += 1
                continue

            if ch == "\n":
                line_num += 1
                i += 1
                continue

            if ch.isspace():
                i += 1
                continue

            if ch == "/" and i + 1 < n and js_code[i + 1] == "/":
                i += 2
                while i < n and js_code[i] != "\n":
                    i += 1
                continue

            if ch == "/" and i + 1 < n and js_code[i + 1] == "*":
                start_line = line_num
                i += 2
                closed = False
                while i + 1 < n:
                    if js_code[i] == "\n":
                        line_num += 1
                    if js_code[i] == "*" and js_code[i + 1] == "/":
                        closed = True
                        i += 2
                        break
                    i += 1
                if not closed:
                    errors.append(f"{filename}:{start_line}: Незакрытый комментарий /*")
                    break
                continue

            if ch == "/" and prev_sig_char in "=(,:[!&|?{};~+-*^%<>":
                i += 1
                in_char_class = False
                while i < n and js_code[i] != "\n":
                    if js_code[i] == "\\":
                        i += 2
                        continue
                    if js_code[i] == "[":
                        in_char_class = True
                    elif js_code[i] == "]":
                        in_char_class = False
                    elif js_code[i] == "/" and not in_char_class:
                        i += 1
                        break
                    i += 1
                prev_sig_char = "/"
                continue

            if ch in ("'", '"'):
                quote = ch
                start_line = line_num
                i += 1
                closed = False
                while i < n:
                    if js_code[i] == "\\":
                        if i + 1 < n and js_code[i + 1] == "\n":
                            line_num += 1
                        i += 2
                        continue
                    if js_code[i] == "\n":
                        errors.append(f"{filename}:{start_line}: Незакрытая строка {quote} на строке {start_line}")
                        line_num += 1
                        i += 1
                        closed = True
                        break
                    if js_code[i] == quote:
                        closed = True
                        i += 1
                        break
                    i += 1
                if not closed:
                    errors.append(f"{filename}:{start_line}: Незакрытая кавычка {quote}")
                prev_sig_char = quote
                continue

            if ch == "`":
                mode_stack.append(("template", line_num))
                i += 1
                continue

            if ch in ("(", "{", "["):
                bracket_stack.append((ch, line_num))
                if ch == "{":
                    mode_stack.append(("code_brace", line_num))
                prev_sig_char = ch
                i += 1
                continue

            if ch in (")", "}", "]"):
                if not bracket_stack:
                    errors.append(f"{filename}:{line_num}: Лишняя закрывающая скобка '{ch}'")
                else:
                    open_ch, open_line = bracket_stack.pop()
                    if ch == "}" and open_ch == "${":
                        if len(mode_stack) > 1 and mode_stack[-1][0] == "template_expr":
                            mode_stack.pop()
                        prev_sig_char = "}"
                        i += 1
                        continue
                    expected_open = matching_open[ch]
                    if open_ch != expected_open:
                        errors.append(
                            f"{filename}:{line_num}: Несовпадение скобок: открыта '{open_ch}' на стр. {open_line}, а закрыта '{ch}' на стр. {line_num}"
                        )
                    if ch == "}" and len(mode_stack) > 1 and mode_stack[-1][0] == "code_brace":
                        mode_stack.pop()
                prev_sig_char = ch
                i += 1
                continue

            if ch.isalpha() or ch in ("_", "$"):
                start = i
                i += 1
                while i < n and (js_code[i].isalnum() or js_code[i] in ("_", "$")):
                    i += 1
                word = js_code[start:i]
                if word in forbidden_py_words and prev_sig_char != ".":
                    errors.append(f"{filename}:{line_num}: В JS-коде встретилось Python-слово '{word}'")
                prev_sig_char = word[-1]
                continue

            prev_sig_char = ch
            i += 1

        if len(mode_stack) > 1 and mode_stack[-1][0] == "template":
            errors.append(f"{filename}:{mode_stack[-1][1]}: Незакрытая шаблонная строка `")

        for open_ch, open_line in bracket_stack:
            errors.append(f"{filename}:{open_line}: Незакрытая скобка '{open_ch}', открытая на стр. {open_line}")

        return errors

    @staticmethod
    def _find_duplicate_const_let_in_js_scopes(js_code: str) -> list:
        """
        Статический анализатор областей видимости JavaScript на чистом Python (без Node.js):
        отлавливает повторное объявление 'const X' или 'let X' внутри одного блока { ... }
        с учётом отдельных областей видимости заголовков циклов for (let i = ...).
        """
        mode_stack = ["code"]
        scope_stack = [set()]
        paren_stack = []
        expect_for_paren = False
        prev_sig_char = ";"
        duplicates = []

        i = 0
        n = len(js_code)

        while i < n:
            top_mode = mode_stack[-1]

            if top_mode == "template":
                ch = js_code[i]
                if ch == "\\":
                    i += 2
                    continue
                if ch == "$" and i + 1 < n and js_code[i + 1] == "{":
                    mode_stack.append("template_expr")
                    scope_stack.append(set())
                    prev_sig_char = "{"
                    i += 2
                    continue
                if ch == "`":
                    mode_stack.pop()
                    prev_sig_char = "`"
                    i += 1
                    continue
                i += 1
                continue

            ch = js_code[i]

            if ch.isspace():
                i += 1
                continue

            if ch == "/" and i + 1 < n and js_code[i + 1] == "/":
                i += 2
                while i < n and js_code[i] != "\n":
                    i += 1
                continue

            if ch == "/" and i + 1 < n and js_code[i + 1] == "*":
                i += 2
                while i + 1 < n and not (js_code[i] == "*" and js_code[i + 1] == "/"):
                    i += 1
                i += 2
                continue

            if ch == "/" and prev_sig_char in "=(,:[!&|?{};~+-*^%<>":
                i += 1
                in_char_class = False
                while i < n and js_code[i] != "\n":
                    if js_code[i] == "\\":
                        i += 2
                        continue
                    if js_code[i] == "[":
                        in_char_class = True
                    elif js_code[i] == "]":
                        in_char_class = False
                    elif js_code[i] == "/" and not in_char_class:
                        i += 1
                        break
                    i += 1
                prev_sig_char = "/"
                continue

            if ch in ("'", '"'):
                quote = ch
                i += 1
                while i < n:
                    if js_code[i] == "\\":
                        i += 2
                        continue
                    if js_code[i] == quote:
                        i += 1
                        break
                    i += 1
                prev_sig_char = quote
                continue

            if ch == "`":
                mode_stack.append("template")
                i += 1
                continue

            if ch == "(":
                if expect_for_paren:
                    paren_stack.append("for_paren")
                    scope_stack.append(set())
                    expect_for_paren = False
                else:
                    paren_stack.append("normal")
                prev_sig_char = "("
                i += 1
                continue

            if ch == ")":
                if paren_stack:
                    p_kind = paren_stack.pop()
                    if p_kind == "for_paren" and len(scope_stack) > 1:
                        scope_stack.pop()
                prev_sig_char = ")"
                i += 1
                continue

            if ch == "{":
                expect_for_paren = False
                mode_stack.append("code_brace")
                scope_stack.append(set())
                prev_sig_char = "{"
                i += 1
                continue

            if ch == "}":
                expect_for_paren = False
                if len(scope_stack) > 1:
                    scope_stack.pop()
                if len(mode_stack) > 1 and mode_stack[-1] in ("code_brace", "template_expr"):
                    mode_stack.pop()
                prev_sig_char = "}"
                i += 1
                continue

            if ch.isalpha() or ch in ("_", "$"):
                start = i
                i += 1
                while i < n and (js_code[i].isalnum() or js_code[i] in ("_", "$")):
                    i += 1
                word = js_code[start:i]

                if word == "for" and prev_sig_char != ".":
                    expect_for_paren = True
                elif word in ("const", "let") and prev_sig_char != ".":
                    while i < n and js_code[i].isspace():
                        i += 1
                    if i < n and (js_code[i].isalpha() or js_code[i] in ("_", "$")):
                        v_start = i
                        i += 1
                        while i < n and (js_code[i].isalnum() or js_code[i] in ("_", "$")):
                            i += 1
                        var_name = js_code[v_start:i]
                        cur_scope = scope_stack[-1]
                        if var_name in cur_scope:
                            duplicates.append(var_name)
                        else:
                            cur_scope.add(var_name)
                prev_sig_char = word[-1]
                continue

            prev_sig_char = ch
            i += 1

        return duplicates

    @staticmethod
    def _strip_js_non_code_preserving_lines(js_code: str) -> str:
        """
        Заменяет комментарии, строковые литералы, regex-литералы и текстовые части шаблонов пробелами
        (сохраняя переносы строк и JS-выражения внутри `${...}`), чтобы статический анализ объектов
        и вызовов `this.method()` никогда не срабатывал на строках/HTML-шаблонах.
        """
        out = []
        mode_stack = ["code"]
        prev_sig_char = ";"
        prev_word = ""
        regex_prev_words = {"return", "case", "typeof", "void", "in", "of", "throw", "else", "do", "new"}
        i, n = 0, len(js_code)

        def _push_masked(seg: str) -> None:
            for c in seg:
                out.append("\n" if c == "\n" else " ")

        while i < n:
            ch = js_code[i]
            top_mode = mode_stack[-1]

            if top_mode == "template":
                if ch == "\\":
                    _push_masked(js_code[i: i + 2])
                    i += 2
                    continue
                if ch == "$" and i + 1 < n and js_code[i + 1] == "{":
                    mode_stack.append("template_expr")
                    out.append("  ")
                    prev_sig_char = "{"
                    prev_word = ""
                    i += 2
                    continue
                if ch == "`":
                    mode_stack.pop()
                    out.append(" ")
                    prev_sig_char = "`"
                    prev_word = ""
                    i += 1
                    continue
                out.append("\n" if ch == "\n" else " ")
                i += 1
                continue

            if ch == "/" and i + 1 < n and js_code[i + 1] == "/":
                j = js_code.find("\n", i + 2)
                if j == -1:
                    _push_masked(js_code[i:])
                    break
                _push_masked(js_code[i:j])
                i = j
                continue

            if ch == "/" and i + 1 < n and js_code[i + 1] == "*":
                j = js_code.find("*/", i + 2)
                if j == -1:
                    _push_masked(js_code[i:])
                    break
                _push_masked(js_code[i: j + 2])
                i = j + 2
                continue

            if ch == "/" and (prev_sig_char in "=(,:[!&|?{};~+-*^%<>" or prev_word in regex_prev_words):
                start = i
                i += 1
                in_cls = False
                while i < n and js_code[i] != "\n":
                    if js_code[i] == "\\":
                        i += 2
                        continue
                    if js_code[i] == "[":
                        in_cls = True
                    elif js_code[i] == "]":
                        in_cls = False
                    elif js_code[i] == "/" and not in_cls:
                        i += 1
                        while i < n and js_code[i].isalpha():
                            i += 1
                        break
                    i += 1
                _push_masked(js_code[start:i])
                prev_sig_char = "/"
                prev_word = ""
                continue

            if ch in ("'", '"'):
                quote = ch
                start = i
                i += 1
                while i < n:
                    if js_code[i] == "\\":
                        i += 2
                        continue
                    if js_code[i] == quote:
                        i += 1
                        break
                    if js_code[i] == "\n":
                        break
                    i += 1
                _push_masked(js_code[start:i])
                prev_sig_char = quote
                prev_word = ""
                continue

            if ch == "`":
                mode_stack.append("template")
                out.append(" ")
                i += 1
                continue

            if ch == "{":
                mode_stack.append("code_brace")
                out.append("{")
                prev_sig_char = "{"
                prev_word = ""
                i += 1
                continue

            if ch == "}":
                if len(mode_stack) > 1 and mode_stack[-1] == "template_expr":
                    mode_stack.pop()
                    out.append(" ")
                else:
                    if len(mode_stack) > 1 and mode_stack[-1] == "code_brace":
                        mode_stack.pop()
                    out.append("}")
                prev_sig_char = "}"
                prev_word = ""
                i += 1
                continue

            if ch.isalpha() or ch in ("_", "$"):
                start = i
                i += 1
                while i < n and (js_code[i].isalnum() or js_code[i] in ("_", "$")):
                    i += 1
                w = js_code[start:i]
                out.append(w)
                prev_sig_char = w[-1]
                prev_word = w
                continue

            out.append(ch)
            if not ch.isspace():
                prev_sig_char = ch
                prev_word = ""
            i += 1

        return "".join(out)

    @classmethod
    def _audit_js_module_objects(cls, js_files_map: dict) -> tuple:
        """
        Кросс-файловый аудит модулей `window.<Mod> = { ... }` и `Object.assign(window.<Mod>, { ... })`:
        1) Ловит дублирующиеся ключи/методы внутри одного объекта И при слиянии миксинов одного модуля.
        2) Ловит вызовы несуществующих `this.method()` внутри методов модуля (игнорируя вложенные `function(...)` и DOM-методы).
        """
        dom_and_builtin_methods = {
            "getAttribute", "setAttribute", "removeAttribute", "focus", "blur", "select",
            "click", "closest", "querySelector", "querySelectorAll", "addEventListener",
            "removeEventListener", "dispatchEvent", "scrollIntoView", "getBoundingClientRect",
            "setSelectionRange", "toString", "valueOf", "hasOwnProperty", "call", "apply",
            "bind", "submit", "reset", "remove", "appendChild", "insertBefore", "contains",
            "matches", "getContext",
        }
        mod_header_rx = re.compile(
            r"(?:window\.([A-Z][a-zA-Z0-9_$]*)\s*=\s*(?:Object\.assign\s*\(\s*(?:window\.)?[A-Z][a-zA-Z0-9_$]*\s*\|\|\s*\{\s*\}\s*,\s*)?\{|"
            r"Object\.assign\s*\(\s*(?:window\.)?([A-Z][a-zA-Z0-9_$]*)\s*,\s*\{)"
        )

        defined_keys_by_mod = {}
        key_origin_by_mod = {}
        duplicate_key_errors = []
        this_calls_to_check = []
        stripped_by_file = {}

        for fname, raw_code in js_files_map.items():
            stripped = cls._strip_js_non_code_preserving_lines(raw_code)
            stripped_by_file[fname] = stripped

            for m in mod_header_rx.finditer(stripped):
                mod_name = m.group(1) or m.group(2)
                brace_start = m.end() - 1

                # Ищем парную закрывающую '}' объекта модуля
                depth = 0
                brace_end = -1
                for pos in range(brace_start, len(stripped)):
                    c = stripped[pos]
                    if c == "{":
                        depth += 1
                    elif c == "}":
                        depth -= 1
                        if depth == 0:
                            brace_end = pos
                            break
                if brace_end == -1:
                    continue

                body = stripped[brace_start + 1: brace_end]
                base_line = stripped.count("\n", 0, brace_start) + 1
                defined_keys_by_mod.setdefault(mod_name, set())
                key_origin_by_mod.setdefault(mod_name, {})

                # 1. Извлекаем все ключи/методы ровно на глубине 0 внутри тела `{ ... }`
                cur_depth = 0
                paren_depth = 0
                brack_depth = 0
                expect_key = True
                j = 0
                bn = len(body)

                while j < bn:
                    ch = body[j]
                    if ch in " \t\r\n":
                        j += 1
                        continue
                    if cur_depth == 0 and paren_depth == 0 and brack_depth == 0:
                        if ch == ",":
                            expect_key = True
                            j += 1
                            continue
                        if expect_key:
                            m_prop = re.match(
                                r"(?:async\s+|get\s+|set\s+)?([a-zA-Z_$][a-zA-Z0-9_$]*)\s*(?=(?:\(|\:))",
                                body[j:],
                            )
                            if m_prop:
                                k_name = m_prop.group(1)
                                line_no = base_line + body.count("\n", 0, j)
                                if k_name in key_origin_by_mod[mod_name]:
                                    prev_loc = key_origin_by_mod[mod_name][k_name]
                                    duplicate_key_errors.append(
                                        f"Дублирующийся ключ/метод '{mod_name}.{k_name}' в {fname}:{line_no} (уже объявлен в {prev_loc})"
                                    )
                                else:
                                    key_origin_by_mod[mod_name][k_name] = f"{fname}:{line_no}"
                                defined_keys_by_mod[mod_name].add(k_name)
                                expect_key = False
                                j += m_prop.end()
                                continue
                    if ch == "{":
                        cur_depth += 1
                    elif ch == "}":
                        cur_depth -= 1
                        if cur_depth == 0 and paren_depth == 0 and brack_depth == 0:
                            expect_key = True
                    elif ch == "(":
                        paren_depth += 1
                    elif ch == ")":
                        paren_depth -= 1
                    elif ch == "[":
                        brack_depth += 1
                    elif ch == "]":
                        brack_depth -= 1
                    j += 1

                # 2. Собираем динамические присваивания `this.prop =` внутри модуля
                for assign_m in re.finditer(r"\bthis\.([a-zA-Z_$][a-zA-Z0-9_$]*)\s*=(?!=)", body):
                    defined_keys_by_mod[mod_name].add(assign_m.group(1))

                # 3. Собираем вызовы `this.method(` вне вложенных `function(...) { ... }`
                in_fn_depths = []
                b_depth = 0
                k = 0
                while k < bn:
                    c = body[k]
                    if c == "{":
                        b_depth += 1
                        k += 1
                        continue
                    if c == "}":
                        if in_fn_depths and in_fn_depths[-1] == b_depth:
                            in_fn_depths.pop()
                        b_depth = max(0, b_depth - 1)
                        k += 1
                        continue
                    if c.isalpha() or c in ("_", "$"):
                        st = k
                        k += 1
                        while k < bn and (body[k].isalnum() or body[k] in ("_", "$")):
                            k += 1
                        w = body[st:k]
                        if w == "function":
                            next_brace = body.find("{", k)
                            if next_brace != -1:
                                in_fn_depths.append(b_depth + 1)
                        elif w == "this" and not in_fn_depths:
                            m_call = re.match(r"\s*\.\s*([a-zA-Z_$][a-zA-Z0-9_$]*)\s*\(", body[k:])
                            if m_call:
                                fn_called = m_call.group(1)
                                if fn_called not in dom_and_builtin_methods:
                                    line_no = base_line + body.count("\n", 0, st)
                                    this_calls_to_check.append((mod_name, fn_called, fname, line_no))
                        continue
                    k += 1

        # Собираем внешние присваивания `Mod.prop = ...` / `window.Mod.prop = ...`
        for stripped in stripped_by_file.values():
            for mod_name in defined_keys_by_mod:
                for ext_m in re.finditer(
                        rf"\b(?:window\.)?{re.escape(mod_name)}\.([a-zA-Z_$][a-zA-Z0-9_$]*)\s*=(?!=)",
                        stripped,
                ):
                    defined_keys_by_mod[mod_name].add(ext_m.group(1))

        missing_this_errors = []
        for mod_name, fn_called, fname, line_no in this_calls_to_check:
            if fn_called not in defined_keys_by_mod.get(mod_name, set()):
                missing_this_errors.append(
                    f"{fname}:{line_no}: вызов несуществующего метода 'this.{fn_called}()' в модуле window.{mod_name}"
                )

        return duplicate_key_errors, missing_this_errors

    def test_frontend_js_contracts_and_no_duplicate_methods(self) -> None:
        """
        Автоматическое тестирование JavaScript-фронтенда:
        1) Проверяет синтаксис всех .js файлов через 'node --check' (если установлен Node.js).
        2) Проверяет отсутствие повторных объявлений 'const / let' в одной области видимости { ... }.
        3) Проверяет отсутствие дублирующихся методов верхнего уровня во всех .js модулях.
        4) Проверяет контракты UI в static/index.html и static/js/.
        """
        import shutil
        import subprocess

        self.eng.set_sql_dialect("postgres")
        self.eng.sync_script_text("""
            CREATE TABLE orders (order_id INT, status VARCHAR);
            INSERT INTO orders VALUES (101, 'OK');
            SELECT order_id, status FROM orders WHERE status = 'OK';
            """)
        det = SQLDetectiveEngine(self.eng)

        res_ok = det.run_tool("why_no_data", {"target_node": "result_query", "condition": "WHERE order_id = 101;"})
        self.assertIn("ЕСТЬ", res_ok["verdict"])

        with self.assertRaises(ValueError) as ctx_col:
            det.run_tool("why_no_data", {"target_node": "result_query", "condition": "order_id"})
        self.assertIn("только имя поля", str(ctx_col.exception))

        with self.assertRaises(ValueError) as ctx_inc:
            det.run_tool("why_no_data", {"target_node": "result_query", "condition": "order_id ="})
        self.assertIn("не завершено", str(ctx_inc.exception))

        root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        index_html_path = os.path.join(root_dir, "static", "index.html")
        det_js_path = os.path.join(root_dir, "static", "js", "graph", "graph_detective.js")
        static_js_dir = os.path.join(root_dir, "static", "js")

        js_files = []
        for walk_root, _, walk_names in os.walk(static_js_dir):
            for fn in sorted(walk_names):
                if fn.endswith(".js"):
                    js_files.append(os.path.join(walk_root, fn))
        js_files.sort()
        self.assertTrue(len(js_files) >= 10, "Ожидались все JS-модули из static/js/")

        node_bin = shutil.which("node")
        js_files_map = {}

        for js_path in js_files:
            fname = os.path.relpath(js_path, root_dir)
            with open(js_path, "r", encoding="utf-8") as f:
                js_code = f.read()
            js_files_map[fname] = js_code

            # 1. Проверка через реальный движок V8 (node --check), если Node.js установлен в системе
            if node_bin:
                proc = subprocess.run(
                    [node_bin, "--check", js_path],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"Синтаксическая ошибка JS (node --check) в файле {fname}:\n{proc.stderr}",
                )

            # 2. Проверка на дубликаты const/let в одной области видимости { ... }
            dup_vars = self._find_duplicate_const_let_in_js_scopes(js_code)
            self.assertEqual(
                dup_vars,
                [],
                f"В файле {fname} найдено повторное объявление const/let в одном блоке: {dup_vars}",
            )

            # 3. Проверка на дубликаты методов верхнего уровня
            top_methods = re.findall(
                r"^  (?:async\s+)?([a-zA-Z_$][a-zA-Z0-9_$]*)\s*\([^)]*\)\s*\{",
                js_code,
                flags=re.MULTILINE,
            )
            dups = [m for m, cnt in Counter(top_methods).items() if cnt > 1]
            self.assertEqual(
                dups,
                [],
                f"В файле {fname} найдены дублирующиеся методы: {dups}",
            )

            syntax_errs = self._validate_js_syntax_and_brackets_pure_python(js_code, fname)
            self.assertEqual(
                syntax_errs,
                [],
                f"Найдены ошибки скобок/синтаксиса JS в файле {fname}:\n" + "\n".join(syntax_errs),
            )

        # 5. Кросс-файловый аудит объектов window.<Mod>: дубли ключей/методов и вызовы несуществующих this.method()
        dup_key_errs, missing_this_errs = self._audit_js_module_objects(js_files_map)
        self.assertEqual(
            dup_key_errs,
            [],
            "Найдены дублирующиеся ключи/методы в JS-модулях:\n  " + "\n  ".join(dup_key_errs),
        )
        self.assertEqual(
            missing_this_errs,
            [],
            "Найдены вызовы несуществующих методов this.*() в JS-модулях:\n  " + "\n  ".join(missing_this_errs),
        )

        with open(index_html_path, "r", encoding="utf-8") as f:
            html_txt = f.read()
        self.assertIn('id="graph-det-cond"', html_txt)
        self.assertIn('autocomplete="off"', html_txt)
        self.assertIn("mock_reverse_review.js", html_txt)

        with open(det_js_path, "r", encoding="utf-8") as f:
            det_js_txt = f.read()
        self.assertNotIn("alert(res.error)", det_js_txt)
        self.assertIn("_renderErrorBannerWithCopyBtn", det_js_txt)

    def test_postgres_brace_array_cast_and_staging_insert_error_diagnostics(self) -> None:
        """
        Проверка:
        1) Выражение PostgreSQL select '{a,b,c}'::varchar[] адаптируется в ARRAY['a','b','c'] и выполняется в DuckDB.
        2) Ошибочная вставка строки ('test') в колонку типа array (create table t (x array); insert into t (x) values ('test');)
           не проглатывается молча, а помечает таблицу t ошибкой конвертации в execution['t']['error'] и в script_outline.
        """
        self.eng.set_sql_dialect("postgres")
        st_arr = self.eng.sync_script_text("select '{a,b,c}'::varchar[] as arr;")
        self.assertIsNone(st_arr["execution"]["result_query"]["error"])
        self.assertEqual(st_arr["execution"]["result_query"]["rows"][0]["arr"], ["a", "b", "c"])

        bad_arr_sql = """
        create table t (x array);
        insert into t (x) values ('test');
        select unnest(x) from t;
        """
        st_bad = self.eng.sync_script_text(bad_arr_sql)
        self.assertIsNotNone(st_bad["execution"]["t"]["error"],
                             "Ошибка вставки строки 'test' в массив должна фиксироваться!")
        self.assertTrue(
            any("ОШИБКА DUCKDB" in (it.get("badge") or "") for it in st_bad["script_outline"]),
            "В оглавлении скрипта должен появиться бейдж ошибки DuckDB для таблицы t!",
        )

if __name__ == "__main__":
    unittest.main()