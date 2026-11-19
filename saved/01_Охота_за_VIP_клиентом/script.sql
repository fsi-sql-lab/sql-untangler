-- ============================================================================
-- ДЕМО 01: ОХОТА ЗА ПРОПАВШИМ VIP-КЛИЕНТОМ (ЛОКАЛИЗАЦИЯ БАГА LEFT JOIN В WHERE)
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

INSERT INTO stg_clients (client_id, client_name, email, segment, region, is_blocked)
VALUES
    (101, 'Client_101_Alpha', 'alpha@corp.local', 'SMB', 'MSK', 0),
    (102, 'Client_102_Beta', 'beta@corp.local', 'CORP', 'SPB', 0),
    (103, 'Client_103_Gamma', 'gamma@corp.local', 'SMB', 'MSK', 0),
    (777, 'Client_777_VIP', 'vip@omega.local', 'VIP', 'MSK', 0);

INSERT INTO stg_orders (order_id, client_id, promo_id, order_amount, order_status)
VALUES
    (5001, 101, 1, 1500.00, 'PAID'),
    (5002, 102, 2, 4200.00, 'PAID'),
    (5003, 103, 3, 2800.00, 'PAID'),
    (5004, 777, null, 9500.00, 'PAID');

INSERT INTO stg_promos (promo_id, promo_code, discount_pct, is_active)
VALUES
    (1, 'WELCOME10', 10, 1),
    (2, 'CORP_PRO', 15, 1),
    (3, 'SPRING25', 25, 1);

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
