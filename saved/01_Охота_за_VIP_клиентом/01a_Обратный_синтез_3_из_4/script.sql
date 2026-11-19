-- ============================================================================
-- ДЕМО 01a: ОБРАТНЫЙ СИНТЕЗ ДАННЫХ ОТ ЖЕЛАЕМОГО РЕЗУЛЬТАТА ВИТРИНЫ (0 СТРОК В STG)
-- Скопируйте 4 целевые строки из поля «📝 Заметка» наверху в таблицу mart_vip_report
-- в окне «🎲 Данные» и нажмите «⏪ Подобрать данные в таблицы-источники».
-- ============================================================================

CREATE TABLE stg_clients (
    client_id integer,
    client_name varchar(100),
    email varchar(100),
    segment varchar(50),
    region varchar(50),
    is_blocked integer
);

CREATE TABLE stg_orders (
    order_id integer,
    client_id integer,
    promo_id integer,
    order_amount decimal(12, 2),
    order_status varchar(50)
);

CREATE TABLE stg_promos (
    promo_id integer,
    promo_code varchar(50),
    discount_pct integer,
    is_active integer
);

CREATE OR REPLACE TABLE mart_vip_report AS
WITH cte_clean_clients AS (
      select c.client_id,
             c.client_name,
             c.segment,
             c.region,
             md5(c.email) as client_hash
        from stg_clients as c
       where c.is_blocked = 0
         and c.region in ('MSK', 'SPB')
  ),
     cte_orders_enriched AS (
      select o.order_id,
             o.client_id,
             o.order_amount,
             coalesce(p.promo_code, 'NO_PROMO') as promo_used,
             coalesce(p.discount_pct, 0) as discount_pct
        from stg_orders as o
        left join stg_promos as p
          on p.promo_id = o.promo_id
       where o.order_status = 'PAID'
         and p.is_active = 1
  )
select cl.client_id,
       cl.client_name,
       cl.segment,
       cl.region,
       oe.promo_used,
       oe.order_amount,
       cl.client_hash
  from cte_clean_clients as cl
 inner join cte_orders_enriched as oe
    on oe.client_id = cl.client_id
 where oe.order_amount >= 1000;
