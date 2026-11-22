# Файл: tests/test_detective.py
# -*- coding: utf-8 -*-
"""
Тесты Детерминированного Сыщика (engine/detective/):
- Все 4 режима Сыщика (why_no_data, why_duplicates, why_row_present, static_bottlenecks)
- Двусторонний прыжок по ключу (включая CASE WHEN в JOIN ON)
- Вывод фактических значений погибшей строки в WHERE (включая диагностику NULL -> UNKNOWN/FALSE)
- Диагностика конкуренции в окне ROW_NUMBER() и блокирующих записей в NOT EXISTS.
"""

import unittest
from engine.core.graph_engine import SQLUntanglerEngine
from engine.detective.detective_engine import SQLDetectiveEngine


DETECTIVE_SCRIPT = """
CREATE TABLE raw_orders (
    order_id INT,
    client_id INT,
    currency_cd VARCHAR(10),
    amount DECIMAL(10, 2),
    is_vip INT
);

INSERT INTO raw_orders VALUES
    (101, 1, 'RUB', 500.00, 1),
    (102, 1, 'RUB', 300.00, 0),
    (103, 2, 'EUR', 300.00, 1),
    (104, 3, 'RUB', 50.00,  0);

CREATE TABLE raw_fx (
    currency_cd VARCHAR(10),
    rate_mult DECIMAL(10, 2)
);

INSERT INTO raw_fx VALUES
    ('RUB', 1.00),
    ('EUR', 98.00),
    ('EUR', 100.00);

CREATE OR REPLACE TABLE mart_test AS
SELECT
    o.order_id,
    o.client_id,
    o.amount * fx.rate_mult AS total_rub,
    o.is_vip
FROM raw_orders AS o
INNER JOIN raw_fx AS fx
    ON o.currency_cd = fx.currency_cd
WHERE
    (o.amount * fx.rate_mult > 100)
    AND (o.is_vip = 1 OR o.currency_cd = 'EUR');
"""


class TestDetective(unittest.TestCase):
    def setUp(self) -> None:
        self.eng = SQLUntanglerEngine(dialect="postgres")
        self.eng.sync_script_text(DETECTIVE_SCRIPT)
        self.det = SQLDetectiveEngine(self.eng)

    def test_detective_why_no_data_catches_multiple_simultaneous_killers(self) -> None:
        """Заказ 104 (amount=50, is_vip=0, RUB) отсекается сразу обоими условиями WHERE — Сыщик находит оба."""
        res = self.det.run_tool("why_no_data", {"target_node": "mart_test", "condition": "order_id = 104"})
        self.assertEqual(res["node_badges"]["raw_orders"]["status"], "alive")
        self.assertEqual(res["node_badges"]["mart_test"]["status"], "dropped_here")
        self.assertEqual(len(res["culprit_preds"]), 2)

    def test_detective_respects_staging_filters_and_pinpoints_staging_killer(self) -> None:
        """Если запись отсечена фильтром на карточке стейджинга, Сыщик указывает на фильтр стейджинга."""
        self.eng.add_predicate("raw_orders", "WHERE", "order_id != 101")
        res = self.det.run_tool("why_no_data", {"target_node": "mart_test", "condition": "order_id = 101"})
        self.assertEqual(res["node_badges"]["raw_orders"]["status"], "dropped_here")
        self.assertIn("raw_orders|WHERE|0", res["culprit_preds"])
        self.assertIn("стейджинге", res["verdict"].lower())

    def test_detective_detects_partial_row_drop_for_group_condition(self) -> None:
        """Для client_id = 1 в raw_orders 2 заказа (101 и 102), а в mart_test доходит 1 — фиксируется частичная потеря."""
        res = self.det.run_tool("why_no_data", {"target_node": "mart_test", "condition": "client_id = 1"})
        self.assertEqual(res["node_badges"]["raw_orders"]["status"], "alive")
        self.assertEqual(res["node_badges"]["mart_test"]["status"], "dup_propagated")
        self.assertIn("mart_test|WHERE|1", res["culprit_preds"])
        self.assertIn("частичная потеря", res["verdict"].lower())

    def test_detective_traces_column_collapsed_by_group_by(self) -> None:
        """Если поле order_id свёрнуто в GROUP BY client_id, Сыщик всё равно находит причину отсечения order_id = 102."""
        group_sql = """
        CREATE TABLE raw_orders (order_id INT, client_id INT, amount INT, is_vip INT);
        INSERT INTO raw_orders VALUES (101, 1, 500, 1), (102, 2, 300, 0);
        CREATE OR REPLACE TABLE mart_grouped AS
        SELECT o.client_id, SUM(o.amount) AS total_amt
        FROM raw_orders AS o
        WHERE o.is_vip = 1
        GROUP BY o.client_id;
        """
        self.eng.sync_script_text(group_sql)
        res_dropped = self.det.run_tool("why_no_data", {"target_node": "mart_grouped", "condition": "order_id = 102"})
        self.assertEqual(res_dropped["node_badges"]["mart_grouped"]["status"], "dropped_here")
        self.assertIn("mart_grouped|WHERE|0", res_dropped["culprit_preds"])

        res_alive = self.det.run_tool("why_no_data", {"target_node": "mart_grouped", "condition": "order_id = 101"})
        self.assertEqual(res_alive["node_badges"]["mart_grouped"]["status"], "alive")
        self.assertIn("GROUP BY", res_alive["node_badges"]["mart_grouped"]["detail"])

    def test_detective_why_duplicates_pinpoints_exact_fanout_join(self) -> None:
        """Заказ 103 в EUR задваивается на INNER JOIN raw_fx — Сыщик подсвечивает JOIN_0."""
        res = self.det.run_tool("why_duplicates", {"target_node": "mart_test", "condition": "order_id"})
        self.assertEqual(res["node_badges"]["raw_orders"]["status"], "alive")
        self.assertEqual(res["node_badges"]["mart_test"]["status"], "dropped_here")
        self.assertIn("mart_test|JOIN_0", res["culprit_joins"])

    def test_detective_why_row_present_flags_or_condition(self) -> None:
        """Режим 3 (почему запись прошла) показывает фактические значения и подсвечивает условие с OR."""
        res = self.det.run_tool("why_row_present", {"target_node": "mart_test", "condition": "order_id = 101"})
        self.assertEqual(res["node_badges"]["raw_orders"]["status"], "alive")
        self.assertTrue(len(res["culprit_preds"]) >= 1)
        self.assertIn("OR", res["verdict"])

    def test_detective_identifies_limit_order_by_cutoff(self) -> None:
        """Если запись отсечена срезом ORDER BY total DESC LIMIT 3, Сыщик явно называет LIMIT 3."""
        limit_sql = """
        CREATE TABLE totals (name VARCHAR(100), total DECIMAL(12, 2));
        INSERT INTO totals VALUES ('name_1', 100), ('name_2', 200), ('name_3', 300), ('name_4', 400), ('name_5', 500);
        SELECT name, total FROM totals ORDER BY total DESC LIMIT 3;
        """
        self.eng.sync_script_text(limit_sql)
        res = self.det.run_tool("why_no_data", {"target_node": "result_query", "condition": "name = 'name_2'"})
        self.assertEqual(res["node_badges"]["result_query"]["status"], "dropped_here")
        self.assertIn("LIMIT 3", res["verdict"])
        self.assertNotIn("GROUP BY", res["verdict"])

    def test_auto_audit_detects_not_in_null_and_left_join_traps(self) -> None:
        """Автоаудитор находит NOT IN (SELECT с NULL) и ловушку фильтрации LEFT JOIN в WHERE."""
        trap_sql = """
        CREATE TABLE orders (id INT, promo_id INT);
        INSERT INTO orders VALUES (1, 10), (2, 20);
        CREATE TABLE promos (id INT, is_active INT);
        INSERT INTO promos VALUES (10, 1);
        CREATE TABLE bad_list (id INT);
        INSERT INTO bad_list VALUES (999), (NULL);

        SELECT o.id, p.is_active
        FROM orders o
        LEFT JOIN promos p ON o.promo_id = p.id
        WHERE p.is_active = 1 AND o.id NOT IN (SELECT id FROM bad_list);
        """
        st = self.eng.sync_script_text(trap_sql)
        audit = st["query_audit"]
        self.assertGreaterEqual(audit["total_issues"], 2)
        titles = " | ".join(it["title"] for it in audit["issues"])
        self.assertIn("LEFT JOIN", titles)
        self.assertIn("NOT IN", titles)

    def test_campaigns_channels_leads_join_pivot_and_pullup_guard(self) -> None:
        """Проверка прыжка по ключу (NULL и отсутствующий ключ 99) и запрета выноса связки двух таблиц."""
        sql = """
        CREATE TABLE campaigns (campaign_id INTEGER, campaign_name VARCHAR, channel_id INTEGER, launched_at DATE, status VARCHAR);
        CREATE TABLE channels (channel_id INTEGER, channel_name VARCHAR, cost_per_lead DECIMAL(10,2));
        CREATE TABLE leads (lead_id INTEGER, campaign_id INTEGER, created_at TIMESTAMP, quality VARCHAR);
        CREATE TABLE channel_budgets (channel_id INTEGER, budget_2026 DECIMAL(12,2));

        INSERT INTO campaigns VALUES
          (5, 'Летний ретейл', 1, DATE '2026-06-01', 'active'),
          (7, 'Осенний импульс', NULL, DATE '2026-09-20', 'active'),
          (8, 'Партнёрская волна', 99, DATE '2026-10-01', 'active'),
          (9, 'Старый добрый email', 2, DATE '2026-05-10', 'paused');

        INSERT INTO channels VALUES (1, 'Контекстная реклама', 350.00), (2, 'Email', 40.00), (3, 'Telegram Ads', 120.00);
        INSERT INTO channel_budgets VALUES (1, 500000.00), (2, 80000.00), (3, 250000.00);
        INSERT INTO leads VALUES
          (202, 5, TIMESTAMP '2026-10-03 10:00:00', 'hot'),
          (206, 7, TIMESTAMP '2026-10-10 13:00:00', 'hot'),
          (209, 8, TIMESTAMP '2026-10-15 11:00:00', 'hot'),
          (211, 9, TIMESTAMP '2026-10-08 10:00:00', 'cold');

        WITH lead_stats AS (
            SELECT l.campaign_id, COUNT(*) AS total_leads
            FROM leads l
            WHERE l.created_at >= TIMESTAMP '2026-10-01 00:00:00'
            GROUP BY l.campaign_id
        ),
        eff AS (
            SELECT ls.campaign_id, ch.channel_id AS channel_id, ls.total_leads, ch.channel_name, ch.cost_per_lead
            FROM lead_stats ls
            INNER JOIN campaigns c ON c.campaign_id = ls.campaign_id
            INNER JOIN channels ch ON ch.channel_id = c.channel_id
            WHERE c.status = 'active'
        )
        SELECT e.campaign_id, e.channel_name, e.total_leads, b.budget_2026
        FROM eff e
        LEFT JOIN channel_budgets b ON b.channel_id = e.channel_id;
        """
        self.eng.sync_script_text(sql)

        r7 = self.det.run_tool("why_no_data", {"params": {"target_node": "result_query", "condition": "campaign_id = 7"}})
        self.assertIn("INNER JOIN channels", r7["verdict"])
        self.assertIn("channel_id = NULL", r7["verdict"])
        self.assertNotIn("c.status = 'active'", r7["verdict"])

        r8 = self.det.run_tool("why_no_data", {"params": {"target_node": "result_query", "condition": "campaign_id = 8"}})
        self.assertIn("INNER JOIN channels", r8["verdict"])
        self.assertIn("channel_id = 99", r8["verdict"])

        r9 = self.det.run_tool("why_no_data", {"params": {"target_node": "result_query", "condition": "campaign_id = 9"}})
        self.assertIn("c.status = 'active'", r9["verdict"])

        zones = self.eng.evaluate_all_drop_zones("result_query::cte::eff|JOIN_1|0")
        self.assertEqual(zones["result_query|WHERE"]["status"], "FORBIDDEN")

    def test_detective_group_by_union_fanout_reverse_pivot_and_window_rival(self) -> None:
        """
        Комплексная проверка продвинутых сценариев Сыщика:
        - обратный прыжок по ключу из правой таблицы JOIN (Samara -> customer_id = 5) в левую ветку;
        - конкуренция в окне ROW_NUMBER() (показ строки-победителя rn = 1) и показ блокирующей строки внутри NOT EXISTS.
        """
        sql_city = """
        CREATE TABLE customers (customer_id INTEGER PRIMARY KEY, name VARCHAR, city VARCHAR);
        CREATE TABLE deals (deal_id INTEGER PRIMARY KEY, customer_id INTEGER, status VARCHAR, amount DECIMAL(12,2), closed_at DATE);

        INSERT INTO customers VALUES
          (1, 'Ivanov', 'Moscow'), (2, 'Petrov', 'Moscow'), (3, 'Sidorov', 'Kazan'),
          (4, 'Kuznetsov', 'Tver'), (5, 'Orlov', 'Samara');

        INSERT INTO deals VALUES
          (201, 1, 'won', 150000.00, DATE '2026-10-05'),
          (202, 2, 'won', 180000.00, DATE '2026-10-11'),
          (203, 3, 'won', 80000.00, DATE '2026-10-14');

        WITH won AS (
            SELECT deal_id, customer_id, amount
            FROM deals
            WHERE status = 'won'
              AND closed_at >= DATE '2026-10-01'
              AND closed_at <  DATE '2026-11-01'
        ),
        by_city AS (
            SELECT c.city, SUM(w.amount) AS total
            FROM won w
            INNER JOIN customers c ON c.customer_id = w.customer_id
            GROUP BY c.city
        )
        SELECT city, total FROM by_city WHERE total >= 100000 ORDER BY total DESC LIMIT 10;
        """
        self.eng.sync_script_text(sql_city)
        r_samara = self.det.run_tool("why_no_data", {"target_node": "result_query", "condition": "city = 'Samara'"})
        self.assertIn("INNER JOIN customers", r_samara["verdict"])
        self.assertIn("customer_id = 5", r_samara["verdict"])

        sql_win = """
        CREATE TABLE deals (deal_id INT, emp_id INT, deal_amount DECIMAL(12,2));
        CREATE TABLE refunds (refund_id INT, deal_id INT, reason VARCHAR);

        INSERT INTO deals VALUES (9001, 101, 150000.00), (9002, 101, 280000.00), (9003, 102, 95000.00);
        INSERT INTO refunds VALUES (55, 9003, 'client_canceled');

        WITH ranked_deals AS (
            SELECT d.deal_id, d.emp_id, d.deal_amount,
                   ROW_NUMBER() OVER (PARTITION BY d.emp_id ORDER BY d.deal_amount DESC) AS rn
            FROM deals d
        )
        SELECT rd.deal_id, rd.emp_id, rd.deal_amount
        FROM ranked_deals rd
        WHERE rd.rn = 1
          AND NOT EXISTS (SELECT 1 FROM refunds r WHERE r.deal_id = rd.deal_id);
        """
        self.eng.sync_script_text(sql_win)
        r_win = self.det.run_tool("why_no_data", {"target_node": "result_query", "condition": "deal_id = 9001"})
        self.assertIn("rn = 2", r_win["verdict"])
        self.assertIn("9002", r_win["verdict"])

        r_sub = self.det.run_tool("why_no_data", {"target_node": "result_query", "condition": "deal_id = 9003"})
        self.assertIn("NOT EXISTS", r_sub["verdict"])
        self.assertIn("client_canceled", r_sub["verdict"])

    def test_detective_where_killed_values_expr_pivot_and_static_focus(self) -> None:
        """
        Проверка вывода фактических значений погибшей строки в WHERE (NULL -> UNKNOWN/FALSE),
        отсутствия ложного LEFT JOIN, прыжка по CASE WHEN в JOIN ON и сохранения всех WHERE в Режиме 4.
        """
        sql = """
        CREATE TABLE deals (
            deal_id INT, deal_segment VARCHAR, mgr_id INT, status VARCHAR,
            amount DECIMAL(10,2), tx_mode VARCHAR, corp_acc_id INT, retail_acc_id INT
        );
        CREATE TABLE managers (mgr_id INT, mgr_name VARCHAR);
        CREATE TABLE bonuses (deal_id INT, bonus_mult DECIMAL(10,2));
        CREATE TABLE accounts (acc_id INT, is_active INT);

        INSERT INTO deals VALUES
            (101, 'RETAIL_SEGMENT', 1, NULL, 6000.00, 'CORP', 777, 111),
            (102, 'RETAIL_SEGMENT', 3, 'OK', 5000.00, 'CORP', 777, 111),
            (103, 'VIP_SEGMENT',    1, 'OK', 6000.00, 'CORP', 888, 222);

        INSERT INTO managers VALUES (1, 'Alice');
        INSERT INTO bonuses VALUES (101, 1.05), (102, 1.10), (103, 1.05);
        INSERT INTO accounts VALUES (777, 1), (888, 0);

        WITH active_accounts AS (
            SELECT acc_id FROM accounts WHERE is_active = 1
        )
        SELECT d.deal_id, d.deal_segment, d.amount * COALESCE(b.bonus_mult, 1.0) AS net_amount
        FROM deals AS d
        INNER JOIN managers AS m ON d.mgr_id = m.mgr_id
        LEFT JOIN bonuses AS b ON d.deal_id = b.deal_id
        INNER JOIN active_accounts AS a
            ON a.acc_id = CASE WHEN d.tx_mode = 'CORP' THEN d.corp_acc_id ELSE d.retail_acc_id END
        WHERE d.status <> 'CANCELLED'
          AND d.amount * COALESCE(b.bonus_mult, 1.05) >= 10000;
        """
        self.eng.sync_script_text(sql)

        res_101 = self.det.run_tool("why_no_data", {"target_node": "result_query", "condition": "deal_id = 101"})
        self.assertIn("status = NULL", res_101["verdict"])
        self.assertIn("UNKNOWN/FALSE", res_101["verdict"])
        self.assertNotIn("LEFT JOIN", res_101["verdict"])

        res_seg = self.det.run_tool("why_no_data", {"target_node": "result_query", "condition": "deal_segment = 'RETAIL_SEGMENT'"})
        self.assertIn("WHERE", res_seg["verdict"])
        self.assertNotIn("mgr_id = 1", res_seg["verdict"])

        res_103 = self.det.run_tool("why_no_data", {"target_node": "result_query", "condition": "deal_id = 103"})
        self.assertIn("888", res_103["verdict"])
        self.assertIn("is_active = 1", res_103["verdict"])

        res_stat = self.det.run_tool("static_bottlenecks", {"target_node": "result_query", "condition": "net_amount"})
        self.assertIn("d.status <> 'CANCELLED'", res_stat["verdict"])
        self.assertIn("🎯 (прямое влияние на фокус-поле)", res_stat["verdict"])

    def test_quick_fix_not_in_null_trap_left_join_and_ui_contract(self) -> None:
        """
        Проверка Задачи 2 (Quick Fix в два клика):
        1) NOT IN с NULL в подзапросе: автоаудит и Сыщик выставляют fix_kind='add_not_in_not_null';
           вызов fix_not_in_null_trap добавляет IS NOT NULL, восстанавливает строки в DuckDB,
           блокирует повторное добавление и чисто откатывается через Undo.
        2) LEFT JOIN, убитый фильтром в WHERE: Сыщик и автоаудит выставляют fix_kind='move_to_left_join_on'
           и перенос через move_predicate восстанавливает NULL-строку.
        3) Неоднозначная причина (INNER JOIN fan-out / без пары): НЕ предлагает автофикс (нет fix_kind),
           но заполняет culprit_table для навигации к данным.
        4) Контракт фронтенда: кликабельные бейджи открывают поповер openQuickFixPopover (без тихой правки SQL).
        """
        from pathlib import Path

        # 1. NOT IN NULL trap + Quick Fix + Undo
        not_in_sql = """
        CREATE TABLE orders (id INT, promo_id INT);
        INSERT INTO orders VALUES (1, 10), (2, 20);
        CREATE TABLE promos (id INT, is_active INT);
        INSERT INTO promos VALUES (10, 1);
        CREATE TABLE bad_list (id INT);
        INSERT INTO bad_list VALUES (999), (NULL);

        SELECT o.id, p.is_active
        FROM orders AS o
        LEFT JOIN promos AS p ON o.promo_id = p.id
        WHERE p.is_active = 1
          AND o.id NOT IN (SELECT b.id FROM bad_list AS b);
        """
        st0 = self.eng.sync_script_text(not_in_sql)
        self.assertEqual(st0["execution"]["result_query"]["count"], 0)

        audit_issues = st0["query_audit"]["issues"]
        not_in_issue = next((it for it in audit_issues if it.get("fix_kind") == "add_not_in_not_null"), None)
        lj_issue = next((it for it in audit_issues if it.get("fix_kind") == "move_to_left_join_on"), None)
        self.assertIsNotNone(not_in_issue, "Автоаудит должен выставлять fix_kind='add_not_in_not_null'!")
        self.assertIsNotNone(lj_issue, "Автоаудит должен выставлять fix_kind='move_to_left_join_on'!")

        # Применяем Quick Fix NOT IN -> IS NOT NULL
        st_fixed_ni = self.eng.fix_not_in_null_trap(not_in_issue["pred_id"])
        self.assertIn("is not null", st_fixed_ni["queries"]["result_query"].lower())
        self.assertEqual(st_fixed_ni["execution"]["result_query"]["count"], 1,
                         "После добавления IS NOT NULL должна вернуться 1 строка!")

        # Повторный вызов не дублирует IS NOT NULL
        with self.assertRaises(ValueError):
            self.eng.fix_not_in_null_trap(not_in_issue["pred_id"])

        # Применяем Quick Fix LEFT JOIN -> перенос p.is_active = 1 в ON LEFT JOIN
        st_fixed_lj = self.eng.move_predicate(lj_issue["pred_id"], lj_issue["fix_target"])
        self.assertEqual(st_fixed_lj["execution"]["result_query"]["count"], 2,
                         "После переноса в ON LEFT JOIN возвращаются обе строки (включая NULL)!")

        # Двойной Undo возвращает исходный SQL и 0 строк
        self.eng.undo_graph_action()
        st_undone = self.eng.undo_graph_action()
        self.assertEqual(st_undone["queries"], st_undone["baseline_queries"])
        self.assertEqual(st_undone["execution"]["result_query"]["count"], 0)

        # 2. Неоднозначная причина (Fan-out дубли в DETECTIVE_SCRIPT): fix_kind отсутствует, culprit_table заполнен
        self.eng.sync_script_text(DETECTIVE_SCRIPT)
        res_dup = self.det.run_tool("why_duplicates", {"target_node": "mart_test", "condition": "order_id"})
        dup_det = (res_dup.get("culprit_details") or {}).get("mart_test|JOIN_0") or {}
        self.assertNotIn("fix_kind", dup_det, "Для неоднозначного Fan-out не должно быть автофикса!")
        self.assertEqual(dup_det.get("culprit_table"), "raw_fx")

        # 3. Контракт UI в graph_tab.js, graph_quickfix.js, index.html и server.py
        root_dir = Path(__file__).resolve().parent.parent
        gt_txt = (root_dir / "static" / "js" / "graph" / "graph_tab.js").read_text(encoding="utf-8")
        qf_txt = (root_dir / "static" / "js" / "graph" / "graph_quickfix.js").read_text(encoding="utf-8")
        html_txt = (root_dir / "static" / "index.html").read_text(encoding="utf-8")
        srv_txt = (root_dir / "server.py").read_text(encoding="utf-8")
        self.assertIn("openQuickFixPopover(", gt_txt)
        self.assertIn("openQuickFixPopover(", qf_txt)
        self.assertIn("applyQuickFixAction(", qf_txt)
        self.assertIn("/api/fix_not_in_null", qf_txt)
        self.assertIn("graph_quickfix.js", html_txt)
        self.assertIn("/api/fix_not_in_null", srv_txt)

if __name__ == "__main__":
    unittest.main()