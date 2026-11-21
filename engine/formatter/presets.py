# Файл: engine/formatter/presets.py
# -*- coding: utf-8 -*-
"""
Пресеты, конфигурации по умолчанию, демонстрационный запрос Live Preview
и словари ключевых слов для настраиваемого SQL-форматера (CustomSqlFormatter).
"""

from typing import Any, Dict, Set
from sqlglot import exp

DEFAULT_FMT_CONFIG: Dict[str, Any] = {
    "preset": "river",
    "align_mode": "right_column",         # 'right_column' | 'left_standard'
    "keyword_case": "lower",              # 'lower' | 'upper'
    "identifier_case": "lower",           # 'lower' | 'preserve' | 'upper'
    "comma_style": "trailing",            # 'trailing' | 'leading'
    "select_wrap_mode": "smart",          # 'smart' | 'always_newline'
    "select_first_col_newline": False,    # False (на той же строке) | True (с новой строки)
    "join_on_align": "under_join",        # 'under_join' | 'indent_4' | 'inline'
    "case_style": "staircase",            # 'staircase' | 'flat'
    "group_order_align": "under_cols",    # 'under_cols' | 'indent_4'
    "logic_op_style": "leading",          # 'leading' | 'trailing'
    "cte_indent": 6,                      # 2 | 4 | 6
    "max_line_len": 100,                  # 80..200
}

FMT_PRESETS: Dict[str, Dict[str, Any]] = {
    "river": {
        "preset": "river",
        "align_mode": "right_column",
        "keyword_case": "lower",
        "identifier_case": "lower",
        "comma_style": "trailing",
        "select_wrap_mode": "smart",
        "select_first_col_newline": False,
        "join_on_align": "under_join",
        "case_style": "staircase",
        "group_order_align": "under_cols",
        "logic_op_style": "leading",
        "cte_indent": 6,
        "max_line_len": 100,
    },
    "classic_ide": {
        "preset": "classic_ide",
        "align_mode": "left_standard",
        "keyword_case": "upper",
        "identifier_case": "preserve",
        "comma_style": "trailing",
        "select_wrap_mode": "always_newline",
        "select_first_col_newline": True,
        "join_on_align": "indent_4",
        "case_style": "flat",
        "group_order_align": "indent_4",
        "logic_op_style": "leading",
        "cte_indent": 4,
        "max_line_len": 100,
    },
    "dbt_leading": {
        "preset": "dbt_leading",
        "align_mode": "left_standard",
        "keyword_case": "lower",
        "identifier_case": "lower",
        "comma_style": "leading",
        "select_wrap_mode": "always_newline",
        "select_first_col_newline": True,
        "join_on_align": "indent_4",
        "case_style": "flat",
        "group_order_align": "indent_4",
        "logic_op_style": "leading",
        "cte_indent": 4,
        "max_line_len": 100,
    },
    "compact": {
        "preset": "compact",
        "align_mode": "left_standard",
        "keyword_case": "upper",
        "identifier_case": "lower",
        "comma_style": "trailing",
        "select_wrap_mode": "smart",
        "select_first_col_newline": False,
        "join_on_align": "inline",
        "case_style": "flat",
        "group_order_align": "under_cols",
        "logic_op_style": "leading",
        "cte_indent": 2,
        "max_line_len": 180,
    },
}

LIVE_PREVIEW_SAMPLE_SQL: str = """
WITH regional_orders AS (
    SELECT o.order_id,
           o.customer_id,
           o.region_code,
           o.amount,
           o.status
      FROM raw_orders AS o
     WHERE o.order_dt >= DATE '2026-01-01'
       AND o.status <> 'CANCELLED'
)
SELECT r.region_code,
       c.tier_name,
       COUNT(r.order_id) AS orders_cnt,
       CASE
         WHEN SUM(r.amount) >= 10000
           THEN 'VIP_REGION'
         ELSE 'STANDARD'
       END AS segment_Segment,
       SUM(r.amount) OVER (PARTITION BY r.region_code) AS region_total
  FROM regional_orders AS r
  LEFT JOIN customers AS c
         ON c.customer_id = r.customer_id
        AND c.is_active = 1
 WHERE r.amount > 0
 GROUP BY r.region_code, c.tier_name, r.status
 ORDER BY region_total DESC, r.region_code;
""".strip()

AGG_OR_MATH_CLASSES = (
    exp.Binary,
    exp.Case,
    exp.Window,
    exp.Func,
    exp.Subquery,
)

HANDLED_SELECT_ARGS: Set[str] = {
    "with",
    "with_",
    "distinct",
    "expressions",
    "from",
    "from_",
    "joins",
    "prewhere",
    "where",
    "connect",
    "group",
    "having",
    "qualify",
    "windows",
    "order",
    "limit",
    "fetch",
    "offset",
}

SIMPLE_TABLE_ARGS: Set[str] = {"this", "db", "catalog", "alias"}

SQL_KEYWORDS_AND_FUNCS: Set[str] = {
    "SELECT", "FROM", "WHERE", "JOIN", "INNER", "LEFT", "RIGHT", "FULL", "OUTER", "CROSS",
    "LATERAL", "GLOBAL", "ANY", "ALL", "ASOF", "SEMI", "ANTI", "ON", "USING", "WITH",
    "RECURSIVE", "AS", "AND", "OR", "NOT", "IN", "EXISTS", "IS", "NULL", "TRUE", "FALSE",
    "BETWEEN", "LIKE", "ILIKE", "RLIKE", "REGEXP", "SIMILAR", "TO", "CASE", "WHEN", "THEN",
    "ELSE", "END", "GROUP", "BY", "HAVING", "QUALIFY", "WINDOW", "OVER", "PARTITION",
    "ORDER", "ASC", "DESC", "NULLS", "FIRST", "LAST", "ROWS", "RANGE", "GROUPS",
    "UNBOUNDED", "PRECEDING", "FOLLOWING", "CURRENT", "ROW", "LIMIT", "OFFSET", "FETCH",
    "NEXT", "ONLY", "TOP", "PERCENT", "DISTINCT", "UNION", "INTERSECT", "EXCEPT", "MINUS",
    "CREATE", "OR", "REPLACE", "TEMP", "TEMPORARY", "TABLE", "VIEW", "IF", "INSERT", "INTO",
    "VALUES", "CAST", "TRY_CAST", "SAFE_CAST", "EXTRACT", "INTERVAL", "DATE", "TIME",
    "TIMESTAMP", "TIMESTAMPTZ", "INT", "INTEGER", "BIGINT", "SMALLINT", "TINYINT", "INT64",
    "FLOAT", "DOUBLE", "DECIMAL", "NUMERIC", "VARCHAR", "VARCHAR2", "CHAR", "TEXT", "STRING",
    "BOOLEAN", "BOOL", "JSON", "JSONB", "UUID", "COUNT", "SUM", "AVG", "MIN", "MAX",
    "COALESCE", "NVL", "NVL2", "DECODE", "NULLIF", "IFNULL", "IFF", "IIF", "ROW_NUMBER",
    "RANK", "DENSE_RANK", "NTILE", "LAG", "LEAD", "FIRST_VALUE", "LAST_VALUE", "ARRAY_AGG",
    "STRING_AGG", "LISTAGG", "GROUP_CONCAT", "DATE_TRUNC", "DATE_ADD", "DATE_SUB", "DATEADD",
    "DATEDIFF", "TO_DATE", "TO_CHAR", "TO_TIMESTAMP", "NOW", "CURRENT_DATE", "CURRENT_TIMESTAMP",
    "SYSDATE", "GETDATE", "FINAL", "SAMPLE", "TABLESAMPLE", "PREWHERE", "TOTALS", "ROLLUP",
    "CUBE", "GROUPING", "SETS", "PIVOT", "UNPIVOT", "START", "CONNECT", "PRIOR", "LEVEL",
    "EMPTY", "NOTEMPTY", "GENERATE_SERIES",
    "FLATTEN", "OBJECT_CONSTRUCT", "ARRAY_CONSTRUCT", "PARSE_JSON",
    "TRY_TO_NUMBER", "TRY_TO_DATE", "TRY_TO_TIMESTAMP", "EXCLUDE", "RENAME",
    "TOP", "PERCENT", "TIES", "APPLY", "ISNULL", "IIF", "CHOOSE",
    "DATEADD", "DATEDIFF", "DATETRUNC", "EOMONTH", "GETDATE", "SYSDATETIME",
    "NEWID", " OPENJSON", "FOR", "JSON", "PATH", "WITHOUT_ARRAY_WRAPPER",
    "SAFE_CAST", "SAFE_DIVIDE", "IFNULL", "STRUCT",
    "DATE_TRUNC", "TIMESTAMP_TRUNC", "DATE_DIFF", "TIMESTAMP_DIFF",
    "ARRAY_LENGTH", "TO_JSON_STRING", "JSON_VALUE", "JSON_QUERY",
    "EXPLODE", "POSEXPLODE", "INLINE", "STACK", "LATERAL", "VIEW", "OUTER",
    "DISTRIBUTE", "CLUSTER", "SORT", "TABLESAMPLE", "BUCKET", "OUT",
    "COLLECT_LIST", "COLLECT_SET", "ARRAY_CONTAINS", "TRANSFORM", "AGGREGATE",
    "FROM_JSON", "TO_JSON", "GET_JSON_OBJECT", "NAMED_STRUCT", "MAP_FROM_ARRAYS",
    "DATEDIFF", "DATE_ADD", "DATE_SUB", "ADD_MONTHS", "TRUNC",
    "CARDINALITY", "ELEMENT_AT", "ARBITRARY", "ANY_VALUE",
    "APPROX_DISTINCT", "APPROX_PERCENTILE", "ARRAY_JOIN",
    "MAP_AGG", "MULTIMAP_AGG", "HISTOGRAM", "ORDINALITY",
    "FROM_ISO8601_TIMESTAMP", "JSON_EXTRACT_SCALAR", "REGEXP_LIKE",
    "STRUCT_PACK", "LIST_VALUE", "LIST_AGG", "STRING_SPLIT", "STRPTIME", "STRFTIME",
    " EPOCH_MS", "REGEXP_MATCHES", "REGEXP_REPLACE", "UNPIVOT", "PIVOT",
}