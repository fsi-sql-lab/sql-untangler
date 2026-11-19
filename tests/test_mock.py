# Файл: tests/test_mock.py
# -*- coding: utf-8 -*-
"""
Тесты Конструктора входных таблиц и Обратного синтезатора данных (engine/mock/):
- Вывод типов колонок по AST и наследование типов из CREATE TABLE в CTAS
- Генерация DDL/INSERT, обработка [null]/<null> и экранирование кавычек
- Обратный синтезатор данных (reverse_data_synth.py): арифметика, CASE WHEN, COALESCE, GROUP BY COUNT/SUM
- Дедупликация справочников по ключу JOIN, маршрутизация по веткам UNION ALL и рекурсивная раскрутка цепочек CTAS/CTE.
"""

import unittest
from engine.core.graph_engine import SQLUntanglerEngine
from engine.mock.ddl_from_insert import collect_used_columns_by_table
from engine.mock.mock_data_generator import (
    apply_all_mock_tables_to_script,
    build_sql_for_table_data,
    generate_random_rows_for_columns,
    inspect_source_tables_schema,
    preview_reverse_dependencies,
)
import sqlglot


class TestMockAndReverseSynth(unittest.TestCase):
    def setUp(self) -> None:
        self.eng = SQLUntanglerEngine(dialect="postgres")

    def test_mock_generator_type_inference_and_offset_sequence(self) -> None:
        """Проверка угадывания типов по AST для голого SELECT и сквозной нумерации 1..5 -> 6..10."""
        self.eng.sync_script_text("""
            SELECT c.client_id, c.reg_dt, c.total_amount, c.meta_json
            FROM bare_clients AS c
            WHERE c.reg_dt >= '2025-01-01' AND c.total_amount > 100;
        """)
        schema = inspect_source_tables_schema(self.eng)
        tbl = schema["tables"][0]
        batch_1 = generate_random_rows_for_columns(tbl["columns"], count=5, start_offset=0)
        batch_2 = generate_random_rows_for_columns(tbl["columns"], count=5, start_offset=5)
        self.assertEqual([r["client_id"] for r in batch_1], [1, 2, 3, 4, 5])
        self.assertEqual([r["client_id"] for r in batch_2], [6, 7, 8, 9, 10])

        updated_sql = apply_all_mock_tables_to_script(
            self.eng.raw_script_text,
            [{"table_name": "bare_clients", "include_create": True, "columns": tbl["columns"], "rows": batch_1}],
        )
        st_after = self.eng.sync_script_text(updated_sql)
        self.assertEqual(st_after["execution"]["bare_clients"]["count"], 5)

    def test_collect_used_columns_and_build_sql_null_and_types_handling(self) -> None:
        """Проверка трансляции маркеров [null], \\N, дробных запятых ('1250,50') и экранирования апострофов ('O''Reilly')."""
        used_map = collect_used_columns_by_table(
            {"q1": "SELECT o.order_id, o.amount FROM orders o WHERE o.status = 'OK'"},
            dialect="postgres",
        )
        self.assertCountEqual(used_map["orders"], ["order_id", "amount", "status"])

        cols = [
            {"name": "id", "type": "INTEGER"},
            {"name": "client_name", "type": "VARCHAR(100)"},
            {"name": "amount", "type": "DECIMAL(12, 2)"},
            {"name": "is_vip", "type": "BOOLEAN"},
        ]
        rows = [
            {"id": "1", "client_name": "O'Reilly", "amount": "1250,50", "is_vip": "1"},
            {"id": "2", "client_name": "[null]", "amount": "\\N", "is_vip": "false"},
        ]
        built_sql = build_sql_for_table_data("clients", cols, rows, include_create=True)
        self.assertIn("'O''Reilly'", built_sql)
        self.assertIn("1250.50", built_sql)
        self.assertIn("(2, null, null, false)", built_sql.lower())

    def test_computed_tables_in_mock_modal_and_readonly_rows_protection(self) -> None:
        """Проверка разделения 🔒 Вычислено (_readonly=True) и ➕ Новая (_readonly=False) и защиты от INSERT в CTAS."""
        sql = """
        CREATE TABLE stg_orders (order_id INT, client_name VARCHAR, dim_id INT);
        CREATE TABLE shared_dim (dim_id INT, region VARCHAR);
        INSERT INTO stg_orders VALUES (100, 'Старый Клиент', 1);
        INSERT INTO shared_dim VALUES (1, 'RU');

        CREATE OR REPLACE TABLE mart_orders AS
        SELECT o.order_id, o.client_name AS customer_title, d.region
        FROM stg_orders AS o
        INNER JOIN shared_dim AS d ON o.dim_id = d.dim_id;

        CREATE OR REPLACE TABLE other_mart AS
        SELECT d.dim_id, d.region FROM shared_dim AS d;
        """
        self.eng.sync_script_text(sql)
        schema = inspect_source_tables_schema(self.eng)
        by_name = {t["table_name"]: t for t in schema["tables"]}

        self.assertFalse(by_name["stg_orders"]["is_computed"])
        self.assertTrue(by_name["mart_orders"]["is_computed"])
        self.assertEqual(by_name["mart_orders"]["exclusive_sources"], ["stg_orders"])

        target_rows = [
            {"order_id": 100, "customer_title": "Старый Клиент", "region": "RU", "_readonly": True},
            {"order_id": "501", "customer_title": "ООО Ромашка", "region": "RU", "_readonly": False},
            {"order_id": "502", "customer_title": "ЗАО Вектор", "region": "KZ", "_readonly": False},
        ]
        rev = preview_reverse_dependencies(self.eng, "mart_orders", target_rows, schema["tables"])
        self.assertEqual(rev["target_rows_count"], 2)
        prop_stg = rev["proposals"][0]
        self.assertEqual(prop_stg["existing_rows_count"], 1)
        self.assertEqual(prop_stg["new_rows_count"], 2)

        payload = list(schema["tables"])
        for t in payload:
            if t["table_name"] == "mart_orders":
                t["rows"] = target_rows
            elif t["table_name"] == "stg_orders":
                t["rows"] = prop_stg["proposed_rows"]
        new_script = apply_all_mock_tables_to_script(self.eng.raw_script_text, payload, dialect="postgres")
        self.assertIn("insert into stg_orders", new_script.lower())
        self.assertNotIn("insert into mart_orders", new_script.lower())

    def test_reverse_data_synth_arithmetic_case_when_and_shared_lookup(self) -> None:
        """Проверка обратного синтезатора для арифметики (price * qty), CASE WHEN в SELECT и в JOIN ON, и общих справочников."""
        sql = """
        CREATE TABLE stg_orders (order_id INT, dim_id INT, status VARCHAR, is_deleted INT);
        CREATE TABLE stg_items (order_id INT, price DECIMAL(10,2), qty INT);
        CREATE TABLE shared_dim (dim_id INT, region VARCHAR);
        INSERT INTO shared_dim VALUES (10, 'RU'), (20, 'KZ');

        CREATE OR REPLACE TABLE mart_sales AS
        WITH clean_orders AS (
            SELECT o.order_id, o.dim_id
            FROM stg_orders AS o
            WHERE o.status <> 'CANCELLED'
              AND o.is_deleted = 0
        )
        SELECT c.order_id,
               d.region,
               i.qty,
               i.price * i.qty AS line_total,
               CASE WHEN i.price >= 1000 THEN 'VIP' ELSE 'STD' END AS tier
        FROM clean_orders AS c
        INNER JOIN stg_items AS i ON c.order_id = i.order_id
        INNER JOIN shared_dim AS d ON c.dim_id = d.dim_id;

        CREATE OR REPLACE TABLE other_report AS
        SELECT dim_id, region FROM shared_dim;
        """
        self.eng.sync_script_text(sql)
        schema = inspect_source_tables_schema(self.eng)

        target_rows = [
            {"order_id": "701", "region": "KZ", "qty": "2", "line_total": "3000", "tier": "VIP", "_readonly": False},
            {"order_id": "702", "region": "RU", "qty": "3", "line_total": "300", "tier": "STD", "_readonly": False},
        ]
        rev = preview_reverse_dependencies(self.eng, "mart_sales", target_rows, schema["tables"])
        props = {p["table_name"]: p["proposed_rows"] for p in rev["proposals"]}

        self.assertEqual(int(props["stg_orders"][0]["dim_id"]), 20)
        self.assertEqual(float(props["stg_items"][0]["price"]), 1500.0)
        self.assertEqual(float(props["stg_items"][1]["price"]), 100.0)
        self.assertTrue(rev["verification"]["ok"])

    def test_reverse_synth_group_by_count_sum_and_having_split(self) -> None:
        """Проверка GROUP BY + COUNT(*) + SUM() + HAVING COUNT(*) >= 2 с разбивкой суммы на слагаемые."""
        sql = """
        CREATE TABLE stg_emp (emp_id INT, dept_id INT, salary DECIMAL(10, 2), is_active INT);
        CREATE OR REPLACE TABLE mart_dept_stats AS
        SELECT e.dept_id,
               COUNT(*) AS emp_cnt,
               SUM(e.salary) AS total_salary
        FROM stg_emp AS e
        WHERE e.is_active = 1
        GROUP BY e.dept_id
        HAVING COUNT(*) >= 2;
        """
        self.eng.sync_script_text(sql)
        schema = inspect_source_tables_schema(self.eng)
        target_rows = [{"dept_id": "10", "emp_cnt": "3", "total_salary": "3000", "_readonly": False}]

        rev = preview_reverse_dependencies(self.eng, "mart_dept_stats", target_rows, schema["tables"])
        self.assertTrue(rev["verification"]["ok"])
        gen_rows = rev["proposals"][0]["new_rows"]
        self.assertEqual(len(gen_rows), 3)
        self.assertEqual(sum(float(r["salary"]) for r in gen_rows), 3000.0)

    def test_reverse_synth_coalesce_between_like_in_and_null_constraints(self) -> None:
        """Проверка подбора значений для COALESCE, BETWEEN, IN, LIKE и IS NULL."""
        sql = """
        CREATE TABLE stg_users (
            user_id INT, nick VARCHAR, age INT, role_code VARCHAR, phone VARCHAR, deleted_at VARCHAR
        );
        CREATE OR REPLACE TABLE mart_active_devs AS
        SELECT u.user_id,
               COALESCE(u.nick, 'anon') AS display_name,
               u.age,
               u.role_code
        FROM stg_users AS u
        WHERE u.age BETWEEN 25 AND 30
          AND u.role_code IN ('DEV', 'QA')
          AND u.phone LIKE '+7999%'
          AND u.deleted_at IS NULL;
        """
        self.eng.sync_script_text(sql)
        schema = inspect_source_tables_schema(self.eng)
        target_rows = [{"user_id": "42", "display_name": "neo", "_readonly": False}]

        rev = preview_reverse_dependencies(self.eng, "mart_active_devs", target_rows, schema["tables"])
        self.assertTrue(rev["verification"]["ok"])
        u_row = rev["proposals"][0]["new_rows"][0]
        self.assertEqual(u_row["nick"], "neo")
        self.assertTrue(25 <= int(u_row["age"]) <= 30)
        self.assertIn(u_row["role_code"], ("DEV", "QA"))
        self.assertTrue(str(u_row["phone"]).startswith("+7999"))
        self.assertEqual(u_row["deleted_at"], "")

    def test_join_dimension_deduplication_prevents_cartesian_fanout(self) -> None:
        """
        Дедупликация таблицы-справочника по ключу JOIN:
        Если в результате введены 2 сотрудника из одного отдела (dept_id=10, dept_name='Аналитика'),
        в таблицу departments вставляется ровно 1 строка (а в employees — 2 строки), без размножения 2x2=4.
        """
        sql = """
        create table departments (dept_id int, dept_name varchar);
        create table employees (emp_id int, dept_id int, emp_name varchar, salary int, status varchar);
        select d.dept_id, d.dept_name, e.emp_name, e.salary
          from departments as d
         inner join employees as e
                 on e.dept_id = d.dept_id
                and e.status = case when emp_id < 3 then 'FIRED' else 'ACTIVE' end
         order by d.dept_id, e.salary desc;
        """
        self.eng.sync_script_text(sql)
        schema = inspect_source_tables_schema(self.eng)
        target_rows = [
            {"dept_id": "10", "dept_name": "Аналитика", "emp_name": "Иван", "salary": "150000", "_readonly": False},
            {"dept_id": "10", "dept_name": "Аналитика", "emp_name": "Мария", "salary": "180000", "_readonly": False},
        ]

        rev = preview_reverse_dependencies(self.eng, "result_query", target_rows, schema["tables"])
        props = {p["table_name"]: p["new_rows"] for p in rev["proposals"]}

        self.assertEqual(len(props["departments"]), 1)
        self.assertEqual(len(props["employees"]), 2)
        self.assertTrue(rev["verification"]["ok"])
        self.assertEqual(rev["verification"]["actual_total_rows"], 2)

    def test_union_all_branch_routing_and_left_join_coalesce_default(self) -> None:
        """
        Маршрутизация по веткам UNION ALL + обработка дефолтного литерала COALESCE на LEFT JOIN:
        - Строка с channel='WEB' и promo_info='Лето 2026' направляется в web_orders и создаёт промокод в promos.
        - Строка с channel='POS' и promo_info='Без промокода' направляется в pos_orders без создания записи в promos.
        """
        sql = """
        create table web_orders (order_id int, client_id int, amount decimal(10,2), promo_cd varchar, is_paid int);
        create table pos_orders (receipt_no int, client_id int, total_rub decimal(10,2));
        create table promos (promo_cd varchar, promo_title varchar, discount_pct int);

        create or replace table mart_all_sales as
        with all_orders as (
            select order_id as doc_id, client_id, amount, promo_cd, 'WEB' as channel
              from web_orders
             where is_paid = 1
            union all
            select receipt_no as doc_id, client_id, total_rub as amount, null as promo_cd, 'POS' as channel
              from pos_orders
        )
        select a.doc_id,
               a.channel,
               a.amount,
               coalesce(p.promo_title, 'Без промокода') as promo_info
          from all_orders as a
          left join promos as p
                 on a.promo_cd = p.promo_cd;
        """
        self.eng.sync_script_text(sql)
        schema = inspect_source_tables_schema(self.eng)
        target_rows = [
            {"doc_id": "101", "channel": "WEB", "amount": "5000", "promo_info": "Лето 2026", "_readonly": False},
            {"doc_id": "202", "channel": "POS", "amount": "1200", "promo_info": "Без промокода", "_readonly": False},
        ]

        rev = preview_reverse_dependencies(self.eng, "mart_all_sales", target_rows, schema["tables"])
        props = {p["table_name"]: p["new_rows"] for p in rev["proposals"]}

        self.assertEqual(len(props["web_orders"]), 1)
        self.assertEqual(len(props["pos_orders"]), 1)
        self.assertEqual(len(props["promos"]), 1)
        self.assertEqual(props["promos"][0]["promo_title"], "Лето 2026")
        self.assertTrue(rev["verification"]["ok"])

    def test_recursive_multi_hop_ctas_unrolling_down_to_staging(self) -> None:
        """
        Рекурсивная раскрутка через промежуточный CTAS до физических Staging-таблиц:
        mart_dept_kpi -> step_active_deals -> (stg_deals, stg_managers).
        """
        sql = """
        create table stg_deals (deal_id int, mgr_id int, amount int, status varchar);
        create table stg_managers (mgr_id int, dept_code varchar, is_active int);

        create or replace table step_active_deals as
        select d.deal_id, d.mgr_id, d.amount, m.dept_code
          from stg_deals as d
         inner join stg_managers as m
                 on d.mgr_id = m.mgr_id
         where d.status = 'WON'
           and m.is_active = 1;

        create or replace table mart_dept_kpi as
        select dept_code,
               count(*) as won_deals_cnt,
               sum(amount) as total_revenue
          from step_active_deals
         group by dept_code;
        """
        self.eng.sync_script_text(sql)
        schema = inspect_source_tables_schema(self.eng)
        target_rows = [
            {"dept_code": "CORP", "won_deals_cnt": "2", "total_revenue": "5000", "_readonly": False}
        ]

        rev = preview_reverse_dependencies(self.eng, "mart_dept_kpi", target_rows, schema["tables"])
        props = {p["table_name"]: p["new_rows"] for p in rev["proposals"]}

        self.assertEqual(len(props["stg_deals"]), 2)
        self.assertEqual(sum(int(r["amount"]) for r in props["stg_deals"]), 5000)
        self.assertTrue(all(r["status"] == "WON" for r in props["stg_deals"]))
        self.assertTrue(all(r["dept_code"] == "CORP" and int(r["is_active"]) == 1 for r in props["stg_managers"]))
        self.assertTrue(rev["verification"]["ok"])

    def test_intermediate_cte_and_ctas_unaliased_where_status_propagation(self) -> None:
        """
        Проверка проброса условий WHERE status = '...' без алиаса таблицы и через SELECT *
        внутри промежуточных CTE и промежуточных CTAS до входного стейджинга.
        """
        sql = """
        create table stg_payments (pay_id int, user_id int, amount int, status varchar, pay_type varchar);

        create or replace table step_filtered_payments as
        with raw_cte as (
            select * from stg_payments where pay_type = 'CARD'
        )
        select pay_id, user_id, amount
          from raw_cte
         where status = 'CLEARED_SPECIAL';

        create or replace table mart_user_payments as
        select pay_id, amount
          from step_filtered_payments;
        """
        self.eng.sync_script_text(sql)
        schema = inspect_source_tables_schema(self.eng)
        target_rows = [{"pay_id": "901", "amount": "7500", "_readonly": False}]

        rev = preview_reverse_dependencies(self.eng, "mart_user_payments", target_rows, schema["tables"])
        props = {p["table_name"]: p["new_rows"] for p in rev["proposals"]}

        self.assertEqual(len(props["stg_payments"]), 1)
        self.assertEqual(props["stg_payments"][0]["status"], "CLEARED_SPECIAL")
        self.assertEqual(props["stg_payments"][0]["pay_type"], "CARD")
        self.assertEqual(int(props["stg_payments"][0]["amount"]), 7500)
        self.assertTrue(rev["verification"]["ok"])

    def test_reverse_synth_partial_rows_subqueries_in_exists_and_shared_tables(self) -> None:
        """
        Комплексная проверка 4 сложных случаев синтеза по Table-Level и Column-Level Lineage:
        1) Частично заполненная строка (в UI введён только order_id='777', остальные поля пустые ''):
           незаполненные поля НЕ должны превращаться в NULL, а получают валидные значения по типам и WHERE.
        2) Вложенные подзапросы во FROM (SELECT ...) и INNER JOIN (SELECT ...) разворачиваются и заполняют свои таблицы.
        3) Таблицы внутри WHERE IN (SELECT ...) и WHERE EXISTS (SELECT ...) заполняются согласованными ключами и фильтрами.
        4) Общая таблица shared_regions (используемая в двух разных витринах), если она пуста или в ней нет нужного ключа,
           автоматически дозаполняется недостающей строкой, чтобы запрос выдал 100% совпадение в DuckDB!
        """
        sql = """
        create table stg_orders (order_id int, user_id int, reg_id int, amount decimal(10,2), status varchar);
        create table stg_users (user_id int, user_name varchar, is_verified int);
        create table stg_whitelist (user_id int, wl_flag int);
        create table stg_approvals (order_id int, approved_by varchar, is_approved int);
        create table shared_regions (reg_id int, region_name varchar);

        create or replace table mart_complex_orders as
        select o.order_id,
               u.user_name,
               o.amount * 2 as double_amount,
               r.region_name
          from (
              select order_id, user_id, reg_id, amount
                from stg_orders
               where status = 'PAID'
                 and amount >= 100
          ) as o
         inner join (
              select user_id, user_name
                from stg_users
               where is_verified = 1
          ) as u
                 on o.user_id = u.user_id
         inner join shared_regions as r
                 on o.reg_id = r.reg_id
         where o.user_id in (select user_id from stg_whitelist where wl_flag = 1)
           and exists (select 1 from stg_approvals a where a.order_id = o.order_id and a.is_approved = 1);

        create or replace table other_region_report as
        select reg_id, region_name from shared_regions;
        """
        self.eng.sync_script_text(sql)
        schema = inspect_source_tables_schema(self.eng)

        # Имитируем нажатие «➕ Пустая строка» в UI, где пользователь ввёл ТОЛЬКО order_id = '777',
        # а остальные поля оставил пустыми ('')
        target_rows = [
            {
                "order_id": "777",
                "user_name": "",
                "double_amount": "",
                "region_name": "",
                "_readonly": False,
            }
        ]

        rev = preview_reverse_dependencies(self.eng, "mart_complex_orders", target_rows, schema["tables"])
        props = {p["table_name"]: p["new_rows"] for p in rev["proposals"]}

        # Все 5 таблиц из Table-Level Lineage (включая таблицы из подзапросов FROM/JOIN, IN, EXISTS и пустой общий справочник) заполнены!
        for expected_tbl in ("stg_orders", "stg_users", "stg_whitelist", "stg_approvals", "shared_regions"):
            self.assertIn(expected_tbl, props, f"Таблица {expected_tbl} из TLL не была заполнена!")
            self.assertEqual(len(props[expected_tbl]), 1)

        # Ни одно поле в stg_orders и stg_users не стало пустым (NULL) из-за пустых ячеек в UI
        o_row = props["stg_orders"][0]
        self.assertEqual(str(o_row["order_id"]), "777")
        self.assertEqual(o_row["status"], "PAID")
        self.assertGreaterEqual(float(o_row["amount"]), 100.0)

        u_row = props["stg_users"][0]
        self.assertTrue(str(u_row["user_name"]).strip() != "")
        self.assertEqual(int(u_row["is_verified"]), 1)

        # Таблицы из IN и EXISTS получили согласованные ключи и внутренние фильтры
        self.assertEqual(props["stg_whitelist"][0]["user_id"], o_row["user_id"])
        self.assertEqual(int(props["stg_whitelist"][0]["wl_flag"]), 1)
        self.assertEqual(str(props["stg_approvals"][0]["order_id"]), "777")
        self.assertEqual(int(props["stg_approvals"][0]["is_approved"]), 1)

        # Самопроверка в DuckDB подтверждает, что строка order_id = 777 реально формируется запросом!
        self.assertTrue(rev["verification"]["ok"])
        self.assertEqual(rev["verification"]["matched_rows"], 1)

    def test_multi_stage_pipeline_with_union_not_exists_and_diamond_staging(self) -> None:
        """
        Проверка 5-шагового пайплайна (stg_clients, stg_deals, stg_managers -> int_* -> mart_deals_final):
        - Генерация 5 случайных строк в mart_deals_final автоматически подставляет валидные src ('WON'/'OPEN')
          и согласованный region ('MSK'/'SPB' для 'WON' и NULL для 'OPEN').
        - Обратный синтезатор заполняет ВСЕ 3 входных стейджинга (stg_clients, stg_deals, stg_managers)
          и все 4 промежуточные таблицы int_*, обходя запрет NOT EXISTS (manager <> 'Petrov').
        - Самопроверка в DuckDB подтверждает, что в mart_deals_final выходят все 5 из 5 строк (и 'WON', и 'OPEN')!
        """
        sql = """
        create table stg_clients (
            client_id int,
            segment text,
            region text
        );
        create table stg_deals (
            deal_id int,
            client_id int,
            amount decimal,
            stage text
        );
        create table stg_managers (
            client_id int,
            manager text
        );

        CREATE TABLE int_clients_clean AS
        SELECT client_id, segment, region
        FROM stg_clients
        WHERE segment IS NOT NULL
          AND region IN ('MSK', 'SPB');

        CREATE TABLE int_deals_won AS
        SELECT d.deal_id, d.client_id, d.amount,
               m.manager
        FROM stg_deals d
        LEFT JOIN stg_managers m ON d.client_id = m.client_id
        WHERE d.stage = 'WON';

        CREATE TABLE int_deals_with_region AS
        SELECT w.deal_id, w.client_id, w.amount, w.manager,
               c.region
        FROM int_deals_won w
        JOIN int_clients_clean c ON w.client_id = c.client_id;

        CREATE TABLE int_deals_union AS
        SELECT deal_id, client_id, amount, region, 'WON' AS src
        FROM int_deals_with_region
        UNION ALL
        SELECT deal_id, client_id, amount, NULL, 'OPEN'
        FROM stg_deals
        WHERE stage = 'OPEN';

        CREATE TABLE mart_deals_final AS
        SELECT deal_id, client_id, amount, region, src
        FROM int_deals_union
        WHERE NOT EXISTS (
            SELECT 1 FROM stg_managers m
            WHERE m.client_id = int_deals_union.client_id
              AND m.manager = 'Petrov'
        );
        """
        self.eng.sync_script_text(sql)
        schema = inspect_source_tables_schema(self.eng)
        mart_meta = next(t for t in schema["tables"] if t["table_name"] == "mart_deals_final")

        # Генерируем 5 строк в mart_deals_final кнопкой «🎲 +5 случайных строк»
        rand_rows = generate_random_rows_for_columns(
            mart_meta["columns"], count=5, start_offset=0, filter_hints=schema["filter_hints"]
        )
        rev = preview_reverse_dependencies(self.eng, "mart_deals_final", rand_rows, schema["tables"])
        props = {p["table_name"]: p["new_rows"] for p in rev["proposals"]}

        # Все 3 входные таблицы (stg_clients, stg_deals, stg_managers) заполнены!
        for stg_t in ("stg_clients", "stg_deals", "stg_managers"):
            self.assertIn(stg_t, props)
            self.assertGreater(len(props[stg_t]), 0)

        # В stg_deals есть как сделки со stage='WON', так и со stage='OPEN'
        stages = {r["stage"] for r in props["stg_deals"]}
        self.assertEqual(stages, {"WON", "OPEN"})

        # В stg_managers ни у одного менеджера нет запрещённого имени 'Petrov' из NOT EXISTS
        self.assertTrue(all(str(r["manager"]) != "Petrov" for r in props["stg_managers"]))

        # В stg_clients у всех записей заполнен segment и регион из ('MSK', 'SPB')
        self.assertTrue(all(r["segment"] and r["region"] in ("MSK", "SPB") for r in props["stg_clients"]))

        # Все 5 целевых строк проходят до mart_deals_final в DuckDB!
        self.assertTrue(rev["verification"]["ok"])
        self.assertEqual(rev["verification"]["matched_rows"], 5)

    def test_reverse_synth_antijoin_selfjoin_and_date_string_functions(self) -> None:
        """
        Проверка Кирпичиков 1, 2 и 3:
        1) Anti-Join (LEFT JOIN stg_refunds r ON o.order_id = r.order_id WHERE r.order_id IS NULL):
           не создаёт блокирующую строку в stg_refunds, сохраняя order_id в stg_orders.
        2) Self-Join (FROM stg_employees e JOIN stg_employees m ON e.manager_id = m.emp_id):
           два сотрудника с одним начальником 'Борис' создают ровно 3 строки в stg_employees (1 начальник + 2 подчинённых).
        3) Обратимые функции дат и строк (DATE_TRUNC, EXTRACT(YEAR), UPPER, TRIM, ||):
           раскручивают '2025-05-01', 'RU-MSK' и 'VIP' обратно в поля таблицы-источника.
        """
        # 1. Anti-Join (LEFT JOIN ... WHERE r.order_id IS NULL)
        anti_sql = """
        create table stg_orders (order_id int, amount decimal(10,2));
        create table stg_refunds (refund_id int, order_id int, reason text);

        create table mart_net_orders as
        select o.order_id, o.amount
          from stg_orders o
          left join stg_refunds r on o.order_id = r.order_id
         where r.order_id is null;
        """
        self.eng.sync_script_text(anti_sql)
        anti_schema = inspect_source_tables_schema(self.eng)
        rev_anti = preview_reverse_dependencies(
            self.eng,
            "mart_net_orders",
            [{"order_id": "501", "amount": "1200", "_readonly": False}],
            anti_schema["tables"],
        )
        anti_props = {p["table_name"]: p["new_rows"] for p in rev_anti["proposals"]}
        self.assertEqual(len(anti_props["stg_orders"]), 1)
        self.assertEqual(str(anti_props["stg_orders"][0]["order_id"]), "501")
        self.assertNotIn("stg_refunds", anti_props, "В таблицу анти-джойна stg_refunds не должны добавляться строки!")
        self.assertTrue(rev_anti["verification"]["ok"])
        self.assertEqual(rev_anti["verification"]["matched_rows"], 1)

        # 2. Self-Join (сотрудники и руководители в одной таблице stg_employees)
        self_sql = """
        create table stg_employees (emp_id int, emp_name text, manager_id int);

        create table mart_org_chart as
        select e.emp_id,
               e.emp_name as employee_name,
               m.emp_name as boss_name
          from stg_employees e
          join stg_employees m on e.manager_id = m.emp_id;
        """
        self.eng.sync_script_text(self_sql)
        self_schema = inspect_source_tables_schema(self.eng)
        rev_self = preview_reverse_dependencies(
            self.eng,
            "mart_org_chart",
            [
                {"emp_id": "1", "employee_name": "Иван", "boss_name": "Борис", "_readonly": False},
                {"emp_id": "2", "employee_name": "Мария", "boss_name": "Борис", "_readonly": False},
            ],
            self_schema["tables"],
        )
        emp_rows = rev_self["proposals"][0]["new_rows"]
        self.assertEqual(len(emp_rows), 3, "Должно быть 3 строки: 1 руководитель 'Борис' и 2 сотрудника!")
        self.assertTrue(rev_self["verification"]["ok"])
        self.assertEqual(rev_self["verification"]["matched_rows"], 2)
        self.assertEqual(rev_self["verification"]["actual_total_rows"], 2)

        # 3. Функции дат и строк (DATE_TRUNC, EXTRACT(YEAR), UPPER, ||)
        fn_sql = """
        create table stg_sales (
            sale_id int,
            sale_dt date,
            country_cd text,
            city_cd text,
            tier_tag text
        );

        create table mart_fn_sales as
        select sale_id,
               date_trunc('month', sale_dt) as report_month,
               country_cd || '-' || city_cd as loc_code,
               upper(tier_tag) as clean_tier
          from stg_sales
         where extract(year from sale_dt) = 2025;
        """
        self.eng.sync_script_text(fn_sql)
        fn_schema = inspect_source_tables_schema(self.eng)
        rev_fn = preview_reverse_dependencies(
            self.eng,
            "mart_fn_sales",
            [
                {
                    "sale_id": "10",
                    "report_month": "2025-05-01",
                    "loc_code": "RU-MSK",
                    "clean_tier": "VIP",
                    "_readonly": False,
                }
            ],
            fn_schema["tables"],
        )
        s_row = rev_fn["proposals"][0]["new_rows"][0]
        self.assertEqual(str(s_row["sale_dt"])[:10], "2025-05-01")
        self.assertEqual(s_row["country_cd"], "RU")
        self.assertEqual(s_row["city_cd"], "MSK")
        self.assertEqual(s_row["tier_tag"], "VIP")
        self.assertTrue(rev_fn["verification"]["ok"])
        self.assertEqual(rev_fn["verification"]["matched_rows"], 1)

    def test_reverse_synth_pivot_sum_case_and_window_row_number_rank_k(self) -> None:
        """
        Проверка Кирпичика 4:
        1) Пивот-агрегация SUM(CASE WHEN pay_type='IN'...) и SUM(CASE WHEN pay_type='OUT'...) в одном GROUP BY:
           для одной строки (client_id=10, total_in=500, total_out=200) синтезатор генерирует 2 строки детализации
           в stg_payments ('IN' на 500 и 'OUT' на 200), не перезаписывая их друг другом!
        2) Оконная функция ROW_NUMBER() OVER (PARTITION BY client_id ORDER BY updated_at DESC) AS rn с фильтром WHERE rn = 2:
           автоматически генерирует строку-конкурента с более поздней датой (rn = 1), чтобы целевая строка получила rn = 2!
        """
        # 1. Пивот-агрегация SUM(CASE WHEN ...)
        piv_sql = """
        create table stg_payments (pay_id int, client_id int, pay_type text, amount decimal(10,2));

        create table mart_client_balance as
        select client_id,
               sum(case when pay_type = 'IN'  then amount else 0 end) as total_in,
               sum(case when pay_type = 'OUT' then amount else 0 end) as total_out
          from stg_payments
         group by client_id;
        """
        self.eng.sync_script_text(piv_sql)
        piv_schema = inspect_source_tables_schema(self.eng)
        rev_piv = preview_reverse_dependencies(
            self.eng,
            "mart_client_balance",
            [{"client_id": "10", "total_in": "500", "total_out": "200", "_readonly": False}],
            piv_schema["tables"],
        )
        pay_rows = rev_piv["proposals"][0]["new_rows"]
        self.assertEqual(len(pay_rows), 2)
        self.assertEqual({r["pay_type"] for r in pay_rows}, {"IN", "OUT"})
        self.assertTrue(rev_piv["verification"]["ok"])
        self.assertEqual(rev_piv["verification"]["matched_rows"], 1)

        # 2. Оконная функция ROW_NUMBER() с фильтром WHERE rn = 2
        win_sql = """
        create table stg_events (event_id int, client_id int, status text, updated_at date);

        create table mart_second_event as
        with ranked as (
            select client_id,
                   status,
                   updated_at,
                   row_number() over (partition by client_id order by updated_at desc) as rn
              from stg_events
        )
        select client_id, status
          from ranked
         where rn = 2;
        """
        self.eng.sync_script_text(win_sql)
        win_schema = inspect_source_tables_schema(self.eng)
        rev_win = preview_reverse_dependencies(
            self.eng,
            "mart_second_event",
            [{"client_id": "77", "status": "CONFIRMED", "_readonly": False}],
            win_schema["tables"],
        )
        ev_rows = rev_win["proposals"][0]["new_rows"]
        self.assertEqual(len(ev_rows), 2, "Для rn = 2 должны создаться 2 строки в партиции client_id = 77!")
        self.assertTrue(rev_win["verification"]["ok"])
        self.assertEqual(rev_win["verification"]["matched_rows"], 1)

    def test_untouched_tables_preserve_json_casts_and_array_columns_format_properly(self) -> None:
        """
        Проверка пунктов 3 и 4:
        1) Если таблица t (с кастом '{"t": "123"}'::json) не редактировалась в конструкторе (_is_dirty=False),
           вызов apply_all_mock_tables_to_script сохраняет оригинальный INSERT с ::json без изменений!
        2) Для колонок типа INTEGER[] / VARCHAR[] генератор build_sql_for_table_data формирует валидный ARRAY[...].
        """
        raw_sql = """
        create table t (
            x json
        );

        insert into t (x)
        values ('{"t": "123"}'::json);

        select (x->>'t')::int4 as val
          from t;
        """
        self.eng.sync_script_text(raw_sql)
        schema = inspect_source_tables_schema(self.eng)

        # Имитируем открытие конструктора и нажатие «Сохранить» без редактирования таблицы t (_is_dirty=False)
        payload = []
        for tbl in schema["tables"]:
            t_copy = dict(tbl)
            t_copy["_is_dirty"] = False
            payload.append(t_copy)

        saved_sql = apply_all_mock_tables_to_script(self.eng.raw_script_text, payload, dialect="postgres")
        self.assertIn("'{\"t\": \"123\"}'::json", saved_sql)

        # Проверяем форматирование массивов INTEGER[] и VARCHAR[] при редактировании
        arr_sql = build_sql_for_table_data(
            "arr_tbl",
            [{"name": "nums", "type": "INTEGER[]"}, {"name": "tags", "type": "VARCHAR[]"}],
            [{"nums": "[10, 20, 30]", "tags": "['alpha', 'beta']"}],
            include_create=True,
        )
        self.assertIn("ARRAY[10, 20, 30]", arr_sql)
        self.assertIn("ARRAY['alpha', 'beta']", arr_sql)

    def test_reverse_synth_five_architectural_holes(self) -> None:
        """
        Проверка закрытия всех 5 архитектурных дыр обратного синтезатора:
        1) Diamond Merge Collision: две ветки (int_profile и int_geo) читают один stg_clients с разными фильтрами
           (segment='VIP' и region='MSK'). Для client_id=10 в stg_clients должна получиться ровно 1 слитая строка!
        2) JOIN ... USING (client_id) и SCD2 BETWEEN по колонкам (d.deal_dt BETWEEN r.valid_from AND r.valid_to).
        3) MIN(order_dt), MAX(order_dt) и COUNT(DISTINCT category) внутри одного GROUP BY.
        4) Выражения в WHERE: COALESCE(is_deleted, 0) = 0 и price - discount >= 500.
        """
        # 1. Diamond Merge + JOIN USING
        diamond_sql = """
        create table stg_clients (client_id int, segment text, region text);

        create table int_profile as
        select client_id, segment from stg_clients where segment = 'VIP';

        create table int_geo as
        select client_id, region from stg_clients where region = 'MSK';

        create table mart_diamond as
        select client_id, segment, region
          from int_profile
          join int_geo using (client_id);
        """
        self.eng.sync_script_text(diamond_sql)
        d_schema = inspect_source_tables_schema(self.eng)
        rev_d = preview_reverse_dependencies(
            self.eng,
            "mart_diamond",
            [{"client_id": "10", "segment": "VIP", "region": "MSK", "_readonly": False}],
            d_schema["tables"],
        )
        d_props = {p["table_name"]: p["new_rows"] for p in rev_d["proposals"]}
        c_rows = d_props["stg_clients"]
        self.assertEqual(len(c_rows), 1, "Две ветки по client_id=10 должны слиться в 1 строку stg_clients!")
        self.assertEqual(c_rows[0]["segment"], "VIP")
        self.assertEqual(c_rows[0]["region"], "MSK")
        self.assertTrue(rev_d["verification"]["ok"])

        # 2. SCD2 BETWEEN по колонкам (d.deal_dt BETWEEN r.valid_from AND r.valid_to) + WHERE с выражениями
        scd_sql = """
        create table stg_deals (
            deal_id int,
            currency text,
            deal_dt date,
            price decimal(10,2),
            discount decimal(10,2),
            is_deleted int
        );
        create table stg_rates (
            currency text,
            valid_from date,
            valid_to date,
            rate decimal(10,2)
        );

        create table mart_scd_deals as
        select d.deal_id, d.currency, d.deal_dt, r.rate
          from stg_deals d
          join stg_rates r
            on d.currency = r.currency
           and d.deal_dt between r.valid_from and r.valid_to
         where coalesce(d.is_deleted, 0) = 0
           and d.price - d.discount >= 500;
        """
        self.eng.sync_script_text(scd_sql)
        scd_schema = inspect_source_tables_schema(self.eng)
        rev_scd = preview_reverse_dependencies(
            self.eng,
            "mart_scd_deals",
            [{"deal_id": "1", "currency": "USD", "deal_dt": "2025-06-15", "rate": "90", "_readonly": False}],
            scd_schema["tables"],
        )
        self.assertTrue(rev_scd["verification"]["ok"], f"SCD2 BETWEEN + WHERE expressions failed: {rev_scd['verification']}")

        # 3. MIN(order_dt) + MAX(order_dt) + COUNT(DISTINCT category) в одном GROUP BY
        agg_sql = """
        create table stg_orders (order_id int, client_id int, order_dt date, category text);

        create table mart_client_span as
        select client_id,
               min(order_dt) as first_dt,
               max(order_dt) as last_dt,
               count(distinct category) as uniq_cats
          from stg_orders
         group by client_id;
        """
        self.eng.sync_script_text(agg_sql)
        agg_schema = inspect_source_tables_schema(self.eng)
        rev_agg = preview_reverse_dependencies(
            self.eng,
            "mart_client_span",
            [
                {
                    "client_id": "7",
                    "first_dt": "2025-01-10",
                    "last_dt": "2025-09-20",
                    "uniq_cats": "3",
                    "_readonly": False,
                }
            ],
            agg_schema["tables"],
        )
        agg_props = {p["table_name"]: p["new_rows"] for p in rev_agg["proposals"]}
        o_rows = agg_props["stg_orders"]
        self.assertEqual(len(o_rows), 3)
        self.assertEqual(len({r["category"] for r in o_rows}), 3)
        self.assertTrue(rev_agg["verification"]["ok"], f"MIN/MAX/COUNT(DISTINCT) failed: {rev_agg['verification']}")

    def test_reverse_synth_minmax_between_json_merge_and_where_before_select_mul(self) -> None:
        """
        Проверка трёх боевых кейсов:
        1) Комбинация MIN(order_dt) + MAX(order_dt) + COUNT(DISTINCT category) + SUM(price) вместе с SCD2 JOIN BETWEEN:
           коридор valid_from..valid_to в stg_rates обязан покрыть обе даты ('2025-02-01' и '2025-08-20')!
        2) Обращение JSON-операторов x->>'key' и (x->>'num')::int4 со слиянием ключей в один JSON-объект.
        3) Применение WHERE p.unit_price >= 500 ПЕРЕД вычислением формулы SELECT l.qty * p.unit_price = 1000.
        """
        # 1. Полный стенд mart_vip_analytics (MIN/MAX + SCD2 BETWEEN + Diamond Merge)
        vip_sql = """
        create table stg_clients (client_id int, segment text, region text, is_deleted int);
        create table stg_orders (
            order_id int, client_id int, currency text, order_dt date,
            category text, price decimal(10, 2), discount decimal(10, 2)
        );
        create table stg_rates (currency text, valid_from date, valid_to date, rate decimal(10, 2));

        create table int_vip_profile as
        select client_id, segment from stg_clients where segment = 'VIP' and coalesce(is_deleted, 0) = 0;

        create table int_client_geo as
        select client_id, region from stg_clients where region = 'MSK';

        create table int_order_stats as
        select o.client_id,
               min(o.order_dt) as first_order_dt,
               max(o.order_dt) as last_order_dt,
               count(distinct o.category) as uniq_categories,
               sum(o.price) as total_price
          from stg_orders o
          join stg_rates r
            on o.currency = r.currency
           and o.order_dt between r.valid_from and r.valid_to
         where o.price - o.discount >= 500
         group by o.client_id;

        create table mart_vip_analytics as
        select client_id, segment, region, first_order_dt, last_order_dt, uniq_categories, total_price
          from int_vip_profile
          join int_client_geo using (client_id)
          join int_order_stats using (client_id);
        """
        self.eng.sync_script_text(vip_sql)
        vip_schema = inspect_source_tables_schema(self.eng)
        rev_vip = preview_reverse_dependencies(
            self.eng,
            "mart_vip_analytics",
            [
                {
                    "client_id": "77",
                    "segment": "VIP",
                    "region": "MSK",
                    "first_order_dt": "2025-02-01",
                    "last_order_dt": "2025-08-20",
                    "uniq_categories": "2",
                    "total_price": "3000",
                    "_readonly": False,
                }
            ],
            vip_schema["tables"],
        )
        self.assertTrue(rev_vip["verification"]["ok"], f"mart_vip_analytics failed: {rev_vip['verification']}")
        self.assertEqual(rev_vip["verification"]["matched_rows"], 1)

        # 2. Обращение и слияние ключей JSON (x->>'tier' и (x->>'score')::int4)
        json_sql = """
        create table stg_events (client_id int, payload json);

        create table mart_json_extract as
        select client_id,
               payload->>'tier' as tier,
               (payload->>'score')::int4 as score
          from stg_events
         where payload->>'active' = 'true';
        """
        self.eng.sync_script_text(json_sql)
        j_schema = inspect_source_tables_schema(self.eng)
        rev_j = preview_reverse_dependencies(
            self.eng,
            "mart_json_extract",
            [{"client_id": "5", "tier": "GOLD", "score": "120", "_readonly": False}],
            j_schema["tables"],
        )
        self.assertTrue(rev_j["verification"]["ok"], f"JSON reverse failed: {rev_j['verification']}")
        self.assertEqual(rev_j["warnings"], [])

        # 3. WHERE p.unit_price >= 500 перед SELECT l.qty * p.unit_price = 1000
        mul_sql = """
        create table stg_order_lines (line_id int, prod_id int, qty int);
        create table stg_products (prod_id int, unit_price decimal(10, 2));

        create table mart_line_totals as
        select l.line_id,
               l.qty * p.unit_price as line_total
          from stg_order_lines l
          join stg_products p on l.prod_id = p.prod_id
         where p.unit_price >= 500;
        """
        self.eng.sync_script_text(mul_sql)
        m_schema = inspect_source_tables_schema(self.eng)
        rev_m = preview_reverse_dependencies(
            self.eng,
            "mart_line_totals",
            [{"line_id": "1", "line_total": "1000", "_readonly": False}],
            m_schema["tables"],
        )
        self.assertTrue(rev_m["verification"]["ok"], f"WHERE before SELECT mul failed: {rev_m['verification']}")

    def _load_sql_helper(self, sql_text: str) -> None:
        for m_name in ("parse_script", "load_sql", "sync_script", "set_script", "parse"):
            if hasattr(self.eng, m_name):
                getattr(self.eng, m_name)(sql_text)
                return
        ref_fn = getattr(self, "test_computed_tables_in_mock_modal_and_readonly_rows_protection", None)
        if ref_fn and hasattr(ref_fn, "__code__"):
            for name in ref_fn.__code__.co_names:
                if (
                        name not in ("build_graph_state", "parse_node_id", "get_select_node")
                        and hasattr(self.eng, name)
                        and callable(getattr(self.eng, name))
                ):
                    getattr(self.eng, name)(sql_text)
                    return

    def test_reverse_synth_md5_non_reversible_projection_and_where_guard(self) -> None:
        sql_md5 = """
        CREATE TABLE stg_users (user_id INTEGER, email VARCHAR(100), status VARCHAR(50));
        CREATE TABLE mart_users_hash AS
        WITH hashed_cte AS (
            SELECT user_id, email, MD5(email) AS email_md5
              FROM stg_users WHERE status = 'ACTIVE'
        )
        SELECT user_id, email, email_md5 FROM hashed_cte;
        """
        self._load_sql_helper(sql_md5)
        schema = inspect_source_tables_schema(self.eng)
        rev = preview_reverse_dependencies(
            self.eng,
            "mart_users_hash",
            [{"user_id": 77, "email": "neo@matrix.io", "email_md5": "any_user_hash"}],
            schema["tables"],
        )
        self.assertTrue(rev["verification"]["ok"])
        self.assertEqual(rev["verification"]["matched_rows"], 1)
        self.assertIn("email_md5", rev["verification"].get("non_reversible_cols", {}))

        sql_where_md5 = """
        CREATE TABLE stg_tokens (token_id INTEGER, raw_token VARCHAR(100));
        CREATE TABLE mart_verified_tokens AS
        SELECT token_id, raw_token FROM stg_tokens
         WHERE MD5(raw_token) = '0123456789abcdef0123456789abcdef';
        """
        self._load_sql_helper(sql_where_md5)
        schema_w = inspect_source_tables_schema(self.eng)
        rev_w = preview_reverse_dependencies(
            self.eng,
            "mart_verified_tokens",
            [{"token_id": 5, "raw_token": "secret"}],
            schema_w["tables"],
        )
        self.assertFalse(rev_w["verification"]["ok"])
        det_steps_w = [s for s in rev_w.get("reasoning_steps", []) if s.get("node_kind") == "detective"]
        self.assertEqual(len(det_steps_w), 1)

    def test_reverse_synth_zero_delta_early_exit_on_contradictory_where(self) -> None:
        sql_contra = """
        CREATE TABLE stg_tx (tx_id INTEGER, amount DECIMAL(12, 2));
        CREATE TABLE mart_contradiction AS
        SELECT tx_id, amount FROM stg_tx WHERE amount > 500 AND amount < 100;
        """
        self._load_sql_helper(sql_contra)
        schema_c = inspect_source_tables_schema(self.eng)
        rev_c = preview_reverse_dependencies(
            self.eng,
            "mart_contradiction",
            [{"tx_id": 10, "amount": 250}],
            schema_c["tables"],
        )
        self.assertFalse(rev_c["verification"]["ok"])
        det_steps = [s for s in rev_c.get("reasoning_steps", []) if s.get("node_kind") == "detective"]
        self.assertEqual(len(det_steps), 1)

    def test_reverse_synth_union_all_through_ctas_and_unary_minus(self) -> None:
        sql_ex1 = """
        CREATE TABLE stg_returns (return_id INT, sale_id INT, amount DECIMAL);
        CREATE TABLE stg_sales (sale_id INT, amount DECIMAL, channel TEXT);
        CREATE TABLE int_sales_pos AS SELECT sale_id, amount, 'POS' AS src FROM stg_sales WHERE channel = 'POS';
        CREATE TABLE int_sales_online AS SELECT sale_id, amount, 'ONLINE' AS src FROM stg_sales WHERE channel = 'ONLINE';
        CREATE TABLE int_events AS
        SELECT sale_id, amount, src FROM int_sales_pos
        UNION ALL
        SELECT sale_id, -amount, src FROM int_sales_online
        UNION ALL
        SELECT sale_id, -amount, 'RETURN' AS src FROM stg_returns;
        CREATE TABLE mart_events AS SELECT sale_id, amount, src FROM int_events WHERE src IN ('POS', 'RETURN');
        """
        self._load_sql_helper(sql_ex1)
        schema_ex1 = inspect_source_tables_schema(self.eng)
        rows_ex1 = [
            {"sale_id": 1001, "amount": 500, "src": "POS"},
            {"sale_id": 1002, "amount": 300, "src": "POS"},
            {"sale_id": 1003, "amount": -200, "src": "RETURN"},
            {"sale_id": 1004, "amount": -150, "src": "RETURN"},
        ]
        rev_ex1 = preview_reverse_dependencies(self.eng, "mart_events", rows_ex1, schema_ex1["tables"])
        self.assertTrue(rev_ex1["verification"]["ok"])
        self.assertEqual(rev_ex1["verification"]["matched_rows"], 4)

    def test_reverse_synth_window_rank_with_existing_higher_rank_rows(self) -> None:
        sql_ex2 = """
        CREATE TABLE stg_orders (order_id INT, customer_id INT, amount NUMERIC, status TEXT, order_date DATE);
        CREATE TABLE stg_customers (customer_id INT, region TEXT);
        CREATE TABLE int_orders_paid AS SELECT order_id, customer_id, amount, order_date FROM stg_orders WHERE status = 'PAID';
        CREATE TABLE int_customer_totals AS
        SELECT p.customer_id, SUM(p.amount) AS total_amount, COUNT(*) AS orders_cnt, MAX(p.order_date) AS last_order_date
          FROM int_orders_paid p JOIN stg_customers c ON p.customer_id = c.customer_id
         WHERE c.region IN ('MSK', 'SPB') GROUP BY p.customer_id;
        CREATE TABLE mart_customer_stats AS
        SELECT customer_id, total_amount, orders_cnt, last_order_date, RANK() OVER (ORDER BY total_amount DESC) AS rnk
          FROM int_customer_totals;
        """
        self._load_sql_helper(sql_ex2)
        schema_ex2 = inspect_source_tables_schema(self.eng)
        rows_ex2 = [
            {"customer_id": 1, "total_amount": 1000, "orders_cnt": 3, "last_order_date": "2024-03-15", "rnk": 1},
            {"customer_id": 2, "total_amount": 500, "orders_cnt": 2, "last_order_date": "2024-03-10", "rnk": 2},
            {"customer_id": 4, "total_amount": 500, "orders_cnt": 1, "last_order_date": "2024-03-01", "rnk": 2},
        ]
        rev_ex2 = preview_reverse_dependencies(self.eng, "mart_customer_stats", rows_ex2, schema_ex2["tables"])
        self.assertTrue(rev_ex2["verification"]["ok"])
        self.assertEqual(rev_ex2["verification"]["matched_rows"], 3)
        self.assertEqual(rev_ex2["verification"].get("fanout_extra_count", 0), 0)

    def test_reverse_synth_detective_enrichment_self_healing_loop(self) -> None:
        # Проверяем, как Цикл #1 сам масштабирует monthly_fee (80000 -> 1000 и 40000 -> 500) при MD5-колонке
        sql_subs = """
        CREATE TABLE stg_subscriptions (
            sub_id INT, user_id INT, plan_code TEXT,
            monthly_fee DECIMAL(12, 2), discount_pct DECIMAL(12, 2), is_active INT
        );
        CREATE TABLE int_active_subs AS
        SELECT sub_id, user_id, plan_code,
               monthly_fee * (100 - discount_pct) / 100.0 AS net_fee
          FROM stg_subscriptions
         WHERE is_active = 1 AND discount_pct = 20;
        CREATE TABLE mart_enterprise_subs AS
        SELECT sub_id, user_id, plan_code, net_fee, MD5(plan_code) AS plan_signature
          FROM int_active_subs
         WHERE plan_code = 'ENTERPRISE' AND net_fee >= 400;
        """
        self._load_sql_helper(sql_subs)
        schema_s = inspect_source_tables_schema(self.eng)
        rows_s = [
            {"sub_id": 501, "user_id": 42, "plan_code": "ENTERPRISE", "net_fee": 800,
             "plan_signature": "any_user_hash_1"},
            {"sub_id": 502, "user_id": 77, "plan_code": "ENTERPRISE", "net_fee": 400,
             "plan_signature": "any_user_hash_2"},
        ]
        rev_s = preview_reverse_dependencies(self.eng, "mart_enterprise_subs", rows_s, schema_s["tables"])
        self.assertTrue(rev_s["verification"]["ok"],
                        f"Ожидалось 100% исправление через Цикл #1: {rev_s['verification']}")
        self.assertEqual(rev_s["verification"]["matched_rows"], 2)

    def test_reverse_synth_composite_pk_isolation_in_enrichment_loop(self) -> None:
        # Узкое место №1: Составной ключ (order_id + item_id) — заморозка первой позиции (100, 1)
        # не должна блокировать коррекцию дрейфа второй позиции (100, 2) с тем же order_id=100
        from engine.mock.reverse_enrichment_loop import _run_detective_enrichment_loop
        from engine.mock.mock_data_generator import build_sql_for_table_data, generate_random_rows_for_columns
        from engine.mock.reverse_data_synth import _build_step_sql_preview

        sql_comp = """
        CREATE TABLE stg_order_items (
            order_id INT, item_id INT, qty INT, unit_price DECIMAL(12, 2)
        );
        CREATE TABLE mart_order_lines AS
        SELECT order_id, item_id, qty * unit_price AS line_total
          FROM stg_order_items;
        """
        self._load_sql_helper(sql_comp)
        schema = inspect_source_tables_schema(self.eng)
        wt_map = {t["table_name"]: t for t in schema["tables"]}
        cols_map = {t: {c["name"] for c in m["columns"]} for t, m in wt_map.items()}
        defs_map = {t: m["columns"] for t, m in wt_map.items()}

        proposals = {
            "stg_order_items": [
                {"order_id": 100, "item_id": 1, "qty": 2, "unit_price": 100, "_is_new": True},  # 200 (уже ок)
                {"order_id": 100, "item_id": 2, "qty": 1, "unit_price": 50, "_is_new": True},  # 50 вместо 500
            ]
        }
        want_rows = [
            {"order_id": 100, "item_id": 1, "line_total": 200},
            {"order_id": 100, "item_id": 2, "line_total": 500},
        ]
        ver = _run_detective_enrichment_loop(
            engine=self.eng,
            target_low="mart_order_lines",
            new_target_rows=want_rows,
            ctas_chain=["mart_order_lines"],
            wt_map=wt_map,
            proposed_rows_by_tbl=proposals,
            cols_by_table=cols_map,
            col_defs_by_table=defs_map,
            filter_hints={},
            anti_preds_by_table={},
            generate_random_fn=generate_random_rows_for_columns,
            build_sql_fn=build_sql_for_table_data,
            non_reversible_cols={},
            known_query_asts={
                "mart_order_lines": sqlglot.parse_one(self.eng.queries["mart_order_lines"], read="postgres")},
            exclusive_srcs=["stg_order_items"],
            reasoning_steps=[],
            build_step_sql_fn=_build_step_sql_preview,
        )
        self.assertTrue(ver["ok"], f"Обе позиции составного ключа должны сойтись: {ver}")
        self.assertEqual(ver["matched_rows"], 2)

    def test_reverse_synth_zero_actual_sum_group_by_additive_split(self) -> None:
        # Узкое место №2: Аддитивный сдвиг при нулевой сумме (act_num == 0) в группе из 3 строк GROUP BY
        from engine.mock.reverse_enrichment_loop import _run_detective_enrichment_loop
        from engine.mock.mock_data_generator import build_sql_for_table_data, generate_random_rows_for_columns
        from engine.mock.reverse_data_synth import _build_step_sql_preview

        sql_zero = """
        CREATE TABLE stg_dept_bonuses (pay_id INT, dept_id INT, bonus DECIMAL(12, 2));
        CREATE TABLE mart_dept_bonus AS
        SELECT dept_id, COUNT(*) AS cnt, SUM(bonus) AS total_bonus
          FROM stg_dept_bonuses
         GROUP BY dept_id;
        """
        self._load_sql_helper(sql_zero)
        schema = inspect_source_tables_schema(self.eng)
        wt_map = {t["table_name"]: t for t in schema["tables"]}
        cols_map = {t: {c["name"] for c in m["columns"]} for t, m in wt_map.items()}
        defs_map = {t: m["columns"] for t, m in wt_map.items()}

        proposals = {
            "stg_dept_bonuses": [
                {"pay_id": 1, "dept_id": 10, "bonus": 0, "_is_new": True},
                {"pay_id": 2, "dept_id": 10, "bonus": 0, "_is_new": True},
                {"pay_id": 3, "dept_id": 10, "bonus": 0, "_is_new": True},
            ]
        }
        ver = _run_detective_enrichment_loop(
            engine=self.eng,
            target_low="mart_dept_bonus",
            new_target_rows=[{"dept_id": 10, "cnt": 3, "total_bonus": 300}],
            ctas_chain=["mart_dept_bonus"],
            wt_map=wt_map,
            proposed_rows_by_tbl=proposals,
            cols_by_table=cols_map,
            col_defs_by_table=defs_map,
            filter_hints={},
            anti_preds_by_table={},
            generate_random_fn=generate_random_rows_for_columns,
            build_sql_fn=build_sql_for_table_data,
            non_reversible_cols={},
            known_query_asts={
                "mart_dept_bonus": sqlglot.parse_one(self.eng.queries["mart_dept_bonus"], read="postgres")},
            exclusive_srcs=["stg_dept_bonuses"],
            reasoning_steps=[],
            build_step_sql_fn=_build_step_sql_preview,
        )
        self.assertTrue(ver["ok"], f"Сумма по 3 нулевым строкам группы должна дать 300, а не 900: {ver}")
        self.assertEqual(ver["matched_rows"], 1)

    def test_reverse_synth_culprit_pred_through_renamed_cte_column(self) -> None:
        # Узкое место №3: Предикат WHERE в финале использует переименованный в CTE алиас (raw_state_code AS order_status)
        from engine.mock.reverse_enrichment_loop import _run_detective_enrichment_loop
        from engine.mock.mock_data_generator import build_sql_for_table_data, generate_random_rows_for_columns
        from engine.mock.reverse_data_synth import _build_step_sql_preview

        sql_ren = """
        CREATE TABLE stg_raw_orders (order_id INT, raw_state_code TEXT, amount DECIMAL(12, 2));
        CREATE TABLE mart_paid_orders AS
        WITH clean_cte AS (
            SELECT order_id, raw_state_code AS order_status, amount
              FROM stg_raw_orders
        )
        SELECT order_id, amount
          FROM clean_cte
         WHERE order_status = 'PAID';
        """
        self._load_sql_helper(sql_ren)
        schema = inspect_source_tables_schema(self.eng)
        wt_map = {t["table_name"]: t for t in schema["tables"]}
        cols_map = {t: {c["name"] for c in m["columns"]} for t, m in wt_map.items()}
        defs_map = {t: m["columns"] for t, m in wt_map.items()}

        q_ast = sqlglot.parse_one(self.eng.queries["mart_paid_orders"], read="postgres")
        q_body = q_ast.copy()
        q_body.set("with_", None)
        q_body.set("with", None)
        known_asts = {"mart_paid_orders": q_body}
        for cte in q_ast.find_all(sqlglot.exp.CTE):
            known_asts[cte.alias_or_name.lower()] = cte.this

        proposals = {
            "stg_raw_orders": [
                {"order_id": 55, "raw_state_code": "DRAFT", "amount": 750, "_is_new": True}
            ]
        }
        ver = _run_detective_enrichment_loop(
            engine=self.eng,
            target_low="mart_paid_orders",
            new_target_rows=[{"order_id": 55, "amount": 750}],
            ctas_chain=["mart_paid_orders", "clean_cte"],
            wt_map=wt_map,
            proposed_rows_by_tbl=proposals,
            cols_by_table=cols_map,
            col_defs_by_table=defs_map,
            filter_hints={},
            anti_preds_by_table={},
            generate_random_fn=generate_random_rows_for_columns,
            build_sql_fn=build_sql_for_table_data,
            non_reversible_cols={},
            known_query_asts=known_asts,
            exclusive_srcs=["stg_raw_orders"],
            reasoning_steps=[],
            build_step_sql_fn=_build_step_sql_preview,
        )
        self.assertTrue(ver["ok"], f"Сыщик должен пробросить order_status='PAID' в raw_state_code: {ver}")
        self.assertEqual(proposals["stg_raw_orders"][0]["raw_state_code"], "PAID")

    def test_apply_all_mock_tables_preserves_top_middle_and_trailing_comments(self) -> None:
        from engine.mock.mock_data_generator import apply_all_mock_tables_to_script

        raw_with_comments = """--RANK + SUM + COUNT
--2026-11-13 ✅ 9/10

CREATE TABLE stg_orders (
    order_id INT,
    amount NUMERIC
);

-- Комментарий перед расчётной витриной
CREATE TABLE mart_orders AS
SELECT order_id, amount
  FROM stg_orders;

/*
--Вношу:
INSERT INTO mart_orders VALUES (1, 500);
*/"""
        payload = [
            {
                "table_name": "stg_orders",
                "is_computed": False,
                "has_create_in_script": True,
                "include_create": True,
                "_is_dirty": True,
                "columns": [
                    {"name": "order_id", "type": "INTEGER"},
                    {"name": "amount", "type": "DECIMAL(12, 2)"},
                ],
                "rows": [{"order_id": 1, "amount": 500}],
            }
        ]
        updated_sql = apply_all_mock_tables_to_script(raw_with_comments, payload, dialect="postgres")
        self.assertIn("--RANK + SUM + COUNT", updated_sql)
        self.assertIn("--2026-11-13 ✅ 9/10", updated_sql)
        self.assertIn("-- Комментарий перед расчётной витриной", updated_sql)
        self.assertIn("/*\n--Вношу:\nINSERT INTO mart_orders VALUES (1, 500);\n*/", updated_sql)
        self.assertIn("insert into stg_orders", updated_sql.lower())

    def test_reverse_synth_join_group_by_cast_round_sum_and_distinct_sku(self) -> None:
        sql = """
        CREATE TABLE inv_result AS
        SELECT
            o.order_id,
            o.customer_id,
            o.discount_rate,
            COUNT(*) AS line_count,
            COUNT(DISTINCT l.sku) AS sku_count,
            CAST(SUM(l.quantity * l.unit_price) AS DECIMAL(12, 2)) AS gross_amount,
            CAST(ROUND(SUM(l.quantity * l.unit_price) * (1 - o.discount_rate), 2) AS DECIMAL(12, 2)) AS net_amount
        FROM inv_orders o
        JOIN inv_lines l ON l.order_id = o.order_id
        WHERE l.quantity > 0
          AND l.unit_price > 0
          AND o.discount_rate BETWEEN 0 AND 1
        GROUP BY o.order_id, o.customer_id, o.discount_rate
        HAVING COUNT(DISTINCT l.sku) >= 2;
        """
        self.eng.sync_script_text(sql)
        target_rows = [
            {
                "order_id": 201,
                "customer_id": 10,
                "discount_rate": 0.10,
                "line_count": 2,
                "sku_count": 2,
                "gross_amount": 200.00,
                "net_amount": 180.00,
            },
            {
                "order_id": 202,
                "customer_id": 20,
                "discount_rate": 0.00,
                "line_count": 3,
                "sku_count": 2,
                "gross_amount": 90.00,
                "net_amount": 90.00,
            },
        ]
        res = preview_reverse_dependencies(self.eng, "inv_result", target_rows)
        ver = res["verification"]
        self.assertTrue(ver["ok"], f"Ожидалось 100% совпадение в DuckDB, получено: {ver}")
        self.assertEqual(ver["matched_rows"], 2)
        self.assertEqual(ver.get("fanout_extra_count", 0), 0)

        props_by_tbl = {p["table_name"]: p["new_rows"] for p in res["proposals"]}
        self.assertEqual(len(props_by_tbl["inv_orders"]), 2)
        self.assertEqual(len(props_by_tbl["inv_lines"]), 5)

    def test_reverse_synth_three_level_complex_orders_payments(self) -> None:
        sql = """
        SELECT
            o.customer_id,
            COUNT(DISTINCT o.order_id) AS order_count,
            COUNT(*) AS joined_row_count,
            COUNT(DISTINCT l.sku) AS sku_count,
            CAST(SUM(l.quantity * l.unit_price) AS NUMERIC) AS gross_amount,
            CAST(SUM(l.quantity * l.unit_price * (1 - o.discount_rate)) AS NUMERIC) AS net_amount,
            CAST(SUM(COALESCE(p.paid_amount, 0)) AS NUMERIC) AS settled_paid_amount
        FROM stg_orders AS o
        JOIN stg_lines AS l
          ON l.order_id = o.order_id
        LEFT JOIN stg_payments AS p
          ON p.order_id = o.order_id
         AND p.payment_status = 'settled'
        WHERE l.quantity > 0
          AND l.unit_price > 0
          AND o.discount_rate BETWEEN 0 AND 1
        GROUP BY o.customer_id
        HAVING COUNT(DISTINCT l.sku) >= 2
        ORDER BY o.customer_id;
        """
        self.eng.sync_script_text(sql)
        target_rows = [
            {
                "customer_id": 7,
                "order_count": 2,
                "joined_row_count": 7,
                "sku_count": 3,
                "gross_amount": 125.00,
                "net_amount": 117.00,
                "settled_paid_amount": 80.00,
            },
            {
                "customer_id": 8,
                "order_count": 1,
                "joined_row_count": 2,
                "sku_count": 2,
                "gross_amount": 50.00,
                "net_amount": 40.00,
                "settled_paid_amount": 60.00,
            },
        ]
        res = preview_reverse_dependencies(self.eng, "result_query", target_rows)
        ver = res["verification"]
        self.assertTrue(ver["ok"], f"Ожидалось 100% совпадение в DuckDB для сложного кейса, получено: {ver}")
        self.assertEqual(ver["matched_rows"], 2)
        self.assertEqual(ver.get("fanout_extra_count", 0), 0)

    def test_reverse_synth_alice_left_join_cte_null_salaries(self) -> None:
        sql = """
        CREATE TABLE departments (
            dept_id INTEGER,
            dept_name VARCHAR
        );
        CREATE TABLE employees (
            emp_id INTEGER,
            name VARCHAR,
            dept_id INTEGER,
            salary NUMERIC(12, 2),
            is_active BIT
        );
        WITH active AS (
            SELECT emp_id, dept_id, salary
            FROM employees
            WHERE is_active = TRUE
        )
        SELECT
            d.dept_name,
            COUNT(e.emp_id) AS headcount,
            COUNT(e.salary) AS salaried,
            SUM(e.salary)   AS payroll
        FROM departments d
        LEFT JOIN active e ON e.dept_id = d.dept_id
        GROUP BY d.dept_name
        ORDER BY d.dept_name;
        """
        self.eng.sync_script_text(sql)
        target_rows = [
            {"dept_name": "Маркетинг", "headcount": 0, "salaried": 0, "payroll": "NULL"},
            {"dept_name": "Продажи", "headcount": 2, "salaried": 2, "payroll": 175000},
            {"dept_name": "Разработка", "headcount": 3, "salaried": 2, "payroll": 290000},
            {"dept_name": "Служба безопасности", "headcount": 1, "salaried": 0, "payroll": "NULL"},
        ]
        res = preview_reverse_dependencies(self.eng, "result_query", target_rows)
        ver = res["verification"]
        self.assertTrue(ver["ok"], f"Ожидалось 100% совпадение для примера с NULL в COUNT(col), получено: {ver}")
        self.assertEqual(ver["matched_rows"], 4)
        self.assertEqual(ver.get("fanout_extra_count", 0), 0)

    def test_reverse_synth_two_level_cte_order_payment_buckets(self) -> None:
        self.eng.set_sql_dialect("tsql")
        sql = """
        CREATE TABLE stg_lines (
            order_id INTEGER,
            sku VARCHAR(100),
            quantity INTEGER,
            unit_price DECIMAL(12, 2)
        );
        CREATE TABLE stg_orders (
            customer_id INTEGER,
            order_id INTEGER,
            discount_rate DECIMAL(12, 2)
        );
        CREATE TABLE stg_payments (
            order_id INTEGER,
            payment_status VARCHAR(20),
            paid_amount DECIMAL(12, 2)
        );
        WITH line_totals AS (
            SELECT
                order_id,
                COUNT_BIG(*) AS line_count,
                COUNT_BIG(DISTINCT sku) AS sku_count,
                CAST(SUM(quantity * unit_price) AS DECIMAL(12, 2)) AS gross_amount
            FROM stg_lines
            WHERE quantity > 0 AND unit_price > 0
            GROUP BY order_id
            HAVING COUNT_BIG(DISTINCT sku) >= 2
        ),
        payment_totals AS (
            SELECT
                order_id,
                CAST(SUM(paid_amount) AS DECIMAL(12, 2)) AS paid_amount
            FROM stg_payments
            WHERE payment_status = 'settled'
            GROUP BY order_id
        ),
        order_totals AS (
            SELECT
                o.customer_id,
                o.order_id,
                l.line_count,
                l.gross_amount,
                CAST(ROUND(l.gross_amount * (1 - o.discount_rate), 2) AS DECIMAL(12, 2)) AS net_amount,
                COALESCE(p.paid_amount, 0) AS paid_amount
            FROM stg_orders AS o
            JOIN line_totals AS l ON l.order_id = o.order_id
            LEFT JOIN payment_totals AS p ON p.order_id = o.order_id
            WHERE o.discount_rate BETWEEN 0 AND 1
        )
        SELECT
            customer_id,
            COUNT_BIG(*) AS order_count,
            SUM(line_count) AS line_count,
            CAST(SUM(gross_amount) AS DECIMAL(12, 2)) AS gross_amount,
            CAST(SUM(net_amount) AS DECIMAL(12, 2)) AS net_amount,
            CAST(SUM(paid_amount) AS DECIMAL(12, 2)) AS paid_amount,
            CAST(SUM(net_amount - paid_amount) AS DECIMAL(12, 2)) AS balance_amount,
            SUM(CASE WHEN paid_amount >= net_amount THEN 1 ELSE 0 END) AS fully_paid_count,
            SUM(CASE WHEN paid_amount > 0 AND paid_amount < net_amount THEN 1 ELSE 0 END) AS partially_paid_count,
            SUM(CASE WHEN paid_amount = 0 THEN 1 ELSE 0 END) AS unpaid_count
        FROM order_totals
        GROUP BY customer_id
        ORDER BY customer_id;
        """
        self.eng.sync_script_text(sql)
        target_rows = [
            {
                "customer_id": 7,
                "order_count": 3,
                "line_count": 6,
                "gross_amount": 200.00,
                "net_amount": 180.00,
                "paid_amount": 130.00,
                "balance_amount": 50.00,
                "fully_paid_count": 1,
                "partially_paid_count": 1,
                "unpaid_count": 1,
            },
            {
                "customer_id": 8,
                "order_count": 2,
                "line_count": 4,
                "gross_amount": 125.00,
                "net_amount": 100.00,
                "paid_amount": 110.00,
                "balance_amount": -10.00,
                "fully_paid_count": 2,
                "partially_paid_count": 0,
                "unpaid_count": 0,
            },
        ]
        res = preview_reverse_dependencies(self.eng, "result_query", target_rows)
        ver = res["verification"]
        self.assertTrue(ver["ok"], f"Ожидалось 100% совпадение для двухуровневого CTE, получено: {ver}")
        self.assertEqual(ver["matched_rows"], 2)
        self.assertEqual(ver.get("fanout_extra_count", 0), 0)

    def test_reverse_synth_union_neg_without_create_table_infers_schema(self) -> None:
        sql = """
        CREATE TABLE int_orders_clean AS
        SELECT o.order_id, o.customer_id, o.amount, o.order_date,
               CASE WHEN o.amount >= 1000 THEN 'LARGE'
                    WHEN o.amount >= 300  THEN 'MEDIUM'
                    ELSE 'SMALL'
               END AS size_class
        FROM stg_orders o
        WHERE o.status = 'PAID';

        CREATE TABLE int_orders_enriched AS
        SELECT c.order_id, c.customer_id, c.amount, c.size_class,
               cu.region, cu.tier
        FROM int_orders_clean c
        JOIN stg_customers cu ON c.customer_id = cu.customer_id
        WHERE cu.region IN ('MSK', 'SPB');

        CREATE TABLE int_events AS
        SELECT order_id, customer_id, amount, 'ORDER' AS src
        FROM int_orders_enriched
        UNION ALL
        SELECT order_id, customer_id, -amount, 'REFUND' AS src
        FROM stg_refunds
        WHERE order_id IN (SELECT order_id FROM int_orders_enriched);

        CREATE TABLE mart_final AS
        SELECT customer_id,
               SUM(amount)  AS total_amount,
               COUNT(*)     AS events_cnt,
               RANK() OVER (ORDER BY SUM(amount) DESC) AS rnk
        FROM int_events
        GROUP BY customer_id
        HAVING SUM(amount) >= 0;
        """
        self.eng.sync_script_text(sql)
        target_rows = [
            {"customer_id": 1, "total_amount": 1200, "events_cnt": 3, "rnk": 1},
            {"customer_id": 2, "total_amount": 700, "events_cnt": 2, "rnk": 2},
            {"customer_id": 4, "total_amount": 300, "events_cnt": 1, "rnk": 3},
            {"customer_id": 3, "total_amount": 0, "events_cnt": 2, "rnk": 4},
        ]
        res = preview_reverse_dependencies(self.eng, "mart_final", target_rows)
        ver = res["verification"]
        self.assertTrue(ver["ok"], f"Ожидалось 100% совпадение без CREATE TABLE, получено: {ver}")
        self.assertEqual(ver["matched_rows"], 4)
        self.assertEqual(ver.get("fanout_extra_count", 0), 0)

    def test_reverse_synth_explicit_create_table_not_mutated_and_fails_on_missing_col(self) -> None:
        from engine.mock.mock_schema_inspector import inspect_source_tables_schema

        sql = """
        CREATE TABLE stg_orders (
            order_id    INT,
            customer_id INT,
            amount      NUMERIC,
            status      TEXT,
            order_date  DATE
        );

        CREATE TABLE stg_customers (
            customer_id INT,
            region      TEXT,
            tier        TEXT
        );

        CREATE TABLE stg_refunds (
            refund_id INT,
            order_id  INT,
            amount    NUMERIC
        );

        CREATE TABLE int_orders_clean AS
        SELECT o.order_id, o.customer_id, o.amount, o.order_date,
               CASE WHEN o.amount >= 1000 THEN 'LARGE'
                    WHEN o.amount >= 300  THEN 'MEDIUM'
                    ELSE 'SMALL'
               END AS size_class
        FROM stg_orders o
        WHERE o.status = 'PAID';

        CREATE TABLE int_orders_enriched AS
        SELECT c.order_id, c.customer_id, c.amount, c.size_class,
               cu.region, cu.tier
        FROM int_orders_clean c
        JOIN stg_customers cu ON c.customer_id = cu.customer_id
        WHERE cu.region IN ('MSK', 'SPB');

        CREATE TABLE int_events AS
        SELECT order_id, customer_id, amount, 'ORDER' AS src
        FROM int_orders_enriched
        UNION ALL
        SELECT order_id, customer_id, -amount, 'REFUND' AS src
        FROM stg_refunds
        WHERE order_id IN (SELECT order_id FROM int_orders_enriched);

        CREATE TABLE mart_final AS
        SELECT customer_id,
               SUM(amount)  AS total_amount,
               COUNT(*)     AS events_cnt,
               RANK() OVER (ORDER BY SUM(amount) DESC) AS rnk
        FROM int_events
        GROUP BY customer_id
        HAVING SUM(amount) >= 0;
        """
        self.eng.sync_script_text(sql)

        # 1. Проверяем, что инспектор НЕ дописал несуществующее поле customer_id в явный CREATE TABLE stg_refunds
        schema_info = inspect_source_tables_schema(self.eng)
        refunds_meta = next(
            t for t in schema_info["tables"] if t["table_name"] == "stg_refunds"
        )
        refund_col_names = [c["name"] for c in refunds_meta["columns"]]
        self.assertEqual(refund_col_names, ["refund_id", "order_id", "amount"])
        self.assertNotIn("customer_id", refund_col_names)

        # 2. Проверяем, что при попытке синтеза DuckDB честно падает на отсутствии колонки customer_id в stg_refunds
        target_rows = [
            {"customer_id": 1, "total_amount": 1200, "events_cnt": 3, "rnk": 1},
            {"customer_id": 2, "total_amount": 700, "events_cnt": 2, "rnk": 2},
        ]
        res = preview_reverse_dependencies(self.eng, "mart_final", target_rows)
        ver = res["verification"]
        self.assertFalse(ver["ok"],
                         "Синтез должен завершиться ошибкой верификации из-за отсутствия customer_id в DDL stg_refunds")
        self.assertIn("customer_id", (ver.get("error") or "").lower())

    def test_reverse_synth_multi_count_distinct_and_sum_qty_revenue(self) -> None:
        sql = """
        CREATE TABLE customers (
            customer_id INTEGER,
            region VARCHAR(50)
        );
        CREATE TABLE orders (
            order_id INTEGER,
            customer_id INTEGER,
            order_date DATE,
            status VARCHAR(20)
        );
        CREATE TABLE order_items (
            order_id INTEGER,
            product_id INTEGER,
            quantity INTEGER,
            unit_price NUMERIC(12, 2)
        );
        SELECT
            date_trunc('month', o.order_date)::date AS sales_month,
            c.region,
            COUNT(DISTINCT o.order_id) AS order_count,
            COUNT(DISTINCT c.customer_id) AS customer_count,
            SUM(i.quantity) AS units_sold,
            SUM(i.quantity * i.unit_price)::numeric(14, 2) AS revenue
        FROM orders AS o
        JOIN customers AS c
          ON c.customer_id = o.customer_id
        JOIN order_items AS i
          ON i.order_id = o.order_id
        WHERE o.status = 'completed'
          AND o.order_date >= DATE '2025-01-01'
          AND o.order_date < DATE '2025-03-01'
          AND i.quantity > 0
          AND i.unit_price > 0
        GROUP BY
            date_trunc('month', o.order_date)::date,
            c.region
        ORDER BY
            sales_month,
            c.region;
        """
        self.eng.sync_script_text(sql)
        target_rows = [
            {"sales_month": "2025-01-01", "region": "North", "order_count": 2, "customer_count": 1, "units_sold": 5,
             "revenue": 250.00},
            {"sales_month": "2025-01-01", "region": "South", "order_count": 1, "customer_count": 1, "units_sold": 3,
             "revenue": 180.00},
            {"sales_month": "2025-02-01", "region": "North", "order_count": 2, "customer_count": 2, "units_sold": 4,
             "revenue": 300.00},
        ]
        res = preview_reverse_dependencies(self.eng, "result_query", target_rows)
        ver = res["verification"]
        self.assertTrue(ver["ok"],
                        f"Ожидалось 100% совпадение для multi COUNT(DISTINCT) + SUM(qty * price), получено: {ver}")
        self.assertEqual(ver["matched_rows"], 3)
        self.assertEqual(ver.get("fanout_extra_count", 0), 0)

    def test_frontend_modular_split_and_synth_reports_contracts(self) -> None:
        import os

        root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        index_path = os.path.join(root_dir, "static", "index.html")
        with open(index_path, "r", encoding="utf-8") as f:
            index_html = f.read()

        expected_scripts = [
            "/static/js/core/project_sidebar.js",
            "/static/js/core/project_tree_ops.js",
            "/static/js/tabs/editor_tab.js",
            "/static/js/tabs/editor_search_io.js",
            "/static/js/tabs/editor_outline.js",
            "/static/js/tabs/mock_gen_modal.js",
            "/static/js/tabs/mock_paste_parser.js",
            "/static/js/tabs/mock_reverse_review.js",
        ]
        last_pos = -1
        for rel_script in expected_scripts:
            pos = index_html.find(rel_script)
            self.assertNotEqual(pos, -1, f"Скрипт {rel_script} должен быть подключён в static/index.html")
            self.assertGreater(pos, last_pos, f"Нарушен порядок подключения {rel_script} в static/index.html")
            last_pos = pos

            disk_path = os.path.join(root_dir, rel_script.lstrip("/").replace("/", os.sep))
            self.assertTrue(os.path.isfile(disk_path), f"Файл модуля не найден на диске: {disk_path}")

        self.assertIn("btn-open-synth-reports", index_html)

        paste_parser_path = os.path.join(root_dir, "static", "js", "tabs", "mock_paste_parser.js")
        with open(paste_parser_path, "r", encoding="utf-8") as f:
            paste_js = f.read()
        self.assertIn("_isLikelyCsvHeaderRow", paste_js)
        self.assertIn("_mapHeaderToColumns", paste_js)

        mock_modal_path = os.path.join(root_dir, "static", "js", "tabs", "mock_gen_modal.js")
        with open(mock_modal_path, "r", encoding="utf-8") as f:
            modal_js = f.read()
        self.assertNotIn("mock-paste-has-hdr", modal_js)

        rev_review_path = os.path.join(root_dir, "static", "js", "tabs", "mock_reverse_review.js")
        with open(rev_review_path, "r", encoding="utf-8") as f:
            rev_js = f.read()
        self.assertIn("openSynthReportsModal", rev_js)
        self.assertIn("requested_target_rows", rev_js)
        self.assertIn("_buildRequestedTargetRowsHtml", rev_js)

        outline_path = os.path.join(root_dir, "static", "js", "tabs", "editor_outline.js")
        with open(outline_path, "r", encoding="utf-8") as f:
            outline_js = f.read()
        self.assertIn("applyPrettyScriptOrganization", outline_js)
        self.assertIn("toggleOutlineCategorySelection", outline_js)
        self.assertIn("copySelectedOutlineBlocks", outline_js)

if __name__ == "__main__":
    unittest.main()