# Файл: tests/test_ast_and_predicates.py
# -*- coding: utf-8 -*-
"""
Тесты графового ядра (engine/core/graph_engine.py, engine/core/ast_mutator.py, engine/core/predicate_rules.py):
- Pushdown и Pullup предикатов с переименованием алиасов и авто-очисткой транзитных колонок
- Предупреждения на ловушках LEFT JOIN и оконных функциях OVER (...) / LIMIT
- Изоляция фильтров стейджинга от финального скрипта
- Скрутка/раскрутка цепочек CTE, разделение веток UNION ALL, Column-Level Lineage и точность отката Undo.
"""

import os
import tempfile
import unittest
from engine.analysis.column_lineage import trace_column_lineage
from engine.core.graph_engine import SQLUntanglerEngine


SAMPLE_SCRIPT = """
CREATE TABLE raw_orders (
    order_id INT,
    client_id INT,
    amount DECIMAL(10, 2),
    promo_cd VARCHAR(20),
    is_deleted INT
);

INSERT INTO raw_orders VALUES
    (101, 1, 500.00, 'PRM_10', 0),
    (102, 1, 300.00, 'PRM_OLD', 0),
    (103, 2, 50.00,  NULL,     0),
    (999, 1, 900.00, 'PRM_10', 1);

CREATE TABLE raw_promos (
    promo_cd VARCHAR(20),
    discount_pct INT,
    is_active INT
);

INSERT INTO raw_promos VALUES
    ('PRM_10', 10, 1),
    ('PRM_OLD', 30, 0);

CREATE OR REPLACE TABLE mart_sales AS
WITH cte_clean AS (
    SELECT
        o.order_id,
        o.client_id,
        o.amount * 2 AS double_amount,
        o.promo_cd,
        ROW_NUMBER() OVER (PARTITION BY o.client_id ORDER BY o.amount DESC) AS rn
    FROM raw_orders AS o
    WHERE o.is_deleted = 0
)
SELECT
    c.order_id,
    c.client_id,
    c.double_amount,
    c.rn,
    COALESCE(p.discount_pct, 0) AS discount_pct
FROM cte_clean AS c
LEFT JOIN raw_promos AS p
    ON c.promo_cd = p.promo_cd
WHERE
    c.double_amount > 200
    AND p.is_active = 1;
"""


class TestAstAndPredicates(unittest.TestCase):
    def setUp(self) -> None:
        self.eng = SQLUntanglerEngine(dialect="postgres")
        self.state = self.eng.sync_script_text(SAMPLE_SCRIPT)

    def test_left_join_trap_and_window_barrier_warnings(self) -> None:
        """
        1) Перенос p.is_active = 1 из WHERE в ON LEFT JOIN должен давать WARNING (восстановит NULL-строки).
        2) Перенос c.double_amount > 200 внутрь cte_clean (где есть ROW_NUMBER() OVER) должен давать WARNING!
        """
        zones_for_amount = self.eng.evaluate_all_drop_zones("mart_sales|WHERE|0")
        cte_where_verdict = zones_for_amount.get("mart_sales::cte::cte_clean|WHERE")
        self.assertIsNotNone(cte_where_verdict)
        self.assertEqual(cte_where_verdict["status"], "WARNING")
        self.assertIn("OVER", cte_where_verdict["reason"])

        zones_for_promo = self.eng.evaluate_all_drop_zones("mart_sales|WHERE|1")
        left_join_verdict = zones_for_promo.get("mart_sales|JOIN_0")
        self.assertIsNotNone(left_join_verdict)
        self.assertEqual(left_join_verdict["status"], "WARNING")
        self.assertIn("LEFT JOIN", left_join_verdict["reason"])

    def test_pushdown_and_pullup_with_formula_rewrite_and_undo(self) -> None:
        """
        При переносе c.double_amount > 200 внутрь cte_clean условие переписывается в (o.amount * 2) > 200,
        а после Undo — на 100% совпадает с исходным baseline.
        """
        st_after = self.eng.move_predicate("mart_sales|WHERE|0", "mart_sales::cte::cte_clean|WHERE")
        cte_node = st_after["nodes"]["mart_sales::cte::cte_clean"]
        cte_where_sqls = [p["sql"] for p in cte_node["where_preds"]]
        self.assertTrue(any("o.amount * 2" in s and "200" in s for s in cte_where_sqls))

        st_undone = self.eng.undo_graph_action()
        self.assertEqual(st_undone["queries"], st_undone["baseline_queries"])
        self.assertEqual(
            st_undone["execution"]["mart_sales"]["count"],
            st_undone["baseline_execution"]["mart_sales"]["count"],
        )

    def test_staging_filter_affects_duckdb_but_never_pollutes_final_sql(self) -> None:
        """Фильтр на зелёной карточке стейджинга режет данные в песочнице, но НЕ идёт в финальный скрипт."""
        self.assertEqual(self.state["execution"]["raw_orders"]["count"], 4)

        st_filtered = self.eng.add_predicate("raw_orders", "WHERE", "order_id = 101")
        self.assertEqual(st_filtered["execution"]["raw_orders"]["count"], 1)
        self.assertEqual(st_filtered["baseline_execution"]["raw_orders"]["count"], 4)
        self.assertNotIn("101", st_filtered["queries"]["mart_sales"])
        for ddl in st_filtered["ddl_blocks"]:
            self.assertNotIn("WHERE", ddl.upper())

    def test_toggle_predicate_checkbox_disables_and_reenables_filter(self) -> None:
        """Снятие галочки с p.is_active = 1 временно выключает фильтр в DuckDB, но оставляет пилюлю на карточке."""
        self.assertEqual(self.state["execution"]["mart_sales"]["count"], 1)

        st_off = self.eng.toggle_predicate("mart_sales|WHERE|1")
        preds_after = st_off["nodes"]["mart_sales"]["where_preds"]
        self.assertEqual(len(preds_after), 2)
        self.assertTrue(preds_after[1]["disabled"])
        self.assertEqual(st_off["execution"]["mart_sales"]["count"], 2)

        st_on = self.eng.toggle_predicate("mart_sales|WHERE|1")
        self.assertFalse(st_on["nodes"]["mart_sales"]["where_preds"][1]["disabled"])
        self.assertEqual(st_on["execution"]["mart_sales"]["count"], 1)

    def test_unroll_subqueries_in_from_and_join_into_ctes(self) -> None:
        """Вынос вложенных подзапросов FROM (SELECT ...) и JOIN (SELECT ...) в отдельные CTE с сохранением алиасов."""
        sq_script = """
        CREATE TABLE raw_a (id INT, val INT);
        INSERT INTO raw_a VALUES (1, 10), (2, 20);
        CREATE OR REPLACE TABLE mart_sq AS
        SELECT sub1.id, sub1.val, sub2.double_val
        FROM (SELECT id, val FROM raw_a WHERE val > 5) AS sub1
        LEFT JOIN (SELECT id, val * 2 AS double_val FROM raw_a) AS sub2
            ON sub1.id = sub2.id;
        """
        self.eng.sync_script_text(sq_script)
        self.assertTrue(self.eng.build_graph_state()["nodes"]["mart_sq"]["can_unroll_subqueries"])

        st = self.eng.unroll_subqueries("mart_sq")
        self.assertIn("mart_sq::cte::sub1", st["nodes"])
        self.assertIn("mart_sq::cte::sub2", st["nodes"])
        self.assertEqual(st["execution"]["mart_sq"]["count"], 2)

    def test_workspace_persistence_saves_and_restores_all_state(self) -> None:
        """Проверка автосохранения в .workspace_state.json: скрипт, перенесённые условия, стейджинг и чекбоксы."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            ws_path = os.path.join(tmp_dir, ".workspace_state.json")
            eng1 = SQLUntanglerEngine(dialect="postgres", storage_path=ws_path)
            eng1.sync_script_text(SAMPLE_SCRIPT)
            eng1.add_predicate("raw_orders", "WHERE", "order_id != 999")
            eng1.toggle_predicate("mart_sales|WHERE|1")

            self.assertTrue(os.path.exists(ws_path))

            eng2 = SQLUntanglerEngine(dialect="postgres", storage_path=ws_path)
            st2 = eng2.build_graph_state()
            self.assertIn("raw_orders", st2["nodes"])
            self.assertEqual(eng2.staging_filters.get("raw_orders"), ["order_id <> 999"])
            self.assertTrue(st2["nodes"]["mart_sales"]["where_preds"][1]["disabled"])
            self.assertEqual(st2["execution"]["mart_sales"]["count"], 2)

    def test_column_level_lineage_traces_upstream_and_downstream(self) -> None:
        """Проверка Column-Level Lineage вверх к источникам (origin) и вниз к потребителям (downstream)."""
        res_mid = trace_column_lineage(self.eng, "mart_sales::cte::cte_clean", "double_amount")
        badges_mid = res_mid["node_badges"]

        self.assertIn("raw_orders", badges_mid)
        self.assertEqual(badges_mid["raw_orders"]["role"], "origin")
        self.assertIn("amount", badges_mid["raw_orders"]["columns"])

        self.assertIn("mart_sales", badges_mid)
        self.assertEqual(badges_mid["mart_sales"]["role"], "downstream")
        self.assertIn("SELECT", badges_mid["mart_sales"]["clauses"])
        self.assertIn("WHERE", badges_mid["mart_sales"]["clauses"])
        self.assertNotIn("raw_promos", badges_mid)

        res_promo = trace_column_lineage(self.eng, "mart_sales", "discount_pct")
        self.assertIn("raw_promos", res_promo["node_badges"])
        self.assertNotIn("raw_orders", res_promo["node_badges"])

    def test_subquery_alias_shadowing_does_not_confuse_predicate_rules(self) -> None:
        """Одноимённый алиас 'p' внутри подзапроса NOT IN (SELECT p.order_id ...) не путается с внешним LEFT JOIN AS p."""
        shadow_sql = """
        CREATE TABLE raw_orders (order_id INT, promo_cd VARCHAR(20));
        CREATE TABLE raw_promos (promo_cd VARCHAR(20), is_active INT);
        CREATE TABLE blacklist_orders (order_id INT);

        CREATE OR REPLACE TABLE mart_shadow AS
        SELECT o.order_id, p.is_active
        FROM raw_orders AS o
        LEFT JOIN raw_promos AS p ON o.promo_cd = p.promo_cd
        WHERE o.order_id NOT IN (SELECT p.order_id FROM blacklist_orders AS p);
        """
        self.eng.sync_script_text(shadow_sql)
        zones = self.eng.evaluate_all_drop_zones("mart_shadow|WHERE|0")
        self.assertEqual(zones["mart_shadow|JOIN_0"]["status"], "WARNING")
        self.assertEqual(zones["raw_promos|WHERE"]["status"], "FORBIDDEN")

    def test_bare_with_select_and_missing_comma_diagnostics(self) -> None:
        """Голый WITH ... SELECT с CROSS JOIN LATERAL разбирается в граф, а пропущенная запятая даёт понятную диагностику."""
        bare_with_sql = """
        WITH cte_a AS (
            SELECT o.customer_id, o.order_id, o.status,
                   SUM(oi.quantity * oi.unit_price) AS gross_amount,
                   MIN(oi.created_at) AS first_item_at
            FROM orders AS o
            LEFT JOIN order_items AS oi ON oi.order_id = o.order_id
            WHERE o.status <> 'draft'
            GROUP BY 1, 2, 3
        ), cte_b AS (
            SELECT c.customer_id, c.email, c.vip_since,
                   CASE WHEN c.country = 'RU' THEN 'RUB' ELSE 'USD' END AS currency
            FROM customers AS c
            WHERE c.is_active = true
        ), cte_c AS (
            SELECT a.customer_id AS cust_id, b.email, a.gross_amount,
                   ROW_NUMBER() OVER (PARTITION BY a.customer_id ORDER BY a.gross_amount DESC) AS rn
            FROM cte_a a
            INNER JOIN cte_b b ON b.customer_id = a.customer_id AND a.gross_amount > 5000
        ), cte_d AS (
            SELECT cust_id, email, gross_amount FROM cte_c WHERE rn = 1
        )
        SELECT d.cust_id, d.email, d.gross_amount, p.product_name, r.rank_discount
        FROM cte_d d
        INNER JOIN products p ON p.product_id = (
            SELECT oi.product_id FROM order_items oi
            WHERE oi.order_id IN (SELECT order_id FROM cte_a WHERE customer_id = d.cust_id)
            ORDER BY oi.quantity DESC LIMIT 1
        )
        CROSS JOIN LATERAL (
            SELECT COALESCE(MAX(t.discount_pct), 0) AS rank_discount
            FROM discounts t WHERE t.min_amount <= d.gross_amount
        ) AS r
        WHERE d.email LIKE '%@mail.ru' AND p.category IS NOT NULL;
        """
        st = self.eng.sync_script_text(bare_with_sql)
        self.assertIn("result_query", st["nodes"])
        self.assertIsNone(st["execution"]["result_query"]["error"])

        broken_sql = bare_with_sql.replace(
            "a.gross_amount,\n                   ROW_NUMBER()",
            "a.gross_amount\n                   ROW_NUMBER()",
        )
        st_err = self.eng.sync_script_text(broken_sql)
        self.assertEqual(st_err["script_outline"][0]["kind"], "error")

    def test_unroll_union_branches_and_schema_qualified_tables(self) -> None:
        """Объединённый тест: таблицы со схемой sales.raw_orders + разделение UNION ALL на ветки CTE с сохранением всех рёбер."""
        sql = """
        CREATE TABLE sales.raw_orders (id INT, val INT);
        INSERT INTO sales.raw_orders VALUES (1, 100);
        CREATE TABLE mart_u AS
        SELECT id, val FROM sales.raw_orders
        UNION ALL
        SELECT id, val * 2 AS val FROM sales.raw_orders;
        """
        st = self.eng.sync_script_text(sql)
        self.assertIn("sales.raw_orders", st["nodes"])
        self.assertEqual(st["nodes"]["sales.raw_orders"]["node_type"], "staging")

        st_unrolled = self.eng.unroll_union_branches("mart_u")
        edges_to_mart = {e["from"] for e in st_unrolled["edges"] if e["to"] == "mart_u"}
        self.assertIn("mart_u::cte::mart_u_union_1", edges_to_mart)
        self.assertIn("mart_u::cte::mart_u_union_2", edges_to_mart)

    def test_unroll_union_and_expand_star_across_all_union_branches(self) -> None:
        """Повторный unroll_union_branches блокируется, а expand_star_projections раскрывает '*' во всех ветках UNION ALL."""
        self.eng.sync_script_text("SELECT 'a' AS x UNION ALL SELECT 'b' AS x;")
        st1 = self.eng.unroll_union_branches("result_query")
        self.assertFalse(st1["nodes"]["result_query"]["can_unroll_union"])

        with self.assertRaises(ValueError):
            self.eng.unroll_union_branches("result_query")

        st2 = self.eng.expand_star_projections("result_query")
        q2 = st2["queries"]["result_query"].lower()
        self.assertIn("result_query_union_1.x", q2)
        self.assertIn("result_query_union_2.x", q2)
        self.assertNotIn("select *", q2)

    def test_unroll_union_inside_cte_and_topological_cte_unrolling(self) -> None:
        """
        Проверка нормализации запятой во FROM в CROSS JOIN, выноса веток UNION внутри CTE (cte1)
        при наличии зависимого cte2 и топологического порядка таблиц после unroll_cte.
        """
        sql = """
        with cte0 as (select 'q' as y),
             cte1 as (select y as x from cte0 union select 'b' x),
             cte2 as (select * from cte1)
        select * from cte2, cte0;
        """
        st0 = self.eng.sync_script_text(sql)
        rows_before = st0["execution"]["result_query"]["rows"]
        self.assertEqual(st0["nodes"]["result_query"]["joins"][0]["join_type"], "CROSS JOIN")

        st1 = self.eng.unroll_union_branches("result_query::cte::cte1")
        q1 = st1["queries"]["result_query"].lower()
        self.assertLess(q1.index("cte1_union_1 as"), q1.index("cte1 as"))
        self.assertLess(q1.index("cte1 as"), q1.index("cte2 as"))
        self.assertCountEqual(st1["execution"]["result_query"]["rows"], rows_before)

        st2 = self.eng.unroll_cte("result_query", "cte2")
        q_keys = list(st2["queries"].keys())
        self.assertLess(q_keys.index("cte2"), q_keys.index("result_query"))

    def test_multi_cte_unroll_chain_and_column_lineage_across_ctes(self) -> None:
        """
        Последовательный вынос цепочки CTE (step_1 -> step_2) в отдельные расчётные таблицы,
        проверка сквозного Column-Level Lineage через созданные таблицы и полный откат через Undo.
        """
        sql = """
        CREATE TABLE stg_tx (tx_id INT, base_amt INT);
        INSERT INTO stg_tx VALUES (1, 100), (2, 250);
        CREATE OR REPLACE TABLE final_report AS
        WITH step_1 AS (
            SELECT tx_id, base_amt * 2 AS amt_x2 FROM stg_tx WHERE base_amt > 50
        ),
        step_2 AS (
            SELECT tx_id, amt_x2 + 10 AS final_amt FROM step_1
        )
        SELECT tx_id, final_amt FROM step_2;
        """
        st0 = self.eng.sync_script_text(sql)
        self.assertEqual(st0["execution"]["final_report"]["count"], 2)

        st1 = self.eng.unroll_cte("final_report", "step_2")
        self.assertIn("step_2", st1["queries"])
        self.assertEqual(st1["execution"]["final_report"]["count"], 2)

        cll = trace_column_lineage(self.eng, "final_report", "final_amt")
        self.assertIn("stg_tx", cll["node_badges"])
        self.assertIn("base_amt", cll["node_badges"]["stg_tx"]["columns"])

        st_undo = self.eng.undo_graph_action()
        self.assertNotIn("step_2", st_undo["queries"])
        self.assertEqual(st_undo["queries"], st0["baseline_queries"])

    def test_project_manager_nested_tree_autosave_move_and_context_switch(self) -> None:
        import tempfile
        from engine.core.project_manager import ProjectManager

        with tempfile.TemporaryDirectory() as tmp_dir:
            pm = ProjectManager(tmp_dir)
            self.eng.project_manager = pm
            pm.ensure_initialized(self.eng)

            # 1. Создаём родительский проект и проверяем 3 файла (script.sql, project.json, reports.json)
            pm.create_project(
                self.eng,
                name="Маркетинг 2026",
                parent_rel_path="",
                clone_current=False,
                initial_sql="CREATE TABLE stg_leads (id INT);\nCREATE TABLE mart_leads AS SELECT id FROM stg_leads WHERE id > 10;",
            )
            parent_rel = pm.active_rel_path
            parent_dir = os.path.join(tmp_dir, parent_rel)
            self.assertTrue(os.path.isfile(os.path.join(parent_dir, "script.sql")))
            self.assertTrue(os.path.isfile(os.path.join(parent_dir, "project.json")))
            self.assertTrue(os.path.isfile(os.path.join(parent_dir, "reports.json")))

            # Сохраняем UI-состояние и отчёт Сыщика в родительском проекте
            pm.save_active_project(
                self.eng,
                ui_state={"active_tab": "graph", "is_readonly": True, "selected_node_id": "mart_leads"},
                detective_reports=[{"id": "rep_1", "seq": 1, "verdict": "Тестовый вердикт"}],
                description="Основной пайплайн маркетинга",
            )

            # 2. Создаём дочерний подпроект внутри «Маркетинг 2026»
            pm.create_project(
                self.eng,
                name="Подпроект_Лиды",
                parent_rel_path=parent_rel,
                clone_current=True,
            )
            child_rel = pm.active_rel_path
            self.assertTrue(child_rel.startswith(parent_rel + "/"))
            tree = pm.list_projects_tree()
            tree = pm.list_projects_tree()
            mkt_node = next((n for n in tree if n["rel_path"] == parent_rel), None)
            self.assertIsNotNone(mkt_node)
            self.assertEqual(len(mkt_node["children"]), 1)

            # 3. Меняем SQL в дочернем проекте, а затем переключаемся обратно в родительский
            self.eng.sync_script_text("SELECT 42 AS answer;")
            loaded = pm.load_project_into_engine(self.eng, parent_rel)
            self.assertIn("mart_leads", self.eng.queries)
            self.assertEqual(loaded["ui_state"]["active_tab"], "graph")
            self.assertTrue(loaded["ui_state"]["is_readonly"])
            self.assertEqual(len(loaded["detective_reports"]), 1)
            self.assertEqual(loaded["project_meta"]["description"], "Основной пайплайн маркетинга")

            # 4. Переносим дочерний подпроект в корень saved/
            moved_rel = pm.move_project(self.eng, child_rel, "")
            self.assertNotIn("/", moved_rel)
            root_paths = {n["rel_path"] for n in pm.list_projects_tree()}
            self.assertIn(moved_rel, root_paths)
            self.eng.project_manager = None

    def test_expand_star_on_values_table_alias_and_no_silent_pass(self) -> None:
        import ast as py_ast
        from pathlib import Path

        values_sql = (
            "CREATE TABLE payments_clean AS\n"
            "SELECT *\n"
            "FROM (VALUES (1001, 101, 'settled', 50.00), (1002, 101, 'settled', 40.00)) "
            "AS t(payment_id, order_id, payment_status, paid_amount);"
        )
        self.eng.sync_script_text(values_sql)
        state = self.eng.expand_star_projections("payments_clean")
        expanded_q = state["queries"]["payments_clean"].lower()
        for col_name in ("payment_id", "order_id", "payment_status", "paid_amount"):
            self.assertIn(col_name, expanded_q)
        self.assertNotIn("select *", expanded_q)

        # Проверяем через AST Python, что в ключевых модулях нет голых except ...: pass
        base_dir = Path(__file__).resolve().parent.parent
        checked_files = [
            base_dir / "engine" / "core" / "duckdb_sandbox.py",
            base_dir / "engine" / "core" / "workspace_store.py",
            base_dir / "engine" / "detective" / "detective_engine.py",
        ]
        for fpath in checked_files:
            if not fpath.exists():
                continue
            tree = py_ast.parse(fpath.read_text(encoding="utf-8"))
            for node in py_ast.walk(tree):
                if isinstance(node, py_ast.ExceptHandler):
                    if len(node.body) == 1 and isinstance(node.body[0], py_ast.Pass):
                        self.fail(f"Обнаружен тихий except: pass в файле {fpath.name} (строка {node.lineno})")

    def test_having_forbids_ungrouped_columns_and_warns_on_grouped_columns(self) -> None:
        """
        При GROUP BY:
        1) Неагрегированное условие по колонке НЕ из GROUP BY (o.promo_cd) -> FORBIDDEN для HAVING.
        2) Неагрегированное условие по колонке ИЗ GROUP BY (o.client_id, включая позиционный GROUP BY 1) -> WARNING (без ✅).
        3) Агрегатное условие (SUM(o.amount) > 100) -> ALLOWED для HAVING.
        """
        grp_sql = """
        CREATE TABLE raw_orders (order_id INT, client_id INT, amount DECIMAL(10, 2), promo_cd VARCHAR(20));
        CREATE TABLE mart_grp AS
        SELECT o.client_id, SUM(o.amount) AS total_amt
        FROM raw_orders AS o
        WHERE o.promo_cd = 'PRM_10' AND o.client_id = 1
        GROUP BY 1
        HAVING SUM(o.amount) > 100;
        """
        self.eng.sync_script_text(grp_sql)

        z_ungrouped = self.eng.evaluate_all_drop_zones("mart_grp|WHERE|0")
        self.assertEqual(z_ungrouped["mart_grp|HAVING"]["status"], "FORBIDDEN")
        self.assertIn("GROUP BY", z_ungrouped["mart_grp|HAVING"]["reason"])
        with self.assertRaises(ValueError):
            self.eng.move_predicate("mart_grp|WHERE|0", "mart_grp|HAVING")

        z_grouped = self.eng.evaluate_all_drop_zones("mart_grp|WHERE|1")
        self.assertEqual(z_grouped["mart_grp|HAVING"]["status"], "WARNING")
        self.assertNotIn("✅", z_grouped["mart_grp|HAVING"]["reason"])

        z_agg = self.eng.evaluate_all_drop_zones("mart_grp|HAVING|0")
        self.assertEqual(z_agg["mart_grp|WHERE"]["status"], "FORBIDDEN")

    def test_copy_predicate_ctrl_drag_duplicate_guard_and_undo(self) -> None:
        """
        Проверка Ctrl + Drag (copy_mode=True):
        1) Pushdown-копирование в CTE сохраняет оригинал и переписывает формулу в цели; повторное копирование блокирует дубль; Undo откатывает чисто.
        2) Копирование в стейджинг (sandbox) сохраняет оригинал в CTE, режет стейджинг, блокирует дубль и откатывается по Undo.
        3) Копирование внутри узла (WHERE -> JOIN ON) и Pullup с автопробросом колонки сохраняют исходник и не плодят дубли.
        """
        # 1. Pushdown-копирование: c.double_amount > 200 -> cte_clean (o.amount * 2 > 200)
        st_push = self.eng.move_predicate("mart_sales|WHERE|0", "mart_sales::cte::cte_clean|WHERE", copy_mode=True)
        mart_where_sqls = [p["sql"] for p in st_push["nodes"]["mart_sales"]["where_preds"]]
        cte_where_sqls = [p["sql"] for p in st_push["nodes"]["mart_sales::cte::cte_clean"]["where_preds"]]
        self.assertTrue(any("double_amount" in s for s in mart_where_sqls),
                        "Исходный предикат должен остаться в mart_sales!")
        self.assertTrue(any("o.amount * 2" in s and "200" in s for s in cte_where_sqls))
        self.assertIn("Копирование", st_push["graph_history"][0]["description"])

        # Защита от дубля при повторном копировании в тот же слот
        hist_len_before = len(self.eng.graph_history)
        st_dup = self.eng.move_predicate("mart_sales|WHERE|0", "mart_sales::cte::cte_clean|WHERE", copy_mode=True)
        self.assertTrue(st_dup.get("duplicate_skipped"))
        self.assertIn("уже присутствует", st_dup["last_log"])
        self.assertEqual(
            len(st_dup["nodes"]["mart_sales::cte::cte_clean"]["where_preds"]),
            len(cte_where_sqls),
            "Повторное копирование не должно добавлять дубликат в WHERE!",
        )
        self.assertEqual(len(self.eng.graph_history), hist_len_before)

        # Undo полностью откатывает копирование к baseline
        st_undo = self.eng.undo_graph_action()
        self.assertEqual(st_undo["queries"], st_undo["baseline_queries"])

        # 2. Копирование в стейджинг (raw_orders) + защита от дубля + Undo
        st_stg = self.eng.move_predicate("mart_sales::cte::cte_clean|WHERE|0", "raw_orders|WHERE", copy_mode=True)
        self.assertEqual(len(st_stg["nodes"]["mart_sales::cte::cte_clean"]["where_preds"]), 1)
        self.assertEqual(self.eng.staging_filters.get("raw_orders"), ["is_deleted = 0"])
        self.assertEqual(st_stg["execution"]["raw_orders"]["count"], 3)

        st_stg_dup = self.eng.move_predicate("mart_sales::cte::cte_clean|WHERE|0", "raw_orders|WHERE", copy_mode=True)
        self.assertTrue(st_stg_dup.get("duplicate_skipped"))
        self.assertEqual(len(self.eng.staging_filters.get("raw_orders", [])), 1)

        st_stg_undo = self.eng.undo_graph_action()
        self.assertFalse(self.eng.staging_filters.get("raw_orders"))
        self.assertEqual(st_stg_undo["execution"]["raw_orders"]["count"], 4)

        # 3. Копирование внутри узла (WHERE -> JOIN_0) + защита от дубля
        st_same = self.eng.move_predicate("mart_sales|WHERE|1", "mart_sales|JOIN_0", copy_mode=True)
        self.assertEqual(len(st_same["nodes"]["mart_sales"]["where_preds"]), 2)
        join0_preds = [p["sql"] for p in st_same["nodes"]["mart_sales"]["joins"][0]["on_preds"]]
        self.assertTrue(any("is_active" in s for s in join0_preds))

        st_same_dup = self.eng.move_predicate("mart_sales|WHERE|1", "mart_sales|JOIN_0", copy_mode=True)
        self.assertTrue(st_same_dup.get("duplicate_skipped"))
        self.assertEqual(len(st_same_dup["nodes"]["mart_sales"]["joins"][0]["on_preds"]), len(join0_preds))

        self.eng.undo_graph_action()

        # 4. Pullup-копирование из CTE в родителя с автопробросом колонки + защита от дубля + Undo
        st_pull = self.eng.move_predicate("mart_sales::cte::cte_clean|WHERE|0", "mart_sales|WHERE", copy_mode=True)
        self.assertEqual(len(st_pull["nodes"]["mart_sales::cte::cte_clean"]["where_preds"]), 1)
        mart_after_pull = [p["sql"] for p in st_pull["nodes"]["mart_sales"]["where_preds"]]
        self.assertTrue(any("c.is_deleted = 0" in s for s in mart_after_pull))
        self.assertIn("is_deleted", st_pull["queries"]["mart_sales"].lower())

        st_pull_dup = self.eng.move_predicate("mart_sales::cte::cte_clean|WHERE|0", "mart_sales|WHERE", copy_mode=True)
        self.assertTrue(st_pull_dup.get("duplicate_skipped"))
        self.assertEqual(len(st_pull_dup["nodes"]["mart_sales"]["where_preds"]), len(mart_after_pull))

        st_pull_undo = self.eng.undo_graph_action()
        self.assertEqual(st_pull_undo["queries"], st_pull_undo["baseline_queries"])

if __name__ == "__main__":
    unittest.main()