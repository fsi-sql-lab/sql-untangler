-- ============================================================================
-- ДЕМО 01a: ОБРАТНЫЙ СИНТЕЗ ДАННЫХ ОТ ЖЕЛАЕМОГО РЕЗУЛЬТАТА ВИТРИНЫ (0 СТРОК В STG)
-- Скопируйте 4 целевые строки из поля «📝 Заметка» наверху в таблицу mart_vip_report
-- в окне «🎲 Данные» и нажмите «⏪ Подобрать данные в таблицы-источники».
-- ============================================================================

create table stg_clients (
    client_id int,
    client_name varchar(100),
    email varchar(100),
    segment varchar(50),
    region varchar(50),
    is_blocked int
);

insert into stg_clients (client_id, client_name, email, segment, region, is_blocked)
values
    (101, 'Client_101_Alpha', 'user_1@mail.ru', 'SMB', 'MSK', 0),
    (102, 'Client_102_Beta', 'user_2@mail.ru', 'CORP', 'SPB', 0),
    (103, 'Client_103_Gamma', 'user_3@mail.ru', 'SMB', 'MSK', 0),
    (777, 'Client_777_VIP', 'user_4@mail.ru', 'VIP', 'MSK', 0),
    (-1, 'total', 'user_5@mail.ru', 'XXX', 'EKB', 0),
    (104, 'Client_104_Gamma', 'user_6@mail.ru', 'XXX', 'MSK', 0);

create table stg_orders (
    order_id int,
    client_id int,
    promo_id int,
    order_amount decimal(12, 2),
    order_status varchar(50)
);

insert into stg_orders (order_id, client_id, promo_id, order_amount, order_status)
values
    (1, 101, 1, 1500, 'PAID'),
    (2, 102, 2, 4200, 'PAID'),
    (3, 103, 3, 2800, 'PAID'),
    (4, 777, null, 9500, 'PAID'),
    (5, -1, 5, 105.82, 'PAID'),
    (6, 104, 6, 1000, 'PAID');

create table stg_promos (
    promo_id int,
    promo_code varchar(50),
    discount_pct int,
    is_active int
);

insert into stg_promos (promo_id, promo_code, discount_pct, is_active)
values
    (1, 'WELCOME10', 1, 1),
    (2, 'CORP_PRO', 2, 1),
    (3, 'SPRING25', 3, 1),
    (5, 'YYY', 5, 1),
    (6, 'YYY', 6, 1);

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

create table final_mart as
select *
  from mart_vip_report
union all
select -1 as client_id,
       'total' as client_name,
       segment,
       region,
       promo_used,
       sum(order_amount),
       '' as client_hash
  from mart_vip_report
 group by segment, region, promo_used;