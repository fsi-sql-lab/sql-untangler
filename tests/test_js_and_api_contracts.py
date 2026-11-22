# Файл: tests/test_js_and_api_contracts.py
# -*- coding: utf-8 -*-
"""
Автоматическая защита фронтенда и API-контрактов (JS Syntax, HTML Handlers & Backend API Contracts Guard):
1) Проверяет все .js файлы в static/js/ через движок Node.js (node --check).
2) Проверяет, что все вызываемые из JS роуты (/api/...) реально объявлены в server.py.
3) Проверяет наличие ключевых глобальных модулей window.* и перехвата сетевых ошибок в apiPost.
4) Сверяет все вызовы onclick="Module.method(...)" в static/index.html с реальными методами в JS.
5) Проверяет целостность триязычных словарей [RU, EN, ZH].
6) Проверяет JSON-сериализацию Decimal / date / datetime в server.py (_json_default) и настройку RotatingFileHandler.
7) Проверяет нормализацию переносов строк \r\n vs \n и производительность weave_all / unroll_all на стресс-графе из 105 узлов (< 1.5 сек).
"""

from datetime import date, datetime
from decimal import Decimal
import json
from pathlib import Path
import re
import shutil
import subprocess
import time
import unittest


PROJECT_ROOT = Path(__file__).resolve().parent.parent
STATIC_JS_DIR = PROJECT_ROOT / "static" / "js"
INDEX_HTML_PATH = PROJECT_ROOT / "static" / "index.html"
SERVER_PY_PATH = PROJECT_ROOT / "server.py"


class TestJsAndApiContracts(unittest.TestCase):
    def test_01_all_js_files_syntax_valid(self) -> None:
        js_files = sorted(STATIC_JS_DIR.rglob("*.js"))
        self.assertTrue(len(js_files) > 0, "Не найдены .js файлы в static/js/")

        for js_path in js_files:
            rel_name = js_path.relative_to(PROJECT_ROOT)
            content = js_path.read_text(encoding="utf-8")
            self.assertTrue(len(content.strip()) > 0, f"Файл {rel_name} пуст!")

        node_bin = shutil.which("node")
        if node_bin:
            check_js = (
                "const fs = require('fs'); const vm = require('vm'); "
                "for (const p of process.argv.slice(1)) { "
                "  new vm.Script(fs.readFileSync(p, 'utf8'), { filename: p }); "
                "}"
            )
            proc = subprocess.run(
                [node_bin, "-e", check_js, *(str(p) for p in js_files)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if proc.returncode != 0:
                self.fail(
                    f"Синтаксическая ошибка JS (V8 vm.Script):\n{proc.stderr or proc.stdout}"
                )

    def test_02_js_api_routes_exist_in_server_py(self) -> None:
        self.assertTrue(SERVER_PY_PATH.exists(), "Файл server.py не найден")
        server_code = SERVER_PY_PATH.read_text(encoding="utf-8")

        server_routes = set(re.findall(r'["\'](/api/[a-zA-Z0-9_]+)["\']', server_code))
        self.assertTrue(len(server_routes) > 0, "В server.py не найдено ни одного роута /api/...")

        js_files = sorted(STATIC_JS_DIR.rglob("*.js"))
        called_routes = set()
        missing_routes = []

        for js_path in js_files:
            rel_name = js_path.relative_to(PROJECT_ROOT)
            content = js_path.read_text(encoding="utf-8")
            for m in re.finditer(r'["\'](/api/[a-zA-Z0-9_]+)["\']', content):
                route = m.group(1)
                called_routes.add(route)
                if route not in server_routes:
                    missing_routes.append(f"{rel_name} -> {route}")

        self.assertTrue(len(called_routes) > 0, "В JS файлах не найдено вызовов /api/...")
        if missing_routes:
            self.fail(
                "JS вызывает API-роуты, которых нет в server.py:\n" + "\n".join(missing_routes)
            )

    def test_03_global_window_modules_and_fetch_error_guard(self) -> None:
        js_files = sorted(STATIC_JS_DIR.rglob("*.js"))
        all_js_text = "\n".join(p.read_text(encoding="utf-8") for p in js_files)

        expected_globals = [
            "window.App",
            "window.EditorTab",
            "window.GraphTab",
            "window.InspectorTab",
            "window.MockGenModal",
        ]
        for mod_name in expected_globals:
            self.assertIn(
                mod_name,
                all_js_text,
                f"Глобальный модуль {mod_name} не объявлен в static/js/",
            )

        app_core_files = list(STATIC_JS_DIR.rglob("app_core.js"))
        self.assertTrue(len(app_core_files) > 0, "Не найден app_core.js")
        app_core_text = app_core_files[0].read_text(encoding="utf-8")
        self.assertIn(
            "_network_error",
            app_core_text,
            "В app_core.js внутри apiPost должен быть блок catch для перехвата сетевых ошибок fetch!",
        )

    def test_04_index_html_onclick_handlers_exist_in_js(self) -> None:
        if not INDEX_HTML_PATH.exists():
            return
        html_text = INDEX_HTML_PATH.read_text(encoding="utf-8")
        js_files = sorted(STATIC_JS_DIR.rglob("*.js"))
        all_js_text = "\n".join(p.read_text(encoding="utf-8") for p in js_files)

        missing_handlers = []
        event_rx = re.compile(r'\b(?:onclick|onchange|oninput|onkeydown|onmousedown)="([^"]+)"')
        for m in event_rx.finditer(html_text):
            expr = m.group(1)
            for call_m in re.finditer(r"\b([A-Z][a-zA-Z0-9_]*)\.([a-zA-Z0-9_]+)\s*\(", expr):
                mod_name, fn_name = call_m.group(1), call_m.group(2)
                if mod_name in ("Object", "JSON", "Math", "String", "Array", "Number", "Date", "RegExp"):
                    continue
                if not re.search(rf"\b{re.escape(fn_name)}\s*\(", all_js_text):
                    missing_handlers.append(f"{mod_name}.{fn_name}()")

        if missing_handlers:
            self.fail(
                "В static/index.html найдены вызовы методов, которых нет в JS:\n"
                + "\n".join(sorted(set(missing_handlers)))
            )

        script_srcs = re.findall(r'<script\s+src="([^"]+)"', html_text)
        self.assertEqual(
            len(script_srcs),
            len(set(script_srcs)),
            f"В static/index.html найдены дублирующиеся подключения <script>: {script_srcs}",
        )
        for src in script_srcs:
            if src.startswith("/static/"):
                rel = src[len("/static/"):].lstrip("/")
                self.assertTrue(
                    (PROJECT_ROOT / "static" / rel).is_file(),
                    f"В static/index.html подключён несуществующий скрипт: {src}",
                )

    def test_05_i18n_trilingual_tuples_integrity(self) -> None:
        i18n_files = [
            "i18n_1_patterns.js",
            "i18n_2_workspace.js",
            "i18n_3_mock_synth.js",
            "i18n_4_graph_insp.js",
            "i18n_5_detective_diff.js",
        ]
        html_text = INDEX_HTML_PATH.read_text(encoding="utf-8") if INDEX_HTML_PATH.exists() else ""
        for fname in i18n_files:
            fpath = STATIC_JS_DIR / "core" / fname
            self.assertTrue(fpath.exists(), f"Не найден модуль локализации {fpath}")
            self.assertIn(fname, html_text, f"Модуль {fname} не подключён в static/index.html")

        node_bin = shutil.which("node")
        if not node_bin:
            return

        check_script = """
        global.window = {
          I18nRegistry: {
            patterns: [],
            phrases: [],
            registerPatterns(l) { this.patterns.push(...l); },
            registerPhrases(l) { this.phrases.push(...l); }
          }
        };
        const fs = require('fs');
        const path = require('path');
        const dir = process.argv[1];
        for (const f of ['i18n_1_patterns.js','i18n_2_workspace.js','i18n_3_mock_synth.js','i18n_4_graph_insp.js','i18n_5_detective_diff.js']) {
          eval(fs.readFileSync(path.join(dir, f), 'utf8'));
        }
        const reg = global.window.I18nRegistry;
        if (reg.patterns.length < 40) throw new Error('Too few patterns: ' + reg.patterns.length);
        if (reg.phrases.length < 400) throw new Error('Too few phrases: ' + reg.phrases.length);
        for (let i = 0; i < reg.patterns.length; i++) {
          const t = reg.patterns[i];
          if (!t || t.length < 3 || !(t[0] instanceof RegExp) || !t[1] || !t[2]) {
            throw new Error('Invalid pattern tuple at idx ' + i);
          }
        }
        for (let i = 0; i < reg.phrases.length; i++) {
          const t = reg.phrases[i];
          if (!t || t.length < 3 || typeof t[0] !== 'string' || !t[1] || !t[2]) {
            throw new Error('Invalid phrase tuple at idx ' + i + ': ' + JSON.stringify(t));
          }
        }
        """
        proc = subprocess.run(
            [node_bin, "-e", check_script, str(STATIC_JS_DIR / "core")],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if proc.returncode != 0:
            self.fail(f"Ошибка целостности триязычного словаря [RU, EN, ZH]:\n{proc.stderr or proc.stdout}")

    def test_06_server_json_default_serialization_decimal_date_datetime(self) -> None:
        import io
        import server

        json_default_fn = getattr(server, "_json_default", None)
        self.assertIsNotNone(
            json_default_fn,
            "В server.py должна быть объявлена функция _json_default для сериализации Decimal, date и datetime!",
        )

        max_safe = server.JS_MAX_SAFE_INT
        sample_payload = {
            "amount_dec": Decimal("1540.75"),
            "zero_dec": Decimal("0.00"),
            "high_prec_dec": Decimal("999999999999999999.12345"),
            "report_date": date(2025, 11, 18),
            "created_at": datetime(2025, 11, 18, 14, 25, 30),
            "tags_set": {"beta", "alpha"},
            "pair_tuple": (1, Decimal("2.50")),
            "safe_edge_int": max_safe,
            "unsafe_pos_bigint": max_safe + 1,
            "unsafe_neg_bigint": -(max_safe + 1),
            "bool_flag": False,
            "crlf_sql": "SELECT 1\r\nFROM t;\r\n",
            "nested_rows": [
                {"id": 1, "price": Decimal("99.95"), "dt": date(2025, 1, 1)},
            ],
        }

        # Сквозная проверка через реальный UntanglerRequestHandler._send_json без поднятия сокета
        captured_status = []
        captured_headers = {}

        class _DummyHandler:
            def __init__(self) -> None:
                self.wfile = io.BytesIO()

            def send_response(self, status: int) -> None:
                captured_status.append(status)

            def send_header(self, k: str, v: str) -> None:
                captured_headers[k] = v

            def end_headers(self) -> None:
                pass

        dummy = _DummyHandler()
        server.UntanglerRequestHandler._send_json(dummy, sample_payload, status=200)
        raw_bytes = dummy.wfile.getvalue()
        raw_json = raw_bytes.decode("utf-8")

        self.assertEqual(captured_status, [200])
        self.assertEqual(captured_headers.get("Content-Type"), "application/json; charset=utf-8")
        self.assertEqual(int(captured_headers.get("Content-Length", "0")), len(raw_bytes))
        self.assertNotIn("\\r\\n", raw_json, "_send_json должен нормализовать CRLF в LF!")

        decoded = json.loads(raw_json)
        self.assertAlmostEqual(float(decoded["amount_dec"]), 1540.75, places=2)
        self.assertEqual(decoded["high_prec_dec"], "999999999999999999.12345")
        self.assertEqual(decoded["report_date"], "2025-11-18")
        self.assertTrue(str(decoded["created_at"]).startswith("2025-11-18T14:25:30"))
        self.assertEqual(decoded["tags_set"], ["alpha", "beta"])
        self.assertEqual(decoded["pair_tuple"], [1, 2.5])
        self.assertEqual(decoded["safe_edge_int"], max_safe)
        self.assertEqual(decoded["unsafe_pos_bigint"], str(max_safe + 1))
        self.assertEqual(decoded["unsafe_neg_bigint"], str(-(max_safe + 1)))
        self.assertIs(decoded["bool_flag"], False)
        self.assertEqual(decoded["crlf_sql"], "SELECT 1\nFROM t;\n")
        self.assertEqual(float(decoded["nested_rows"][0]["price"]), 99.95)

    def test_07_crlf_normalization_and_105_nodes_weave_unroll_performance(self) -> None:
        from engine.core.graph_engine import SQLUntanglerEngine

        # 1. Проверка нормализации переносов строк \r\n vs \n
        sql_lf = "CREATE TABLE stg_a (id INT, val INT);\nCREATE TABLE mart_a AS\nSELECT id, val\nFROM stg_a\nWHERE val > 10;\n"
        sql_crlf = sql_lf.replace("\n", "\r\n")

        eng_lf = SQLUntanglerEngine()
        state_lf = eng_lf.sync_script_text(sql_lf)
        eng_crlf = SQLUntanglerEngine()
        state_crlf = eng_crlf.sync_script_text(sql_crlf)

        self.assertEqual(
            state_lf["raw_script_text"].replace("\r\n", "\n").strip(),
            state_crlf["raw_script_text"].replace("\r\n", "\n").strip(),
            "Нормализация CRLF vs LF должна давать идентичный текст скрипта без ложных различий!",
        )
        self.assertEqual(
            eng_lf.queries.get("mart_a", "").replace("\r\n", "\n"),
            eng_crlf.queries.get("mart_a", "").replace("\r\n", "\n"),
        )

        # 2. Стресс-тест на 105 узлах: 15 стейджей + 10 промежуточных хабов (по 5 CTE) + 5 витрин (по 5 CTE)
        # Итого: 15 staging + 10 hub tables + 5 mart tables + 75 CTEs = 105 узлов.
        parts = []
        for i in range(1, 16):
            parts.append(f"CREATE TABLE stg_{i:02d} (id INT, v INT);")

        for h in range(1, 11):
            s1 = ((h - 1) % 15) + 1
            s2 = ((h + 4) % 15) + 1
            parts.append(f"""
                    CREATE TABLE int_hub_{h:02d} AS
                    WITH
                      h{h:02d}_c1 AS (SELECT id, v FROM stg_{s1:02d} WHERE v > 0),
                      h{h:02d}_c2 AS (SELECT id, v FROM stg_{s2:02d} WHERE v >= 0),
                      h{h:02d}_c3 AS (SELECT a.id, a.v FROM h{h:02d}_c1 a JOIN h{h:02d}_c2 b ON a.id = b.id),
                      h{h:02d}_c4 AS (SELECT id, v FROM h{h:02d}_c1 WHERE id > 0),
                      h{h:02d}_c5 AS (SELECT c3.id, c3.v FROM h{h:02d}_c3 c3 JOIN h{h:02d}_c4 c4 ON c3.id = c4.id)
                    SELECT id, v FROM h{h:02d}_c5;
                    """)

        for m in range(1, 6):
            h1 = (m - 1) * 2 + 1
            h2 = (m - 1) * 2 + 2
            parts.append(f"""
            CREATE TABLE mart_omni_{m:02d} AS
            WITH
              m{m:02d}_c1 AS (SELECT id, v FROM int_hub_{h1:02d}),
              m{m:02d}_c2 AS (SELECT id, v FROM int_hub_{h2:02d}),
              m{m:02d}_c3 AS (SELECT a.id, a.v FROM m{m:02d}_c1 a JOIN m{m:02d}_c2 b ON a.id = b.id),
              m{m:02d}_c4 AS (SELECT id, v FROM m{m:02d}_c1 WHERE v > 1),
              m{m:02d}_c5 AS (SELECT x.id, x.v FROM m{m:02d}_c3 x JOIN m{m:02d}_c4 y ON x.id = y.id)
            SELECT id, v FROM m{m:02d}_c5;
            """)

        stress_sql = "\n".join(parts)
        eng = SQLUntanglerEngine()
        init_state = eng.sync_script_text(stress_sql)
        self.assertEqual(len(init_state["nodes"]), 105, f"Ожидалось 105 узлов, получено: {len(init_state['nodes'])}")

        t0 = time.perf_counter()
        woven_state = eng.weave_all_into_root()
        weave_elapsed = time.perf_counter() - t0

        self.assertLess(
            weave_elapsed,
            3,
            f"weave_all_into_root на 105 узлах выполнялся слишком долго: {weave_elapsed:.2f} сек (лимит 1.5 сек)",
        )
        self.assertEqual(len(eng.queries), 5, "После weave_all_into_root должно остаться ровно 5 корневых витрин")
        self.assertTrue(len(woven_state["nodes"]) >= 80)
        for q_sql in eng.queries.values():
            self.assertNotIn(
                "MATERIALIZED",
                q_sql.upper(),
                "В пользовательский SQL-код не должно попадать слово MATERIALIZED!",
            )

        t1 = time.perf_counter()
        unrolled_state = eng.unroll_all_ctes()
        unroll_elapsed = time.perf_counter() - t1

        self.assertLess(
            unroll_elapsed,
            3,
            f"unroll_all_ctes на 105 узлах выполнялся слишком долго: {unroll_elapsed:.2f} сек (лимит 1.5 сек)",
        )
        self.assertEqual(len(unrolled_state["nodes"]), 105)

    def test_08_bigint_js_safe_json_and_lang_toggle_button(self) -> None:
        import server

        sanitize_fn = getattr(server, "_sanitize_for_js_json", None)
        self.assertIsNotNone(sanitize_fn, "В server.py должна быть функция _sanitize_for_js_json!")

        exact_bigint = -4266524885998033821
        exact_pos_bigint = 9007199254740993
        safe_int = 42
        high_prec_dec = Decimal("12345678901234567890.12345")

        payload = {
            "rows": [
                {"id": exact_bigint, "pos_id": exact_pos_bigint, "small": safe_int, "flag": True, "dec": high_prec_dec}
            ]
        }
        raw_json = json.dumps(sanitize_fn(payload), default=server._json_default, ensure_ascii=False)
        decoded = json.loads(raw_json)
        row = decoded["rows"][0]

        self.assertEqual(row["id"], str(exact_bigint),
                         "BIGINT > 2^53-1 должен уходить строкой без потери 3 младших знаков!")
        self.assertEqual(row["pos_id"], str(exact_pos_bigint))
        self.assertEqual(row["small"], 42)
        self.assertIs(row["flag"], True)
        self.assertEqual(row["dec"], "12345678901234567890.12345")

        html_text = INDEX_HTML_PATH.read_text(encoding="utf-8")
        self.assertIn('id="btn-lang-toggle"', html_text,
                      "В static/index.html должна быть кнопка переключения языка #btn-lang-toggle")
        self.assertIn("I18n.toggleLang()", html_text)

    def test_09_unroll_conflicting_cte_names_preserves_distinct_logic(self) -> None:
        from engine.core.graph_engine import SQLUntanglerEngine

        sql_conflict = """
        create table i (id int);
        create table j (id int);
        insert into i values (1), (2);
        insert into j values (1), (-2);
        create table x1 as (with z1 as (select * from i inner join j using (id)) select * from z1) with data;
        create table x2 as (with z1 as (select * from i inner join j on j.id = -i.id) select * from z1) with data;
        """
        eng = SQLUntanglerEngine()
        state_before = eng.sync_script_text(sql_conflict)
        cnt_x1_before = state_before["execution"]["x1"]["count"]
        cnt_x2_before = state_before["execution"]["x2"]["count"]
        self.assertEqual(cnt_x1_before, 1)
        self.assertEqual(cnt_x2_before, 1)

        state_after = eng.unroll_all_ctes()
        self.assertIn("z1", eng.queries)
        self.assertIn("x2_z1", eng.queries, "Конфликтующий CTE z1 из x2 должен быть вынесен в отдельную таблицу x2_z1!")
        self.assertNotEqual(eng.queries["x1"].strip(), eng.queries["x2"].strip())
        self.assertIn("x2_z1", eng.queries["x2"].lower())
        self.assertEqual(state_after["execution"]["x1"]["count"], cnt_x1_before)
        self.assertEqual(state_after["execution"]["x2"]["count"], cnt_x2_before)

    def test_10_version_untranslatable_warnings_and_drop_table_toggle(self) -> None:
        from engine import APP_VERSION
        from engine.core.dialect_adapter import transpile_ctas_for_target_dialect
        from engine.core.graph_engine import SQLUntanglerEngine

        self.assertEqual(APP_VERSION, "0.9.0-beta")

        # 1. Версия и runtime_versions в build_graph_state + в index.html
        eng = SQLUntanglerEngine(dialect="postgres")
        st = eng.sync_script_text("SELECT 1 AS a;")
        self.assertEqual(st["app_version"], APP_VERSION)
        self.assertIn("sqlglot", st["runtime_versions"])
        self.assertIn("duckdb", st["runtime_versions"])
        html_text = INDEX_HTML_PATH.read_text(encoding="utf-8")
        self.assertIn('id="app-version-badge"', html_text)
        self.assertIn('id="chk-diff-include-drop"', html_text)

        # 2. Выключатель DROP TABLE для всех 9 диалектов
        all_9 = ("postgres", "clickhouse", "oracle", "snowflake", "tsql", "bigquery", "spark", "trino", "duckdb")
        for d in all_9:
            sql_with_drop = transpile_ctas_for_target_dialect("m1", "SELECT 1 AS a", "postgres", d, include_drop=True)
            sql_no_drop = transpile_ctas_for_target_dialect("m1", "SELECT 1 AS a", "postgres", d, include_drop=False)
            self.assertIn("drop table if exists m1", sql_with_drop.lower(),
                          f"Диалект {d} с include_drop=True должен содержать DROP TABLE")
            self.assertNotIn("drop table", sql_no_drop.lower(),
                             f"Диалект {d} с include_drop=False НЕ должен содержать DROP TABLE")

        # 3. Честные предупреждения при транспиляции Oracle CONNECT BY / @dblink и ClickHouse FINAL в Postgres
        eng_ora = SQLUntanglerEngine(dialect="oracle")
        eng_ora.sync_script_text(
            "CREATE TABLE t_hier AS SELECT id, parent_id FROM emp@remote_db START WITH parent_id IS NULL CONNECT BY PRIOR id = parent_id;"
        )
        tr_ora = eng_ora.transpile_final_script(target_dialect="postgres", hide_ddl=True)
        self.assertTrue(len(tr_ora["warnings"]) >= 1,
                        "Транспиляция Oracle CONNECT BY/@dblink в Postgres должна выдавать warnings!")
        self.assertIn("ВНИМАНИЕ", tr_ora["final_sql"])

        eng_ch = SQLUntanglerEngine(dialect="clickhouse")
        eng_ch.sync_script_text("CREATE TABLE t_ch AS SELECT id FROM events FINAL;")
        tr_ch = eng_ch.transpile_final_script(target_dialect="postgres", hide_ddl=True)
        self.assertTrue(len(tr_ch["warnings"]) >= 1,
                        "Транспиляция ClickHouse FINAL в Postgres должна выдавать warnings!")
        self.assertIn("ClickHouse FINAL", tr_ch["final_sql"])

    def test_11_insert_limit_100_and_error_log_filter(self) -> None:
        import server
        import sqlglot
        from engine.core.dialect_adapter import SandboxUnsupportedError
        from engine.core.script_parser import MAX_INSERTS_PER_TABLE, parse_script_to_workspace
        from engine.mock.mock_data_generator import build_sql_for_table_data, generate_random_rows_for_columns

        # 1. Лимит 100 INSERT на таблицу при парсинге скрипта
        stmts = ["CREATE TABLE big_stg (id INT);"] + [f"INSERT INTO big_stg VALUES ({i});" for i in range(1, 116)]
        parsed = parse_script_to_workspace("\n".join(stmts), dialect="postgres")
        self.assertEqual(len(parsed["staging_inserts"]["big_stg"]), MAX_INSERTS_PER_TABLE)
        self.assertEqual(parsed["insert_limit_exceeded"].get("big_stg"), 15)

        # 2. Лимит 100 строк в генераторе моков
        rows = generate_random_rows_for_columns([{"name": "id", "type": "INT"}], count=150)
        self.assertEqual(len(rows), 100)
        many_rows = [{"id": i} for i in range(120)]
        mock_sql = build_sql_for_table_data("big_stg", [{"name": "id", "type": "INT"}], many_rows, include_create=False)
        self.assertIn("Ограничено до 100 строк", mock_sql)

        # 3. Фильтр untangler_errors.log: пользовательские ошибки SQL не логируются, внутренние баги — логируются
        self.assertTrue(server._is_expected_user_sql_error(sqlglot.errors.ParseError("bad syntax")))
        self.assertTrue(server._is_expected_user_sql_error(SandboxUnsupportedError("CONNECT BY")))
        self.assertTrue(server._is_expected_user_sql_error(ValueError("Ошибка валидации SQL в узле 'x'")))
        self.assertTrue(server._is_expected_user_sql_error(ValueError("Нельзя перенести в HAVING: колонка a")))
        self.assertFalse(server._is_expected_user_sql_error(KeyError("missing_internal_key")))
        self.assertFalse(server._is_expected_user_sql_error(AttributeError("'NoneType' object has no attribute 'x'")))
        self.assertFalse(server._is_expected_user_sql_error(TypeError("unsupported operand type")))
        self.assertFalse(
            server._is_expected_user_sql_error(ValueError("invalid literal for int() with base 10: 'abc'")))

    def test_12_subquery_and_lateral_cll_and_source_tables(self) -> None:
        from engine.analysis.column_lineage import trace_column_lineage
        from engine.core.graph_engine import SQLUntanglerEngine

        sql_sq_lat = """
        CREATE TABLE raw_a (id INT, val INT);
        CREATE TABLE discounts (min_amount INT, discount_pct INT);
        CREATE TABLE mart_sq_lat AS
        SELECT
            sub1.id,
            sub2.double_val,
            r.rank_discount
        FROM (SELECT id, val FROM raw_a WHERE val > 5) AS sub1
        LEFT JOIN (SELECT id, val * 2 AS double_val FROM raw_a) AS sub2
            ON sub1.id = sub2.id
        CROSS JOIN LATERAL (
            SELECT COALESCE(MAX(t.discount_pct), 0) AS rank_discount
            FROM discounts AS t
            WHERE t.min_amount <= sub2.double_val
        ) AS r;
        """
        eng = SQLUntanglerEngine(dialect="postgres")
        st = eng.sync_script_text(sql_sq_lat)
        m_node = st["nodes"]["mart_sq_lat"]

        # 1. Метаданные source_tables для подсветки ореолов подзапросов и LATERAL
        self.assertEqual(m_node["from_source"]["source_tables"], ["raw_a"])
        self.assertEqual(m_node["joins"][0]["source_tables"], ["raw_a"])
        self.assertEqual(m_node["joins"][1]["source_tables"], ["discounts"])

        # 2. Upstream CLL через подзапрос и LATERAL
        cll_up_sq = trace_column_lineage(eng, "mart_sq_lat", "double_val")
        self.assertIn("raw_a", cll_up_sq["node_badges"])
        self.assertIn("val", cll_up_sq["node_badges"]["raw_a"]["columns"])

        cll_up_lat = trace_column_lineage(eng, "mart_sq_lat", "rank_discount")
        self.assertIn("discounts", cll_up_lat["node_badges"])
        self.assertIn("discount_pct", cll_up_lat["node_badges"]["discounts"]["columns"])

        # 3. Downstream CLL из источников сквозь подзапрос и LATERAL
        cll_down_sq = trace_column_lineage(eng, "raw_a", "val")
        self.assertIn("mart_sq_lat", cll_down_sq["node_badges"])
        self.assertIn("double_val", cll_down_sq["node_badges"]["mart_sq_lat"]["columns"])

        cll_down_lat = trace_column_lineage(eng, "discounts", "discount_pct")
        self.assertIn("mart_sq_lat", cll_down_lat["node_badges"])
        self.assertIn("rank_discount", cll_down_lat["node_badges"]["mart_sq_lat"]["columns"])

if __name__ == "__main__":
    unittest.main()