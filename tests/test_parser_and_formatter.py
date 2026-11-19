# Файл: tests/test_parser_and_formatter.py
# -*- coding: utf-8 -*-
"""
Тесты парсера скриптов (engine/core/script_parser.py) и SQL-форматера (engine/core/sql_formatter.py):
- Разбиение батча с игнорированием ';' внутри кавычек и комментариев
- Детектор дублей CREATE TABLE
- 4 пресета ('river', 'classic_ide', 'dbt_leading', 'compact') и 10 детальных настроек форматера
- Сохранение ORDER BY / LIMIT / OFFSET у UNION ALL, списков колонок CTE и кавычек в алиасах.
"""

import unittest
from engine.core.graph_engine import SQLUntanglerEngine
from engine.core.script_parser import parse_script_to_workspace, split_sql_with_spans
from engine.formatter import CustomSqlFormatter, FMT_PRESETS


class TestParserAndFormatter(unittest.TestCase):
    def setUp(self) -> None:
        self.eng = SQLUntanglerEngine(dialect="postgres")

    def test_split_sql_ignores_semicolons_in_strings_and_comments(self) -> None:
        """Точка с запятой внутри строковых литералов и комментариев не должна рвать запрос."""
        raw = """
        -- Комментарий с точкой с запятой ; внутри
        CREATE TABLE raw_test (id INT, note VARCHAR(50));
        INSERT INTO raw_test VALUES (1, 'Текст; с точкой; с запятой');
        /* Многострочный ; комментарий ; */
        SELECT id, note FROM raw_test WHERE note LIKE '%;%';
        """
        spans = split_sql_with_spans(raw)
        self.assertEqual(len(spans), 3, "Должно быть ровно 3 SQL-блока (CREATE, INSERT, SELECT)")
        self.assertTrue(spans[0][2].upper().startswith("CREATE TABLE"))
        self.assertTrue(spans[1][2].upper().startswith("INSERT INTO"))
        self.assertTrue(spans[2][2].upper().startswith("SELECT"))

    def test_duplicate_create_table_detection_in_outline(self) -> None:
        """Если таблица создаётся через CREATE дважды в одном скрипте, парсер обязан пометить обе карточки."""
        raw = """
        CREATE TABLE dup_tbl (id INT);
        INSERT INTO dup_tbl VALUES (1);
        CREATE TABLE dup_tbl (id INT, extra VARCHAR(10));
        """
        parsed = parse_script_to_workspace(raw, dialect="postgres")
        outline = parsed["outline"]
        dup_cards = [it for it in outline if it.get("table_name") == "dup_tbl" and it["kind"] == "ddl"]
        self.assertEqual(len(dup_cards), 2)
        self.assertEqual(dup_cards[0].get("duplicate_create_count"), 2)
        self.assertIn("Дубликат CREATE", dup_cards[0]["subtitle"])

    def test_custom_formatter_right_aligned_river_and_case_preservation(self) -> None:
        """
        Проверка авторского стиля форматирования:
        - select (6 симв.), '  from', ' where', ' group by'
        - внутри строковых кавычек 'PAID_VIP' регистр НЕ должен превращаться в 'paid_vip'!
        """
        fmt = CustomSqlFormatter(
            dialect="postgres",
            config={"align_mode": "right_column", "keyword_case": "lower", "comma_style": "trailing"},
        )
        raw_sql = """
        SELECT a.id, CASE WHEN a.status = 'PAID_VIP' THEN 100 ELSE 0 END AS bonus
        FROM raw_accounts AS a
        INNER JOIN raw_Segment AS s ON a.id = s.id
        WHERE a.status = 'PAID_VIP'
        GROUP BY a.id, a.status;
        """
        formatted = fmt.format_script(raw_sql)
        lines = formatted.splitlines()

        self.assertTrue(lines[0].startswith("select "))
        self.assertIn("\n  from raw_accounts as a", formatted)
        self.assertIn("\n inner join raw_segment as s", formatted)
        self.assertIn("\n         on a.id = s.id", formatted)
        self.assertIn("\n where a.status = 'PAID_VIP'", formatted)
        self.assertIn("\n group by ", formatted)
        self.assertIn("'PAID_VIP'", formatted, "Регистр внутри строковых литералов должен сохраняться!")

    def test_custom_formatter_leading_commas_and_uppercase_mode(self) -> None:
        """Проверка режима запятых в начале строки (leading) и ВЕРХНЕГО регистра ключевых слов."""
        fmt = CustomSqlFormatter(
            dialect="postgres",
            config={"align_mode": "left_standard", "keyword_case": "upper", "comma_style": "leading"},
        )
        raw_sql = "SELECT a.id, SUM(a.val) AS total_val FROM tbl_a a GROUP BY a.id;"
        formatted = fmt.format_script(raw_sql)
        self.assertTrue(formatted.startswith("SELECT "))
        self.assertIn("\n     , SUM(", formatted)
        self.assertIn("\nFROM tbl_a AS a", formatted)

    def test_custom_formatter_lateral_and_multiline_subqueries(self) -> None:
        """Форматер не должен дублировать LATERAL и обязан переносить FROM/WHERE/LIMIT во вложенных подзапросах."""
        fmt = CustomSqlFormatter(dialect="postgres")
        sql = """
        SELECT d.cust_id, r.rank_discount
        FROM cte_d d
        INNER JOIN products p ON p.product_id = (
            SELECT oi.product_id FROM order_items oi WHERE oi.order_id IN (SELECT order_id FROM cte_a) LIMIT 1
        )
        CROSS JOIN LATERAL (
            SELECT COALESCE(MAX(t.discount_pct), 0) AS rank_discount FROM discounts t WHERE t.min_amount <= d.gross_amount
        ) AS r;
        """
        res = fmt.format_script(sql)
        self.assertNotIn("lateral lateral", res.lower(), "Слово LATERAL не должно дублироваться!")
        self.assertIn(" cross join lateral (\n", res.lower())
        self.assertIn("\n          from discounts", res.lower())
        self.assertIn("\n                 limit 1\n", res.lower())

    def test_formatter_preserves_union_order_limit_cte_column_list_and_quoted_aliases(self) -> None:
        """
        Проверка сохранения критических конструкций при форматировании:
        1) У верхнеуровневого UNION ALL сохраняются секции ORDER BY, LIMIT и OFFSET.
        2) У CTE со списком колонок WITH cte (col1, col2) AS (...) сохраняется список (col1, col2).
        3) Кавычки в алиасах с пробелами SELECT a AS "Сумма Заказа" сохраняются без поломки парсера.
        """
        sql = """
        CREATE TABLE t1 (id INT, val INT);
        INSERT INTO t1 VALUES (1, 100), (2, 200), (3, 300);

        WITH named_cte (c_id, c_val) AS (
            SELECT id, val FROM t1 WHERE val >= 100
        )
        SELECT c_id, c_val AS "Сумма Заказа" FROM named_cte
        UNION ALL
        SELECT id AS c_id, val AS "Сумма Заказа" FROM t1
        ORDER BY c_id DESC
        LIMIT 2 OFFSET 1;
        """
        st = self.eng.sync_script_text(sql)
        q_res = st["queries"]["result_query"]
        self.assertIn("named_cte(c_id, c_val)", q_res.lower())
        self.assertIn('"Сумма Заказа"', q_res)
        self.assertIn("order by c_id desc", q_res.lower())
        self.assertIn("limit 2", q_res.lower())
        self.assertIn("offset 1", q_res.lower())
        self.assertIsNone(st["execution"]["result_query"]["error"])
        self.assertEqual(st["execution"]["result_query"]["count"], 2)

    def test_block2_sql_formatter_presets_10_settings_and_lossless_guard(self) -> None:
        """
        Проверка 4 пресетов форматера ('river', 'classic_ide', 'dbt_leading', 'compact'),
        10 детальных настроек, Live Preview и защиты Lossless AST Guard.
        """
        sample_sql = """
        WITH SalesCte (RegionCode, TotalAmt) AS (
            SELECT o.RegionCode,
                   SUM(o.OrderAmount) AS TotalAmt
              FROM RawOrders AS o
              LEFT JOIN DimCustomers AS c
                     ON c.CustomerId = o.CustomerId
                    AND c.IsActive = 1
             WHERE o.OrderAmount > 0
             GROUP BY o.RegionCode, c.CustomerTier, o.OrderStatus
             WINDOW w AS (PARTITION BY o.RegionCode)
             ORDER BY o.RegionCode, TotalAmt DESC
             LIMIT 10 OFFSET 2
        )
        SELECT s.RegionCode,
               CASE WHEN s.TotalAmt >= 1000 THEN 'VIP' ELSE 'STD' END AS SegmentTag
          FROM SalesCte AS s
          INNER JOIN RegionMeta AS m ON m.RegionCode = s.RegionCode;
        """

        fmt_river = CustomSqlFormatter(dialect="postgres", config=FMT_PRESETS["river"])
        out_river = fmt_river.format_script(sample_sql)
        self.assertIn("  from raworders as o", out_river)
        self.assertIn("         on c.customerid = o.customerid", out_river)
        self.assertIn("\n           then 'VIP'", out_river)

        fmt_ide = CustomSqlFormatter(dialect="postgres", config=FMT_PRESETS["classic_ide"])
        out_ide = fmt_ide.format_script(sample_sql)
        self.assertIn("SELECT\n    s.RegionCode,", out_ide)
        self.assertIn("FROM SalesCte AS s", out_ide)
        self.assertIn("WHEN s.TotalAmt >= 1000 THEN 'VIP'", out_ide)
        self.assertIn("        ON c.CustomerId = o.CustomerId", out_ide)

        fmt_dbt = CustomSqlFormatter(dialect="postgres", config=FMT_PRESETS["dbt_leading"])
        out_dbt = fmt_dbt.format_script(sample_sql)
        self.assertIn("select\n    s.regioncode\n  , case", out_dbt)
        self.assertIn("\n      , sum(o.orderamount) as totalamt", out_dbt)

        fmt_compact = CustomSqlFormatter(dialect="postgres", config=FMT_PRESETS["compact"])
        out_compact = fmt_compact.format_script("SELECT a, b FROM t1 INNER JOIN t2 ON t1.id = t2.id WHERE a > 1;")
        self.assertIn("SELECT a, b", out_compact)
        self.assertIn("INNER JOIN t2 ON t1.id = t2.id", out_compact)

        for preset_name, preset_cfg in FMT_PRESETS.items():
            prev = self.eng.preview_format_sql(preset_cfg, sample_sql)
            sql_out = prev["preview_sql"].lower()
            self.assertIn("salescte(regioncode, totalamt)", sql_out, f"Потерян список колонок CTE в {preset_name}")
            self.assertIn("window w as", sql_out, f"Потерян WINDOW в {preset_name}")
            self.assertIn("limit 10", sql_out, f"Потерян LIMIT в {preset_name}")
            self.assertIn("offset 2", sql_out, f"Потерян OFFSET в {preset_name}")


if __name__ == "__main__":
    unittest.main()