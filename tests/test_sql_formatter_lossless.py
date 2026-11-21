# Файл: tests/test_sql_formatter_lossless.py
# -*- coding: utf-8 -*-
"""
Автономный тестовый модуль Lossless AST Guard 2.0 для SQL-форматера (CustomSqlFormatter).
Итерация 1: Полное покрытие диалекта PostgreSQL / Greenplum (15 сложных сценариев × 4 пресета = 60 проверок).
Запуск:
    python tests/test_sql_formatter_lossless.py
"""

import os
import sys
import time
import unittest
from typing import List, Tuple

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from engine.formatter import (
    CustomSqlFormatter,
    FMT_PRESETS,
    assert_lossless_ast,
    check_lossless_ast,
)

POSTGRES_CORPUS: List[Tuple[str, str]] = [
    (
        "01_pg_json_cast_and_block_comments",
        """
        -- Шапочный комментарий скрипта
        select id, -- коммент к id
               payload->'items'->0->>'sku' as first_sku, /*ццц98*/
               (payload->'items'->0->>'qty')::int as first_qty,
               payload#>'{meta,tags}'->>0 as first_tag
          from stg_complex_json /* источник JSON */;
        """,
    ),
    (
        "02_pg_dblink_table_ref",
        """
        select emp_id,
               dept_id,
               salary::numeric(12, 2) as sal
          from remote_schema.remote_orders@prod_dblink
         where is_active = true -- фильтр активности
         order by emp_id;
        """,
    ),
    (
        "03_pg_quoted_cyrillic_and_string_case",
        """
        select t."Код Клиента" as "ИД Клиента",
               t.amount::numeric(12, 2) as "Сумма Сделки",
               'Тестовая Строка НЕ МЕНЯТЬ РЕГИСТР' as const_label
          from sales_schema.orders as t
         where t.status <> 'CANCELLED' -- фильтр статуса
           and t.is_active = true;
        """,
    ),
    (
        "04_pg_cte_recursive_materialized_and_union",
        """
        -- Комментарий перед WITH
        with recursive
        org_tree (emp_id, manager_id, lvl) as materialized (
            select e.emp_id, e.manager_id, 1 as lvl
              from hr.employees as e
             where e.manager_id is null
             union all -- объединение уровней иерархии
            select c.emp_id, c.manager_id, p.lvl + 1 as lvl
              from hr.employees as c
              join org_tree as p on c.manager_id = p.emp_id
        )
        select emp_id, manager_id, lvl
          from org_tree
         where lvl <= 5
         order by lvl, emp_id;
        """,
    ),
    (
        "05_pg_distinct_on_lateral_and_named_window",
        """
        select distinct on (o.emp_id)
               o.emp_id,
               lat.top_product,
               sum(o.amount) over w as running_total
          from sales.orders as o
          left join lateral (
                select p.product_name as top_product
                  from sales.items as p
                 where p.emp_id = o.emp_id
                 order by p.price desc
                 limit 1
          ) as lat on true
         where o.amount > 0
        window w as (partition by o.dept_id order by o.emp_id)
         order by o.emp_id
         limit 50
        offset 10;
        """,
    ),
    (
        "06_pg_grouping_sets_having_and_case",
        """
        select emp_id,
               region,
               sum(amount) as total_amt, -- сумма продаж
               case
                 when sum(amount) >= 10000 -- порог VIP
                   then 'VIP' /* метка VIP */
                 when sum(amount) >= 1000
                   then 'REGULAR'
                 else 'NEW' -- дефолт
               end as tier_name
          from sales.deals
         group by grouping sets ((emp_id, region), (emp_id), ())
        having sum(amount) > 100;
        """,
    ),
    (
        "07_pg_create_temp_table_and_insert_on_conflict_returning",
        """
        -- Создание временной таблицы
        create or replace temp table if not exists stg_users (
            user_id int, -- первичный ключ
            email varchar(100), /* почта */
            meta jsonb
        );

        -- Вставка с ON CONFLICT и RETURNING
        insert into stg_users (user_id, email, meta)
        values
            (1, 'a@test.ru', '{"role": "admin"}'::jsonb), -- первый
            (2, 'b@test.ru', '{"role": "user"}'::jsonb) /* второй */
        on conflict (user_id) do nothing
        returning user_id;
        """,
    ),
    (
        "08_pg_subqueries_in_where_and_select",
        """
        select u.user_id,
               (
                 select max(o.order_dt)
                   from orders as o
                  where o.user_id = u.user_id
               ) as last_order_dt
          from users as u
         where u.user_id in (
                 select vip.user_id
                   from vip_users as vip
                  where vip.tier = 'GOLD'
               )
           and u.dept_id not in (
                 select b.dept_id
                   from blocked_depts as b
               );
        """,
    ),
    (
        "09_pg_table_valued_func_and_using_join",
        """
        select g.id,
               d.name
          from generate_series(1, 10) as g
          left join departments as d
              using (id)
         where g.id >= 2;
        """,
    ),
    (
        "10_pg_intersect_except_order_limit",
        """
        select client_id, region
          from active_clients
        except all -- вычитаем заблокированных
        select client_id, region
          from blacklisted_clients
         order by client_id desc
         limit 25;
        """,
    ),
    (
        "11_pg_array_constructors_and_slices",
        """
        select user_id,
               array[1, 2, 3] as base_arr, /* массив констант */
               tags[1:3] as top_tags
          from user_profiles
         where coalesce(array_length(tags, 1), 0) > 0;
        """,
    ),
    (
        "12_pg_jsonb_containment_and_exists_ops",
        """
        select event_id,
               payload->>'type' as ev_type
          from raw_events
         where payload @> '{"active": true}'::jsonb -- проверка вхождения JSONB
           and payload ? 'user_id';
        """,
    ),
    (
        "13_pg_filter_where_and_group_by_rollup",
        """
        select region,
               dept_id,
               count(*) filter (where status = 'PAID') as paid_cnt, /* только оплаченные */
               sum(amount) filter (where status = 'PAID') as paid_sum
          from finance.invoices
         group by rollup (region, dept_id)
         order by region, dept_id;
        """,
    ),
    (
        "14_pg_tablesample_bernoulli_and_fetch_first",
        """
        select log_id,
               created_at,
               message
          from audit.event_log tablesample bernoulli (5.5) -- выборка 5.5%
         where severity = 'ERROR'
         order by created_at desc
         fetch first 10 rows only;
        """,
    ),
    (
        "15_pg_triple_setop_chain_with_comments",
        """
        select id, code from tier_a
        union all /* объединяем с B */
        select id, code from tier_b
        intersect -- оставляем только общие с C
        select id, code from tier_c
         order by id;
        """,
    ),
]

CLICKHOUSE_CORPUS: List[Tuple[str, str]] = [
    (
        "01_ch_final_sample_prewhere_settings",
        """
        -- Запрос ClickHouse с FINAL, SAMPLE, PREWHERE и SETTINGS
        select e.user_id,
               e.event_type,
               count() as ev_cnt -- количество событий
          from analytics.events as e final sample 0.1
      prewhere e.event_date >= '2026-01-01' -- ранняя фильтрация
         where e.is_bot = 0
         group by e.user_id, e.event_type
        having count() > 5
         order by ev_cnt desc
         limit 100
      settings max_threads = 4;
        """,
    ),
    (
        "02_ch_global_left_join_and_using",
        """
        select o.order_id,
               o.user_id,
               u.country -- страна пользователя
          from distributed_orders as o
        global left join distributed_users as u
                using (user_id)
         where o.amount > 0;
        """,
    ),
    (
        "03_ch_array_join_and_lambdas",
        """
        select id,
               tag_item, /* элемент массива */
               arrayFilter(x -> x > 10, scores) as high_scores,
               arrayMap(x -> (x * 2), scores) as doubled_scores
          from raw_clicks
          left array join tags as tag_item
         where id > 0;
        """,
    ),
    (
        "04_ch_limit_by_and_offset",
        """
        select user_id,
               session_id,
               duration_sec -- длительность
          from user_sessions
         where duration_sec > 0
         order by user_id, duration_sec desc
         limit 3 by user_id;
        """,
    ),
    (
        "05_ch_group_by_with_totals_and_combinators",
        """
        select region,
               countIf(status = 'PAID') as paid_cnt, -- условный счётчик
               sumIf(amount, status = 'PAID') as paid_sum
          from sales_log
         group by region with totals
         order by region;
        """,
    ),
    (
        "06_ch_asof_join_time_series",
        """
        select t.trade_id,
               t.symbol,
               q.bid_price -- цена котировки
          from trades as t
          asof left join quotes as q
                 on t.symbol = q.symbol
                and t.trade_ts >= q.quote_ts;
        """,
    ),
    (
        "07_ch_any_left_join_and_coalesce",
        """
        select e.event_id,
               coalesce(d.device_model, 'UNKNOWN') as model_name /* модель */
          from app_events as e
           any left join device_dict as d
                using (device_id)
         where e.app_id = 10;
        """,
    ),
    (
        "08_ch_parametric_quantile_and_topk",
        """
        select service_name,
               quantile(0.95)(response_ms) as p95_ms, -- 95-й перцентиль
               topK(5)(endpoint) as popular_endpoints
          from api_logs
         group by service_name;
        """,
    ),
    (
        "09_ch_cte_and_union_all_with_comments",
        """
        with recent_clicks as (
            select user_id, click_ts
              from clicks_hot
             where click_ts >= '2026-01-01'
        )
        select user_id, click_ts from recent_clicks
        union all -- добавляем холодный архив
        select user_id, click_ts from clicks_archive
         order by click_ts desc
         limit 50;
        """,
    ),
    (
        "10_ch_create_table_engine_mergetree_and_insert",
        """
        -- Таблица ClickHouse на движке MergeTree
        create table if not exists ch_events (
            event_id uint64, -- ИД события
            event_dt date, /* дата */
            user_id uint64
        )
        engine = MergeTree()
        order by (event_dt, event_id);

        insert into ch_events (event_id, event_dt, user_id)
        values (1, '2026-03-01', 100);
        """,
    ),
]

ORACLE_CORPUS: List[Tuple[str, str]] = [
    (
        "01_ora_dblink_connect_by_fetch_first",
        """
        -- Иерархический запрос Oracle через dblink
        select emp_id,
               manager_id,
               nvl(salary, 0) as clean_sal -- зарплата без NULL
          from corp_hr.employees@hq_ora_link
         where status = 'ACTIVE'
         start with manager_id is null
       connect by prior emp_id = manager_id
         order by emp_id
         fetch first 25 rows only;
        """,
    ),
    (
        "02_ora_pivot_subquery",
        """
        select *
          from (
            select dept_id, quarter, revenue -- исходные данные
              from fin_sales
          )
          pivot (
            sum(revenue) for quarter in ('Q1', 'Q2', 'Q3', 'Q4')
          );
        """,
    ),
    (
        "03_ora_unpivot_clause",
        """
        select dept_id,
               quarter_code,
               rev_amount /* сумма квартала */
          from quarterly_report
          unpivot (
            rev_amount for quarter_code in (q1_rev, q2_rev, q3_rev, q4_rev)
          )
         where rev_amount > 0;
        """,
    ),
    (
        "04_ora_decode_nvl2_and_table_aliases_without_as",
        """
        select e.emp_id,
               decode(e.grade, 1, 'JUNIOR', 2, 'MIDDLE', 3, 'SENIOR', 'OTHER') as grade_label, -- грейд
               nvl2(e.comm_pct, e.salary * (1 + e.comm_pct), e.salary) as total_comp
          from hr.employees e
          left join hr.departments d
                 on d.dept_id = e.dept_id
         where d.is_active = 1;
        """,
    ),
    (
        "05_ora_listagg_within_group_and_having",
        """
        select d.dept_id,
               count(e.emp_id) as emp_cnt,
               listagg(e.last_name, ', ') within group (order by e.last_name) as emp_list /* список фамилий */
          from hr.departments d
          join hr.employees e
            on e.dept_id = d.dept_id
         group by d.dept_id
        having count(e.emp_id) >= 2
         order by d.dept_id;
        """,
    ),
    (
        "06_ora_optimizer_hint_and_rownum_offset_fetch",
        """
        select /*+ INDEX(e emp_dept_idx) PARALLEL(e, 4) */
               e.emp_id,
               e.first_name,
               e.hire_date -- дата найма
          from hr.employees e
         where e.dept_id = 10
         order by e.hire_date desc
        offset 5 rows
         fetch first 20 rows only;
        """,
    ),
    (
        "07_ora_minus_set_operation_with_comments",
        """
        select account_id, branch_code
          from core_bank.all_accounts
         minus -- исключаем закрытые счета
        select account_id, branch_code
          from core_bank.closed_accounts
         order by account_id;
        """,
    ),
    (
        "08_ora_cte_and_subquery_alias_in_from",
        """
        with dept_totals as (
            select dept_id,
                   sum(salary) as dept_sal -- фонд оплаты
              from hr.employees
             group by dept_id
        )
        select t.dept_id,
               t.dept_sal,
               sub.max_sal
          from dept_totals t
          join (
                select dept_id, max(salary) as max_sal
                  from hr.employees
                 group by dept_id
          ) sub
            on sub.dept_id = t.dept_id
         where t.dept_sal > 50000;
        """,
    ),
    (
        "09_ora_grouping_sets_and_case_staircase",
        """
        select region_id,
               channel_code,
               sum(sales_amt) as total_sales,
               case
                 when sum(sales_amt) >= 100000 -- крупный регион
                   then 'HIGH'
                 else 'NORMAL'
               end as vol_tier
          from bi.fact_sales
         group by grouping sets ((region_id, channel_code), (region_id), ());
        """,
    ),
    (
        "10_ora_create_table_and_insert_into",
        """
        -- Таблица буфера в Oracle
        create table stg_ora_payments (
            payment_id number(18, 0), -- ИД платежа
            client_code varchar2(64), /* код клиента */
            amount number(14, 2)
        );

        insert into stg_ora_payments (payment_id, client_code, amount)
        values (101, 'CL_01', 2500.50);
        """,
    ),
]

SNOWFLAKE_CORPUS: List[Tuple[str, str]] = [
    (
        "01_sf_qualify_row_number_and_iff",
        """
        -- Дедупликация заказов через QUALIFY в Snowflake
        select o.order_id,
               o.customer_id,
               iff(o.status = 'PAID', o.amount, 0) as paid_amount -- только оплаченные
          from prod_db.public.orders as o
         where o.order_dt >= '2026-01-01'
       qualify row_number() over (partition by o.customer_id order by o.order_dt desc) = 1;
        """,
    ),
    (
        "02_sf_try_cast_and_double_colon_variant",
        """
        select raw_id::int as clean_id, /* каст через двойное двоеточие */
               try_cast(raw_amount as decimal(12, 2)) as safe_amount,
               payload:user:name::string as user_name -- путь в VARIANT
          from stg_sf_events
         where raw_id is not null;
        """,
    ),
    (
        "03_sf_lateral_flatten_json_array",
        """
        select e.event_id,
               f.value:sku::string as item_sku, -- артикул из массива
               f.value:qty::int as item_qty
          from raw_orders_variant as e
          join lateral flatten(input => e.payload:items) as f
         where e.created_at >= '2026-01-01';
        """,
    ),
    (
        "04_sf_select_star_exclude_and_ilike",
        """
        select * exclude (password_hash, secret_token), -- убираем секреты
                coalesce(nick_name, 'ANON') as display_name
          from analytics.dim_users
         where email ilike '%@corp.com' /* корпоративная почта */
         order by user_id
         limit 50;
        """,
    ),
    (
        "05_sf_grouping_sets_cube_and_having",
        """
        select region,
               channel,
               sum(revenue) as total_rev, -- выручка
               count(distinct user_id) as uniq_users
          from fact_subscriptions
         group by cube (region, channel)
        having sum(revenue) > 1000
         order by region, channel;
        """,
    ),
    (
        "06_sf_object_construct_and_array_agg",
        """
        select dept_id,
               object_construct('dept', dept_id, 'cnt', count(*)) as dept_json, /* сборка JSON-объекта */
               array_agg( distinct emp_id ) as emp_ids
          from hr.employees
         group by dept_id;
        """,
    ),
    (
        "07_sf_cte_and_union_all_by_name",
        """
        with q1_sales as (
            select order_id, region, amount
              from sales_2026_q1
             where amount > 0
        )
        select order_id, region, amount from q1_sales
        union all -- объединяем со вторым кварталом
        select order_id, region, amount from sales_2026_q2
         order by order_id
         limit 100
        offset 20;
        """,
    ),
    (
        "08_sf_pivot_quarter_metrics",
        """
        select *
          from (
            select region, quarter_name, sales_amt -- исходная таблица для PIVOT
              from regional_quarterly_sales
          )
          pivot (
            sum(sales_amt) for quarter_name in ('Q1', 'Q2', 'Q3', 'Q4')
          )
         order by region;
        """,
    ),
    (
        "09_sf_window_frame_and_case_staircase",
        """
        select account_id,
               tx_date,
               amount,
               sum(amount) over (
                   partition by account_id
                   order by tx_date
                   rows between unbounded preceding and current row
               ) as running_bal, -- накопительный баланс
               case
                 when amount >= 50000 /* крупная операция */
                   then 'HIGH_RISK'
                 when amount >= 10000
                   then 'MEDIUM'
                 else 'LOW'
               end as risk_flag
          from fin_transactions
       qualify running_bal > 0;
        """,
    ),
    (
        "10_sf_create_or_replace_temp_table_and_insert",
        """
        -- Временная таблица в Snowflake
        create or replace temp table if not exists stg_sf_sessions (
            session_id varchar(64), -- ИД сессии
            user_id number(18, 0), /* ИД пользователя */
            duration_sec number(10, 0)
        );

        insert into stg_sf_sessions (session_id, user_id, duration_sec)
        values
            ('s_01', 1001, 45), -- первая сессия
            ('s_02', 1002, 120);
        """,
    ),
]

TSQL_CORPUS: List[Tuple[str, str]] = [
    (
        "01_tsql_top_with_ties_brackets_and_nolock",
        """
        -- Топ заказов MS SQL с WITH TIES, квадратными скобками и NOLOCK
        select top (15) with ties
               o.[OrderID] as order_id,
               o.[CustomerID] as customer_id,
               isnull(o.[TotalAmount], 0) as total_amt -- защита от NULL
          from [Sales].[Orders] as o with (nolock)
         where o.[OrderDate] >= '2026-01-01'
         order by o.[TotalAmount] desc;
        """,
    ),
    (
        "02_tsql_cross_apply_and_outer_apply",
        """
        select c.customer_id,
               c.company_name,
               last_ord.order_id, /* последний заказ клиента */
               last_ord.order_dt
          from dbo.customers as c
         outer apply (
            select top (1)
                   o.order_id,
                   o.order_dt
              from dbo.orders as o
             where o.customer_id = c.customer_id
             order by o.order_dt desc
         ) as last_ord
         where c.is_active = 1;
        """,
    ),
    (
        "03_tsql_offset_fetch_next_pagination",
        """
        select e.emp_id,
               e.full_name,
               e.department_id,
               e.hire_date -- дата приёма
          from hr.employees as e
         where e.is_active = 1
         order by e.hire_date desc, e.emp_id asc
        offset 20 rows
         fetch next 10 rows only;
        """,
    ),
    (
        "04_tsql_try_cast_iif_dateadd_datediff",
        """
        select tx_id,
               try_cast(raw_amount as decimal(14, 2)) as clean_amount, /* безопасный каст */
               iif(status_code = 1, 'APPROVED', 'REJECTED') as status_txt,
               dateadd(day, 7, created_at) as due_date, -- +7 дней
               datediff(day, created_at, closed_at) as days_open
          from dbo.payment_log
         where created_at >= '2026-01-01';
        """,
    ),
    (
        "05_tsql_string_agg_within_group_and_having",
        """
        select d.dept_id,
               count(e.emp_id) as emp_cnt,
               string_agg(e.last_name, ', ') within group (order by e.last_name asc) as emp_names -- список сотрудников
          from hr.departments as d
          inner join hr.employees as e
                  on e.dept_id = d.dept_id
         group by d.dept_id
        having count(e.emp_id) > 1
         order by d.dept_id;
        """,
    ),
    (
        "06_tsql_temp_table_hash_and_variables",
        """
        select s.session_id,
               s.user_id,
               s.login_ts -- время входа
          from #active_sessions as s
         where s.tenant_id = @tenant_id
           and s.login_ts >= @min_date;
        """,
    ),
    (
        "07_tsql_cte_and_except_setop_with_comments",
        """
        with active_users as (
            select user_id, email
              from dbo.users
             where is_deleted = 0
        )
        select user_id, email from active_users
        except -- исключаем заблокированных
        select user_id, email from dbo.banned_users
         order by user_id;
        """,
    ),
    (
        "08_tsql_pivot_quarterly_sales",
        """
        select *
          from (
            select region_code, q_name, revenue -- исходные продажи
              from dbo.fact_region_sales
          ) as src
          pivot (
            sum(revenue) for q_name in ([Q1], [Q2], [Q3], [Q4])
          ) as pvt;
        """,
    ),
    (
        "09_tsql_window_functions_and_case_staircase",
        """
        select account_id,
               tx_dt,
               amount,
               row_number() over (partition by account_id order by tx_dt desc) as rn, -- номер операции
               case
                 when amount >= 100000 /* крупный перевод */
                   then 'VIP_TX'
                 when amount >= 10000
                   then 'STD_TX'
                 else 'MICRO_TX'
               end as tx_tier
          from dbo.bank_transfers
         where amount > 0;
        """,
    ),
    (
        "10_tsql_create_temp_table_and_insert",
        """
        -- Временная таблица MS SQL
        create table #stg_payments (
            payment_id int, -- ИД платежа
            cust_code varchar(32), /* код клиента */
            amount decimal(12, 2)
        );

        insert into #stg_payments (payment_id, cust_code, amount)
        values
            (1, 'C_100', 450.00), -- первый платёж
            (2, 'C_200', 980.50);
        """,
    ),
]

BIGQUERY_CORPUS: List[Tuple[str, str]] = [
    (
        "01_bq_backtick_project_dataset_and_qualify",
        """
        -- Запрос BigQuery с обратными кавычками и QUALIFY
        select e.event_id,
               e.user_id,
               e.event_timestamp,
               ifnull(e.country, 'UNKNOWN') as country_code -- дефолтная страна
          from `corp-analytics.prod_events.user_clicks` as e
         where e.event_date >= '2026-01-01'
       qualify row_number() over (partition by e.user_id order by e.event_timestamp desc) = 1;
        """,
    ),
    (
        "02_bq_select_star_except_and_replace",
        """
        select * except (internal_token, raw_payload) replace (upper(status) as status), -- чистим витрину
               safe_cast(raw_cost as numeric) as clean_cost /* безопасный каст */
          from `corp-analytics.billing.invoices`
         where is_valid = true
         order by invoice_id
         limit 100;
        """,
    ),
    (
        "03_bq_unnest_array_with_offset",
        """
        select o.order_id,
               item_sku, -- элемент массива
               item_pos
          from `corp-analytics.sales.orders` as o
         cross join unnest(o.items_array) as item_sku with offset as item_pos
         where o.order_total > 0;
        """,
    ),
    (
        "04_bq_struct_and_array_agg_limit",
        """
        select user_id,
               struct(user_id as id, count(*) as total_orders) as user_summary, /* структура */
               array_agg(order_id order by created_at desc limit 5) as recent_order_ids -- топ 5 заказов
          from `corp-analytics.sales.orders`
         group by user_id;
        """,
    ),
    (
        "05_bq_date_trunc_date_diff_and_safe_divide",
        """
        select date_trunc(order_date, month) as order_month,
               date_diff(shipped_date, order_date, day) as ship_days, -- дни доставки
               safe_divide(discount_amt, gross_amt) as disc_ratio
          from `corp-analytics.sales.shipments`
         where order_date >= '2026-01-01';
        """,
    ),
    (
        "06_bq_json_value_and_grouping_sets",
        """
        select region,
               json_value(meta_json, '$.device.os') as os_name, /* ОС из JSON */
               sum(revenue) as total_rev
          from `corp-analytics.telemetry.sessions`
         group by grouping sets ((region, os_name), (region), ());
        """,
    ),
    (
        "07_bq_cte_and_union_all_with_comments",
        """
        with web_leads as (
            select lead_id, source_channel, created_at
              from `corp-analytics.crm.web_leads`
             where created_at >= '2026-01-01'
        )
        select lead_id, source_channel, created_at from web_leads
        union all -- объединяем с мобильными лидами
        select lead_id, source_channel, created_at from `corp-analytics.crm.mobile_leads`
         order by created_at desc
         limit 50
        offset 10;
        """,
    ),
    (
        "08_bq_except_distinct_set_operation",
        """
        select user_id, email
          from `corp-analytics.crm.all_subscribers`
        except distinct /* убираем отписавшихся */
        select user_id, email
          from `corp-analytics.crm.unsubscribed_users`
         order by user_id;
        """,
    ),
    (
        "09_bq_window_frame_and_case_staircase",
        """
        select customer_id,
               tx_ts,
               amount,
               sum(amount) over (
                   partition by customer_id
                   order by tx_ts
                   rows between unbounded preceding and current row
               ) as cumulative_spend, -- накопительный расход
               case
                 when amount >= 5000 /* крупный чек */
                   then 'WHALE'
                 when amount >= 500
                   then 'REGULAR'
                 else 'SMALL'
               end as buyer_segment
          from `corp-analytics.payments.tx_log`
         where amount > 0;
        """,
    ),
    (
        "10_bq_create_or_replace_table_and_insert",
        """
        -- Витрина агрегатов в BigQuery
        create or replace table `corp-analytics.mart.daily_kpi` (
            kpi_date date, -- дата отчёта
            metric_name string, /* имя метрики */
            metric_val numeric
        );

        insert into `corp-analytics.mart.daily_kpi` (kpi_date, metric_name, metric_val)
        values
            ('2026-03-01', 'DAU', 125000), -- активные пользователи
            ('2026-03-01', 'REVENUE', 450000);
        """,
    ),
]

SPARK_CORPUS: List[Tuple[str, str]] = [
    (
        "01_spark_lateral_view_explode_and_outer",
        """
        -- Разворачивание массива через LATERAL VIEW EXPLODE в Spark SQL
        select e.event_id,
               e.user_id,
               tag_item as tag_code -- отдельный тег
          from raw_catalog.clickstream.events as e
       lateral view outer explode(e.tags_array) tag_tbl as tag_item
         where e.event_date >= '2026-01-01';
        """,
    ),
    (
        "02_spark_distribute_by_sort_by_and_hint",
        """
        select /*+ BROADCAST(d) */
               f.order_id,
               f.region_id,
               d.region_name, /* название региона */
               f.amount
          from prod_lake.sales.fact_orders as f
          inner join prod_lake.sales.dim_regions as d
                  on d.region_id = f.region_id
         where f.amount > 0
    distribute by f.region_id
          sort by f.region_id asc, f.amount desc;
        """,
    ),
    (
        "03_spark_cluster_by_and_collect_list",
        """
        select dept_id,
               collect_list(emp_name) as emp_names_list, -- список сотрудников с дублями
               collect_set(role_code) as uniq_roles
          from hr_lake.employees
         group by dept_id
       cluster by dept_id;
        """,
    ),
    (
        "04_spark_higher_order_transform_and_filter_lambdas",
        """
        select order_id,
               transform(items_prices, x -> round(x * 1.2, 2)) as prices_with_vat, /* цены с НДС */
               filter(items_prices, x -> x > 100) as expensive_items -- дорогие позиции
          from sales_lake.raw_baskets
         where size(items_prices) > 0;
        """,
    ),
    (
        "05_spark_get_json_object_and_named_struct",
        """
        select user_id,
               get_json_object(raw_json, '$.profile.country') as country_code, -- страна из JSON
               named_struct('uid', user_id, 'tier', loyalty_tier) as user_struct
          from crm_lake.user_profiles
         where is_active = true;
        """,
    ),
    (
        "06_spark_grouping_sets_and_try_cast",
        """
        select store_id,
               category_code,
               sum(try_cast(raw_revenue as decimal(14, 2))) as total_rev -- безопасная сумма
          from retail_lake.daily_receipts
         group by grouping sets ((store_id, category_code), (store_id), ())
         order by store_id, category_code;
        """,
    ),
    (
        "07_spark_cte_and_union_by_name_with_comments",
        """
        with online_tx as (
            select tx_id, user_id, amount
              from fin_lake.online_payments
             where amount > 0
        )
        select tx_id, user_id, amount from online_tx
        union all -- объединяем с терминалами
        select tx_id, user_id, amount from fin_lake.pos_payments
         order by tx_id
         limit 100;
        """,
    ),
    (
        "08_spark_pivot_clause_in_subquery",
        """
        select *
          from (
            select dept_id, quarter_code, cost_amt -- исходные затраты
              from fin_lake.dept_expenses
          )
          pivot (
            sum(cost_amt) for quarter_code in ('Q1', 'Q2', 'Q3', 'Q4')
          );
        """,
    ),
    (
        "09_spark_window_frame_qualify_and_case",
        """
        select user_id,
               session_ts,
               duration_sec,
               row_number() over (partition by user_id order by session_ts desc) as rn, -- номер сессии
               case
                 when duration_sec >= 1800 /* длинная сессия */
                   then 'LONG'
                 when duration_sec >= 300
                   then 'MEDIUM'
                 else 'SHORT'
               end as session_type
          from app_lake.user_sessions
       qualify rn = 1;
        """,
    ),
    (
        "10_spark_create_table_using_parquet_and_insert_overwrite",
        """
        -- Витрина в Spark SQL
        create table if not exists mart_lake.agg_daily_sales (
            sale_date date, -- дата продажи
            region_code string, /* код региона */
            total_amt decimal(14, 2)
        )
        using parquet;

        insert overwrite table mart_lake.agg_daily_sales
        select current_date() as sale_date,
               'EU' as region_code, -- регион по умолчанию
               1500.00 as total_amt;
        """,
    ),
]

TRINO_CORPUS: List[Tuple[str, str]] = [
    (
        "01_trino_cross_join_unnest_with_ordinality",
        """
        -- Разворачивание массива с позицией элемента в Trino
        select o.order_id,
               o.user_id,
               t.item_sku, -- артикул товара
               t.item_pos
          from hive.sales.orders as o
         cross join unnest(o.sku_list) with ordinality as t (item_sku, item_pos)
         where o.order_date >= date '2026-01-01';
        """,
    ),
    (
        "02_trino_filter_where_and_approx_percentile",
        """
        select service_name,
               count(*) filter (where status_code >= 500) as err_5xx_cnt, /* ошибки сервера */
               approx_percentile(latency_ms, 0.99) as p99_latency, -- 99-й перцентиль
               approx_distinct(user_id) as uniq_users
          from iceberg.telemetry.http_logs
         group by service_name
        having count(*) > 100
         order by err_5xx_cnt desc;
        """,
    ),
    (
        "03_trino_lambda_transform_and_cardinality",
        """
        select basket_id,
               cardinality(item_prices) as items_cnt, -- число элементов
               transform(item_prices, x -> round(x * 0.9, 2)) as discounted_prices /* скидка 10% */
          from iceberg.retail.baskets
         where cardinality(item_prices) > 0;
        """,
    ),
    (
        "04_trino_try_cast_json_extract_scalar_and_coalesce",
        """
        select event_id,
               try_cast(json_extract_scalar(payload, '$.amount') as decimal(12, 2)) as clean_amount, -- сумма из JSON
               coalesce(json_extract_scalar(payload, '$.currency'), 'EUR') as currency_code
          from kafka.events.payment_stream
         where event_id is not null;
        """,
    ),
    (
        "05_trino_date_diff_date_trunc_and_at_time_zone",
        """
        select session_id,
               date_trunc('hour', login_ts) as login_hour, /* час входа */
               date_diff('second', login_ts, logout_ts) as duration_sec -- длительность в секундах
          from iceberg.auth.user_sessions
         where login_ts >= timestamp '2026-01-01 00:00:00';
        """,
    ),
    (
        "06_trino_grouping_sets_and_map_agg",
        """
        select region_code,
               channel_name,
               sum(revenue) as total_rev, -- выручка
               map_agg(channel_name, revenue) as channel_rev_map
          from hive.finance.regional_kpi
         group by grouping sets ((region_code, channel_name), (region_code), ());
        """,
    ),
    (
        "07_trino_cte_and_union_all_offset_fetch",
        """
        with eu_customers as (
            select cust_id, country_code, created_at
              from iceberg.crm.customers_eu
             where is_active = true
        )
        select cust_id, country_code, created_at from eu_customers
        union all -- добавляем клиентов US
        select cust_id, country_code, created_at from iceberg.crm.customers_us
         order by created_at desc
        offset 10 rows
         fetch first 50 rows only;
        """,
    ),
    (
        "08_trino_except_and_intersect_chain_with_comments",
        """
        select user_id, email
          from iceberg.crm.registered_users
        intersect /* только подтверждённые */
        select user_id, email
          from iceberg.crm.verified_users
        except -- исключаем заблокированных
        select user_id, email
          from iceberg.crm.blacklisted_users
         order by user_id;
        """,
    ),
    (
        "09_trino_window_groups_frame_and_case_staircase",
        """
        select merchant_id,
               tx_date,
               daily_vol,
               avg(daily_vol) over (
                   partition by merchant_id
                   order by tx_date
                   rows between 6 preceding and current row
               ) as moving_avg_7d, -- скользящее среднее 7 дней
               case
                 when daily_vol >= 100000 /* крупный оборот */
                   then 'ENTERPRISE'
                 when daily_vol >= 10000
                   then 'SMB'
                 else 'STARTER'
               end as merchant_tier
          from iceberg.payments.merchant_daily;
        """,
    ),
    (
        "10_trino_create_table_as_select_and_insert",
        """
        --Создание таблицы и вставка данных в Trino
        create table if not exists iceberg.mart.user_summary (
            user_id bigint, -- ИД пользователя
            user_tier varchar(32), /* уровень лояльности */
            total_spend decimal(14, 2)
        );

        insert into iceberg.mart.user_summary (user_id, user_tier, total_spend)
        values
            (101, 'GOLD', 12500.50), -- первый клиент
            (102, 'SILVER', 3400.00);
        """,
    ),
]

DUCKDB_CORPUS: List[Tuple[str, str]] = [
    (
        "01_duckdb_select_exclude_replace_and_qualify",
        """
        -- Запрос DuckDB с EXCLUDE, REPLACE и QUALIFY
        select * exclude (internal_hash, raw_blob) replace (upper(country_code) as country_code), -- очистка полей
               amount::decimal(12, 2) as clean_amount /* каст через двойное двоеточие */
          from main.fact_orders
         where order_date >= '2026-01-01'::date
       qualify row_number() over (partition by customer_id order by order_date desc) = 1;
        """,
    ),
    (
        "02_duckdb_asof_join_and_time_series",
        """
        select t.trade_id,
               t.ticker,
               t.trade_ts,
               q.bid_price -- ближайшая котировка
          from market_trades as t
          asof left join market_quotes as q
                 on t.ticker = q.ticker
                and t.trade_ts >= q.quote_ts
         where t.volume > 0;
        """,
    ),
    (
        "03_duckdb_group_by_all_and_filter_where",
        """
        select region,
               channel,
               count(*) as total_cnt, -- всего событий
               count(*) filter (where is_converted = true) as conv_cnt, /* только конверсии */
               sum(revenue) as total_rev
          from web_analytics.events
         group by all
        having count(*) > 10
         order by total_rev desc;
        """,
    ),
    (
        "04_duckdb_list_transform_lambda_and_struct_pack",
        """
        select user_id,
               struct_pack(uid := user_id, tier := user_tier) as user_info, -- упаковка структуры
               list_transform(scores, x -> x * 10) as scaled_scores /* умножаем элементы списка */
          from user_metrics
         where len(scores) > 0;
        """,
    ),
    (
        "05_duckdb_generate_series_and_try_cast",
        """
        select g.seq_num,
               try_cast(raw_val as bigint) as safe_int -- безопасное приведение
          from generate_series(1, 20, 1) as g(seq_num)
          left join raw_inputs as r
                 on r.row_id = g.seq_num;
        """,
    ),
    (
        "06_duckdb_grouping_sets_cube_and_list_agg",
        """
        select dept_id,
               grade_code,
               count(*) as emp_cnt,
               string_agg(emp_name, ', ' order by emp_name asc) as emp_list -- список сотрудников
          from hr_staff
         group by cube (dept_id, grade_code)
         order by dept_id, grade_code;
        """,
    ),
    (
        "07_duckdb_cte_and_union_by_name_with_comments",
        """
        with q1_data as (
            select order_id, customer_id, amount
              from sales_q1
             where amount > 0
        )
        select order_id, customer_id, amount from q1_data
        union all by name -- объединение по именам колонок
        select customer_id, order_id, amount from sales_q2
         order by order_id
         limit 50
        offset 5;
        """,
    ),
    (
        "08_duckdb_unpivot_quarterly_columns",
        """
        select dept_id,
               quarter_name,
               revenue_val /* сумма за квартал */
          from dept_quarterly_kpi
          unpivot (
            revenue_val for quarter_name in (q1_rev, q2_rev, q3_rev, q4_rev)
          )
         where revenue_val > 0;
        """,
    ),
    (
        "09_duckdb_window_range_frame_and_case_staircase",
        """
        select sensor_id,
               reading_ts,
               temp_c,
               avg(temp_c) over (
                   partition by sensor_id
                   order by reading_ts
                   rows between 5 preceding and current row
               ) as smooth_temp, -- сглаженная температура
               case
                 when temp_c >= 85.0 /* перегрев */
                   then 'CRITICAL'
                 when temp_c >= 65.0
                   then 'WARNING'
                 else 'NORMAL'
               end as alert_level
          from iot_readings;
        """,
    ),
    (
        "10_duckdb_create_or_replace_temp_table_and_insert",
        """
        -- Временная таблица в DuckDB
        create or replace temp table if not exists stg_duck_events (
            event_id bigint, -- ИД события
            event_name varchar, /* название */
            payload_json json
        );

        insert into stg_duck_events (event_id, event_name, payload_json)
        values
            (1, 'page_view', '{"url": "/home"}'), -- главная страница
            (2, 'checkout', '{"cart_id": 42}');
        """,
    ),
]

class TestSqlFormatterLosslessPostgres(unittest.TestCase):
    def test_01_user_json_cast_and_block_comment_exact_style(self) -> None:
        raw_sql = """
select id,
       payload->'items'->0->>'sku' as first_sku,/*ццц98*/
       (payload->'items'->0->>'qty')::int as first_qty
  from stg_complex_json;
""".strip()

        fmt = CustomSqlFormatter(dialect="postgres", config={"preset": "river"})
        formatted = fmt.format_script(raw_sql)

        self.assertIn("payload->'items'->0->>'sku' as first_sku, /*ццц98*/", formatted)
        self.assertIn("(payload->'items'->0->>'qty')::int as first_qty", formatted)
        self.assertNotIn("cast(", formatted.lower())
        self.assertNotIn("-- ццц98", formatted)
        assert_lossless_ast(raw_sql, formatted, dialect="postgres")

    def test_02_guard_catches_lost_ast_clause_and_lost_comment(self) -> None:
        orig_sql = """
        SELECT id, -- важный комментарий
               name
          FROM my_schema.users@remote_db
         WHERE is_active = 1
         LIMIT 10;
        """
        broken_comm = orig_sql.replace("-- важный комментарий", "")
        errs_c = check_lossless_ast(orig_sql, broken_comm, dialect="postgres")
        self.assertTrue(any("❌ FORMATTER COMMENT LOSS" in e for e in errs_c))

        broken_ast = orig_sql.replace("LIMIT 10", "")
        errs_a = check_lossless_ast(orig_sql, broken_ast, dialect="postgres")
        self.assertTrue(any("❌ FORMATTER AST LOSS" in e and "lost arg 'limit'" in e for e in errs_a))

    def test_03_postgres_corpus_all_presets(self) -> None:
        presets = list(FMT_PRESETS.keys())
        total = len(POSTGRES_CORPUS) * len(presets)
        passed = 0
        failed_details: List[str] = []

        print("\n" + "=" * 78)
        print(f"🚀 ЗАПУСК ПРОВЕРКИ ФОРМАТЕРА (Диалект #1: POSTGRESQL | Всего проверок: {total})")
        print("=" * 78)

        idx = 0
        for case_name, raw_sql in POSTGRES_CORPUS:
            for preset_name in presets:
                idx += 1
                label = f"[{idx:02d}/{total:02d}] postgres | {case_name} | preset={preset_name}"
                try:
                    fmt = CustomSqlFormatter(dialect="postgres", config={"preset": preset_name})
                    formatted_once = fmt.format_script(raw_sql)
                    assert_lossless_ast(raw_sql, formatted_once, dialect="postgres")

                    formatted_twice = fmt.format_script(formatted_once)
                    assert_lossless_ast(raw_sql, formatted_twice, dialect="postgres")
                    if formatted_once != formatted_twice:
                        if formatted_once != formatted_twice:
                            raise AssertionError(
                                f"Нарушена идемпотентность:\n--- PASS 1 ---\n{formatted_once}\n--- PASS 2 ---\n{formatted_twice}"
                            )

                    passed += 1
                    print(f"  ✅ PASS {label}")
                except Exception as ex:
                    first_err_line = str(ex).splitlines()[0] if str(ex) else repr(ex)
                    print(f"  ❌ FAIL {label} -> {first_err_line}")
                    failed_details.append(f"{label}:\n{ex}")

        print("-" * 78)
        print(f"📊 ИТОГ POSTGRESQL: Прошло {passed} из {total} (✅ PASS: {passed} | ❌ FAIL: {len(failed_details)})")
        print("=" * 78)

        if failed_details:
            self.fail(f"Упало {len(failed_details)} из {total} проверок:\n\n" + "\n\n".join(failed_details[:5]))

    def test_04_clickhouse_corpus_all_presets(self) -> None:
        presets = list(FMT_PRESETS.keys())
        total = len(CLICKHOUSE_CORPUS) * len(presets)
        passed = 0
        failed_details: List[str] = []

        print("\n" + "=" * 78)
        print(f"🚀 ЗАПУСК ПРОВЕРКИ ФОРМАТЕРА (Диалект #2: CLICKHOUSE | Всего проверок: {total})")
        print("=" * 78)

        idx = 0
        for case_name, raw_sql in CLICKHOUSE_CORPUS:
            for preset_name in presets:
                idx += 1
                label = f"[{idx:02d}/{total:02d}] clickhouse | {case_name} | preset={preset_name}"
                try:
                    fmt = CustomSqlFormatter(dialect="clickhouse", config={"preset": preset_name})
                    formatted_once = fmt.format_script(raw_sql)
                    assert_lossless_ast(raw_sql, formatted_once, dialect="clickhouse")

                    formatted_twice = fmt.format_script(formatted_once)
                    assert_lossless_ast(raw_sql, formatted_twice, dialect="clickhouse")
                    if formatted_once != formatted_twice:
                        raise AssertionError(
                            f"Нарушена идемпотентность:\n--- PASS 1 ---\n{formatted_once}\n--- PASS 2 ---\n{formatted_twice}"
                        )

                    passed += 1
                    print(f"  ✅ PASS {label}")
                except Exception as ex:
                    first_err_line = str(ex).splitlines()[0] if str(ex) else repr(ex)
                    print(f"  ❌ FAIL {label} -> {first_err_line}")
                    failed_details.append(f"{label}:\n{ex}")

        print("-" * 78)
        print(f"📊 ИТОГ CLICKHOUSE: Прошло {passed} из {total} (✅ PASS: {passed} | ❌ FAIL: {len(failed_details)})")
        print("=" * 78)

        if failed_details:
            self.fail(f"Упало {len(failed_details)} из {total} проверок:\n\n" + "\n\n".join(failed_details[:5]))

    def test_05_oracle_corpus_all_presets(self) -> None:
        presets = list(FMT_PRESETS.keys())
        total = len(ORACLE_CORPUS) * len(presets)
        passed = 0
        failed_details: List[str] = []

        print("\n" + "=" * 78)
        print(f"🚀 ЗАПУСК ПРОВЕРКИ ФОРМАТЕРА (Диалект #3: ORACLE | Всего проверок: {total})")
        print("=" * 78)

        idx = 0
        for case_name, raw_sql in ORACLE_CORPUS:
            for preset_name in presets:
                idx += 1
                label = f"[{idx:02d}/{total:02d}] oracle | {case_name} | preset={preset_name}"
                try:
                    fmt = CustomSqlFormatter(dialect="oracle", config={"preset": preset_name})
                    formatted_once = fmt.format_script(raw_sql)
                    assert_lossless_ast(raw_sql, formatted_once, dialect="oracle")

                    formatted_twice = fmt.format_script(formatted_once)
                    assert_lossless_ast(raw_sql, formatted_twice, dialect="oracle")
                    if formatted_once != formatted_twice:
                        raise AssertionError(
                            f"Нарушена идемпотентность:\n--- PASS 1 ---\n{formatted_once}\n--- PASS 2 ---\n{formatted_twice}"
                        )

                    passed += 1
                    print(f"  ✅ PASS {label}")
                except Exception as ex:
                    first_err_line = str(ex).splitlines()[0] if str(ex) else repr(ex)
                    print(f"  ❌ FAIL {label} -> {first_err_line}")
                    failed_details.append(f"{label}:\n{ex}")

        print("-" * 78)
        print(f"📊 ИТОГ ORACLE: Прошло {passed} из {total} (✅ PASS: {passed} | ❌ FAIL: {len(failed_details)})")
        print("=" * 78)

        if failed_details:
            self.fail(f"Упало {len(failed_details)} из {total} проверок:\n\n" + "\n\n".join(failed_details[:5]))

    def test_06_snowflake_corpus_all_presets(self) -> None:
        presets = list(FMT_PRESETS.keys())
        total = len(SNOWFLAKE_CORPUS) * len(presets)
        passed = 0
        failed_details: List[str] = []

        print("\n" + "=" * 78)
        print(f"🚀 ЗАПУСК ПРОВЕРКИ ФОРМАТЕРА (Диалект #4: SNOWFLAKE | Всего проверок: {total})")
        print("=" * 78)

        idx = 0
        for case_name, raw_sql in SNOWFLAKE_CORPUS:
            for preset_name in presets:
                idx += 1
                label = f"[{idx:02d}/{total:02d}] snowflake | {case_name} | preset={preset_name}"
                try:
                    fmt = CustomSqlFormatter(dialect="snowflake", config={"preset": preset_name})
                    formatted_once = fmt.format_script(raw_sql)
                    assert_lossless_ast(raw_sql, formatted_once, dialect="snowflake")

                    formatted_twice = fmt.format_script(formatted_once)
                    assert_lossless_ast(raw_sql, formatted_twice, dialect="snowflake")
                    if formatted_once != formatted_twice:
                        raise AssertionError(
                            f"Нарушена идемпотентность:\n--- PASS 1 ---\n{formatted_once}\n--- PASS 2 ---\n{formatted_twice}"
                        )

                    passed += 1
                    print(f"  ✅ PASS {label}")
                except Exception as ex:
                    first_err_line = str(ex).splitlines()[0] if str(ex) else repr(ex)
                    print(f"  ❌ FAIL {label} -> {first_err_line}")
                    failed_details.append(f"{label}:\n{ex}")

        print("-" * 78)
        print(f"📊 ИТОГ SNOWFLAKE: Прошло {passed} из {total} (✅ PASS: {passed} | ❌ FAIL: {len(failed_details)})")
        print("=" * 78)

        if failed_details:
            self.fail(f"Упало {len(failed_details)} из {total} проверок:\n\n" + "\n\n".join(failed_details[:5]))

    def test_07_tsql_corpus_all_presets(self) -> None:
        presets = list(FMT_PRESETS.keys())
        total = len(TSQL_CORPUS) * len(presets)
        passed = 0
        failed_details: List[str] = []

        print("\n" + "=" * 78)
        print(f"🚀 ЗАПУСК ПРОВЕРКИ ФОРМАТЕРА (Диалект #5: TSQL | Всего проверок: {total})")
        print("=" * 78)

        idx = 0
        for case_name, raw_sql in TSQL_CORPUS:
            for preset_name in presets:
                idx += 1
                label = f"[{idx:02d}/{total:02d}] tsql | {case_name} | preset={preset_name}"
                try:
                    fmt = CustomSqlFormatter(dialect="tsql", config={"preset": preset_name})
                    formatted_once = fmt.format_script(raw_sql)
                    assert_lossless_ast(raw_sql, formatted_once, dialect="tsql")

                    formatted_twice = fmt.format_script(formatted_once)
                    assert_lossless_ast(raw_sql, formatted_twice, dialect="tsql")
                    if formatted_once != formatted_twice:
                        raise AssertionError(
                            f"Нарушена идемпотентность:\n--- PASS 1 ---\n{formatted_once}\n--- PASS 2 ---\n{formatted_twice}"
                        )

                    passed += 1
                    print(f"  ✅ PASS {label}")
                except Exception as ex:
                    first_err_line = str(ex).splitlines()[0] if str(ex) else repr(ex)
                    print(f"  ❌ FAIL {label} -> {first_err_line}")
                    failed_details.append(f"{label}:\n{ex}")

        print("-" * 78)
        print(f"📊 ИТОГ TSQL: Прошло {passed} из {total} (✅ PASS: {passed} | ❌ FAIL: {len(failed_details)})")
        print("=" * 78)

        if failed_details:
            self.fail(f"Упало {len(failed_details)} из {total} проверок:\n\n" + "\n\n".join(failed_details[:5]))

    def test_08_bigquery_corpus_all_presets(self) -> None:
        presets = list(FMT_PRESETS.keys())
        total = len(BIGQUERY_CORPUS) * len(presets)
        passed = 0
        failed_details: List[str] = []

        print("\n" + "=" * 78)
        print(f"🚀 ЗАПУСК ПРОВЕРКИ ФОРМАТЕРА (Диалект #6: BIGQUERY | Всего проверок: {total})")
        print("=" * 78)

        idx = 0
        for case_name, raw_sql in BIGQUERY_CORPUS:
            for preset_name in presets:
                idx += 1
                label = f"[{idx:02d}/{total:02d}] bigquery | {case_name} | preset={preset_name}"
                try:
                    fmt = CustomSqlFormatter(dialect="bigquery", config={"preset": preset_name})
                    formatted_once = fmt.format_script(raw_sql)
                    assert_lossless_ast(raw_sql, formatted_once, dialect="bigquery")

                    formatted_twice = fmt.format_script(formatted_once)
                    assert_lossless_ast(raw_sql, formatted_twice, dialect="bigquery")
                    if formatted_once != formatted_twice:
                        raise AssertionError(
                            f"Нарушена идемпотентность:\n--- PASS 1 ---\n{formatted_once}\n--- PASS 2 ---\n{formatted_twice}"
                        )

                    passed += 1
                    print(f"  ✅ PASS {label}")
                except Exception as ex:
                    first_err_line = str(ex).splitlines()[0] if str(ex) else repr(ex)
                    print(f"  ❌ FAIL {label} -> {first_err_line}")
                    failed_details.append(f"{label}:\n{ex}")

        print("-" * 78)
        print(f"📊 ИТОГ BIGQUERY: Прошло {passed} из {total} (✅ PASS: {passed} | ❌ FAIL: {len(failed_details)})")
        print("=" * 78)

        if failed_details:
            self.fail(f"Упало {len(failed_details)} из {total} проверок:\n\n" + "\n\n".join(failed_details[:5]))

    def test_09_spark_corpus_all_presets(self) -> None:
        presets = list(FMT_PRESETS.keys())
        total = len(SPARK_CORPUS) * len(presets)
        passed = 0
        failed_details: List[str] = []

        print("\n" + "=" * 78)
        print(f"🚀 ЗАПУСК ПРОВЕРКИ ФОРМАТЕРА (Диалект #7: SPARK | Всего проверок: {total})")
        print("=" * 78)

        idx = 0
        for case_name, raw_sql in SPARK_CORPUS:
            for preset_name in presets:
                idx += 1
                label = f"[{idx:02d}/{total:02d}] spark | {case_name} | preset={preset_name}"
                try:
                    fmt = CustomSqlFormatter(dialect="spark", config={"preset": preset_name})
                    formatted_once = fmt.format_script(raw_sql)
                    assert_lossless_ast(raw_sql, formatted_once, dialect="spark")

                    formatted_twice = fmt.format_script(formatted_once)
                    assert_lossless_ast(raw_sql, formatted_twice, dialect="spark")
                    if formatted_once != formatted_twice:
                        raise AssertionError(
                            f"Нарушена идемпотентность:\n--- PASS 1 ---\n{formatted_once}\n--- PASS 2 ---\n{formatted_twice}"
                        )

                    passed += 1
                    print(f"  ✅ PASS {label}")
                except Exception as ex:
                    first_err_line = str(ex).splitlines()[0] if str(ex) else repr(ex)
                    print(f"  ❌ FAIL {label} -> {first_err_line}")
                    failed_details.append(f"{label}:\n{ex}")

        print("-" * 78)
        print(f"📊 ИТОГ SPARK: Прошло {passed} из {total} (✅ PASS: {passed} | ❌ FAIL: {len(failed_details)})")
        print("=" * 78)

        if failed_details:
            self.fail(f"Упало {len(failed_details)} из {total} проверок:\n\n" + "\n\n".join(failed_details[:5]))

    def test_10_trino_corpus_all_presets(self) -> None:
        presets = list(FMT_PRESETS.keys())
        total = len(TRINO_CORPUS) * len(presets)
        passed = 0
        failed_details: List[str] = []

        print("\n" + "=" * 78)
        print(f"🚀 ЗАПУСК ПРОВЕРКИ ФОРМАТЕРА (Диалект #8: TRINO | Всего проверок: {total})")
        print("=" * 78)

        idx = 0
        for case_name, raw_sql in TRINO_CORPUS:
            for preset_name in presets:
                idx += 1
                label = f"[{idx:02d}/{total:02d}] trino | {case_name} | preset={preset_name}"
                try:
                    fmt = CustomSqlFormatter(dialect="trino", config={"preset": preset_name})
                    formatted_once = fmt.format_script(raw_sql)
                    assert_lossless_ast(raw_sql, formatted_once, dialect="trino")

                    formatted_twice = fmt.format_script(formatted_once)
                    assert_lossless_ast(raw_sql, formatted_twice, dialect="trino")
                    if formatted_once != formatted_twice:
                        raise AssertionError(
                            f"Нарушена идемпотентность:\n--- PASS 1 ---\n{formatted_once}\n--- PASS 2 ---\n{formatted_twice}"
                        )

                    passed += 1
                    print(f"  ✅ PASS {label}")
                except Exception as ex:
                    first_err_line = str(ex).splitlines()[0] if str(ex) else repr(ex)
                    print(f"  ❌ FAIL {label} -> {first_err_line}")
                    failed_details.append(f"{label}:\n{ex}")

        print("-" * 78)
        print(f"📊 ИТОГ TRINO: Прошло {passed} из {total} (✅ PASS: {passed} | ❌ FAIL: {len(failed_details)})")
        print("=" * 78)

        if failed_details:
            self.fail(f"Упало {len(failed_details)} из {total} проверок:\n\n" + "\n\n".join(failed_details[:5]))

    def test_11_duckdb_corpus_all_presets(self) -> None:
        presets = list(FMT_PRESETS.keys())
        total = len(DUCKDB_CORPUS) * len(presets)
        passed = 0
        failed_details: List[str] = []

        print("\n" + "=" * 78)
        print(f"🚀 ЗАПУСК ПРОВЕРКИ ФОРМАТЕРА (Диалект #9: DUCKDB | Всего проверок: {total})")
        print("=" * 78)

        idx = 0
        for case_name, raw_sql in DUCKDB_CORPUS:
            for preset_name in presets:
                idx += 1
                label = f"[{idx:02d}/{total:02d}] duckdb | {case_name} | preset={preset_name}"
                try:
                    fmt = CustomSqlFormatter(dialect="duckdb", config={"preset": preset_name})
                    formatted_once = fmt.format_script(raw_sql)
                    assert_lossless_ast(raw_sql, formatted_once, dialect="duckdb")

                    formatted_twice = fmt.format_script(formatted_once)
                    assert_lossless_ast(raw_sql, formatted_twice, dialect="duckdb")
                    if formatted_once != formatted_twice:
                        raise AssertionError(
                            f"Нарушена идемпотентность:\n--- PASS 1 ---\n{formatted_once}\n--- PASS 2 ---\n{formatted_twice}"
                        )

                    passed += 1
                    print(f"  ✅ PASS {label}")
                except Exception as ex:
                    first_err_line = str(ex).splitlines()[0] if str(ex) else repr(ex)
                    print(f"  ❌ FAIL {label} -> {first_err_line}")
                    failed_details.append(f"{label}:\n{ex}")

        print("-" * 78)
        print(f"📊 ИТОГ DUCKDB: Прошло {passed} из {total} (✅ PASS: {passed} | ❌ FAIL: {len(failed_details)})")
        print("=" * 78)

        if failed_details:
            self.fail(f"Упало {len(failed_details)} из {total} проверок:\n\n" + "\n\n".join(failed_details[:5]))

    def test_12_trailing_logic_operators_where_having_join_or_and_comments(self) -> None:
        # 1. WHERE + HAVING + JOIN ON в стиле river (right_column) + trailing с однострочными и блочными комментариями
        raw_sql = """
        select o.order_id,
               o.customer_id,
               sum(o.amount) as total_amt
          from orders as o
          left join customers as c
                 on c.customer_id = o.customer_id -- связь по клиенту
                and c.is_active = 1 /* активный клиент */
         where o.a = 1 -- условие a
           and (
                 o.b = 2 -- ветка b
              or o.c = 3 -- ветка c
               ) -- группа OR
           and o.d = 4 -- условие d
         group by o.order_id, o.customer_id
        having sum(o.amount) > 100 -- порог суммы
           and count(*) >= 2;
        """

        river_trailing = dict(FMT_PRESETS["river"], logic_op_style="trailing")
        fmt_river = CustomSqlFormatter(dialect="postgres", config=river_trailing)
        out1 = fmt_river.format_script(raw_sql)

        # Проверяем оператор строго ДО однострочного комментария и выравнивание в river
        self.assertIn(" on c.customer_id = o.customer_id and -- связь по клиенту", out1)
        self.assertIn("\n            c.is_active = 1 /* активный клиент */", out1)
        self.assertIn(" where o.a = 1 and -- условие a", out1)
        self.assertIn(
            "\n       (\n         o.b = 2 or -- ветка b\n         o.c = 3 -- ветка c\n       ) and -- группа OR", out1)
        self.assertIn("\n       o.d = 4 -- условие d", out1)
        self.assertIn("having sum(o.amount) > 100 and -- порог суммы\n       count(*) >= 2;", out1)

        assert_lossless_ast(raw_sql, out1, dialect="postgres")
        out2 = fmt_river.format_script(out1)
        assert_lossless_ast(raw_sql, out2, dialect="postgres")
        self.assertEqual(out1, out2, "Режим trailing должен быть 100% идемпотентным при повторном форматировании!")

        # 2. Режим left_standard (classic_ide) + trailing: отступ +4 для следующих условий
        ide_trailing = dict(FMT_PRESETS["classic_ide"], logic_op_style="trailing")
        fmt_ide = CustomSqlFormatter(dialect="postgres", config=ide_trailing)
        simple_sql = "SELECT a, b FROM t WHERE a = 1 AND b = 2 AND c = 3;"
        out_ide1 = fmt_ide.format_script(simple_sql)
        self.assertIn("WHERE a = 1 AND\n    b = 2 AND\n    c = 3;", out_ide1)
        assert_lossless_ast(simple_sql, out_ide1, dialect="postgres")
        self.assertEqual(out_ide1, fmt_ide.format_script(out_ide1))

        # 3. Верхнеуровневая цепочка OR в WHERE в режиме trailing с комментариями
        or_sql = """
        select id
          from t
         where a = 1 -- первый вариант
            or b = 2 -- второй вариант
            or c = 3;
        """
        out_or1 = fmt_river.format_script(or_sql)
        self.assertIn(" where a = 1 or -- первый вариант\n       b = 2 or -- второй вариант\n       c = 3;", out_or1)
        assert_lossless_ast(or_sql, out_or1, dialect="postgres")
        self.assertEqual(out_or1, fmt_river.format_script(out_or1))

        # 4. Частичное форматирование внутреннего блока CTE без ';' не должно дописывать ';'
        cte_inner = """
                    select deal_id, customer_id, amount
                      from deals
                     where status = 'won' and -- qq
                           closed_at >= cast('2026-10-01' as date) and
                           closed_at < cast('2026-11-01' as date)
                """
        out_partial = fmt_river.format_script(cte_inner, preserve_semicolon=True)
        self.assertFalse(out_partial.rstrip().endswith(";"),
                         "При preserve_semicolon=True в конце фрагмента без ';' не должно появляться ';'")
        assert_lossless_ast(cte_inner, out_partial, dialect="postgres")

    def test_13_tsql_cte_self_alias_and_trailing_logic_in_engine(self) -> None:
        from engine.core.graph_engine import SQLUntanglerEngine

        tsql_query = """
with won as (
      select deal_id, customer_id, amount
        from deals
       where status = 'won' and -- qq
             closed_at >= cast('2026-10-01' as date) and
             closed_at < cast('2026-11-01' as date)
  ),
     by_city as (
      select c.city,
       sum(w.amount) as total
  from won as w
 inner join customers as c
         on c.customer_id = w.customer_id
 group by c.city
  )
select top (10) city, total
  from by_city
 where total >= 100000
 order by total desc;
        """.strip()

        eng = SQLUntanglerEngine(dialect="tsql")
        for logic_mode in ("leading", "trailing"):
            cfg = dict(FMT_PRESETS["river"], logic_op_style=logic_mode)
            res = eng.format_editor_sql(tsql_query, new_config=cfg)
            snippet = res["formatted_snippet"]
            self.assertIn("-- qq", snippet)
            self.assertIn("top (10)", snippet.lower())
            assert_lossless_ast(tsql_query, snippet, dialect="tsql")
            if logic_mode == "trailing":
                self.assertIn("status = 'won' and -- qq", snippet.lower())
            else:
                self.assertIn("and closed_at >= cast('2026-10-01' as date)", snippet.lower())

    def test_14_window_over_partition_order_by_under_by(self) -> None:
        raw_sql = "select row_number() over (partition by ee order by qq) as x from gr.tt;"

        # 1. River (right_column + under_cols): точное выравнивание «by под by»
        fmt_river = CustomSqlFormatter(dialect="postgres", config={"preset": "river"})
        out_river = fmt_river.format_script(raw_sql)
        expected_river = (
            "select row_number() over (partition by ee\n"
            "                              order by qq) as x\n"
            "  from gr.tt;"
        )
        self.assertEqual(out_river, expected_river)
        assert_lossless_ast(raw_sql, out_river, dialect="postgres")
        self.assertEqual(out_river, fmt_river.format_script(out_river))

        # 2. Classic IDE (left_standard + indent_4): блочный перенос с отступом +4
        fmt_ide = CustomSqlFormatter(dialect="postgres", config={"preset": "classic_ide"})
        out_ide = fmt_ide.format_script(raw_sql)
        expected_ide = (
            "SELECT\n"
            "    ROW_NUMBER() OVER (\n"
            "        PARTITION BY ee\n"
            "        ORDER BY qq\n"
            "    ) AS x\n"
            "FROM gr.tt;"
        )
        self.assertEqual(out_ide, expected_ide)
        assert_lossless_ast(raw_sql, out_ide, dialect="postgres")
        self.assertEqual(out_ide, fmt_ide.format_script(out_ide))

        # 3. Compact: короткое окно остаётся на одной строке
        fmt_compact = CustomSqlFormatter(dialect="postgres", config={"preset": "compact"})
        out_compact = fmt_compact.format_script(raw_sql)
        self.assertIn("ROW_NUMBER() OVER (PARTITION BY ee ORDER BY qq) AS x", out_compact)
        assert_lossless_ast(raw_sql, out_compact, dialect="postgres")

        # 4. Одиночный PARTITION BY без ORDER BY остаётся на одной строке даже в river
        single_part_sql = "select sum(amount) over (partition by dept_id) as dept_sum from sales;"
        out_single = fmt_river.format_script(single_part_sql)
        self.assertIn("sum(amount) over (partition by dept_id) as dept_sum", out_single)
        assert_lossless_ast(single_part_sql, out_single, dialect="postgres")

        # 5. Точность сдвига «by под by» при SELECT DISTINCT
        dist_sql = "select distinct row_number() over (partition by ee order by qq) as x from gr.tt;"
        out_dist = fmt_river.format_script(dist_sql)
        lines_dist = out_dist.splitlines()
        self.assertEqual(lines_dist[0].index(" by "), lines_dist[1].index(" by "))
        assert_lossless_ast(dist_sql, out_dist, dialect="postgres")

if __name__ == "__main__":
    t0 = time.perf_counter()
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(TestSqlFormatterLosslessPostgres)
    runner = unittest.TextTestRunner(verbosity=1)
    result = runner.run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)