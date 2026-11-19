-- ============================================================================
-- ДЕМО 02: КОРПОРАТИВНЫЙ ПАЙПЛАЙН (15 УЗЛОВ: 6 STAGING + 7 CTE + 2 ВИТРИНЫ)
-- ============================================================================

CREATE TABLE raw_users (
    user_id integer,
    user_name varchar(100),
    region_code varchar(50),
    is_vip integer
);

CREATE TABLE raw_orders_current (
    order_id integer,
    user_id integer,
    promo_code varchar(50),
    currency varchar(50),
    gross_amount decimal(12, 2),
    order_status varchar(50)
);

CREATE TABLE raw_orders_archive (
    order_id integer,
    user_id integer,
    promo_code varchar(50),
    currency varchar(50),
    gross_amount decimal(12, 2),
    order_status varchar(50)
);

CREATE TABLE raw_payments (
    payment_id integer,
    order_id integer,
    paid_amount decimal(12, 2),
    pay_state varchar(50)
);

CREATE TABLE raw_promos (
    promo_code varchar(50),
    discount_pct decimal(12, 2),
    promo_active integer
);

CREATE TABLE raw_fraud_list (
    user_id integer,
    reason varchar(100)
);

INSERT INTO raw_users (user_id, user_name, region_code, is_vip)
VALUES
    (10, 'User_10_Alpha', 'RU-MOW', 1),
    (20, 'User_20_Beta', 'RU-SPB', 1),
    (30, 'User_30_Gamma', 'KZ-ALA', 0),
    (40, 'User_40_Delta', 'RU-MOW', 1);

INSERT INTO raw_orders_current (order_id, user_id, promo_code, currency, gross_amount, order_status)
VALUES
    (1001, 10, 'WELCOME10', 'RUB', 5000.00, 'paid'),
    (1002, 20, 'WELCOME10', 'RUB', 8000.00, 'paid'),
    (1003, 30, null, 'RUB', 3500.00, 'paid'),
    (1004, 40, 'EXPIRED50', 'RUB', 6000.00, 'paid');

INSERT INTO raw_orders_archive (order_id, user_id, promo_code, currency, gross_amount, order_status)
VALUES
    (901, 10, 'WELCOME10', 'RUB', 4200.00, 'paid');

INSERT INTO raw_payments (payment_id, order_id, paid_amount, pay_state)
VALUES
    (501, 901, 4200.00, 'settled'),
    (502, 1001, 4500.00, 'settled'),
    (503, 1002, 4000.00, 'settled'),
    (504, 1002, 3200.00, 'settled'),
    (505, 1003, 3500.00, 'settled'),
    (506, 1004, 3000.00, 'settled');

INSERT INTO raw_promos (promo_code, discount_pct, promo_active)
VALUES
    ('WELCOME10', 10.00, 1),
    ('EXPIRED50', 50.00, 0);

INSERT INTO raw_fraud_list (user_id, reason)
VALUES
    (999, 'bot_activity'),
    (null, 'unknown_session');

CREATE OR REPLACE TABLE mart_order_analytics AS
WITH cte_clean_users AS (
      select *
        from raw_users as u
       where u.user_id not in (
              select fl.user_id
                from raw_fraud_list as fl
            )
  ),
     cte_all_orders AS (
      select oc.order_id,
             oc.user_id,
             oc.promo_code,
             oc.gross_amount,
             oc.order_status
        from raw_orders_current as oc
       where oc.order_status = 'paid'
      union all
      select oa.order_id,
             oa.user_id,
             oa.promo_code,
             oa.gross_amount,
             oa.order_status
        from raw_orders_archive as oa
       where oa.order_status = 'paid'
  ),
     cte_settled_payments AS (
      select p.order_id,
             p.payment_id,
             p.paid_amount
        from raw_payments as p
       where p.pay_state = 'settled'
  ),
     cte_orders_with_users AS (
      select o.order_id,
             o.user_id,
             u.user_name,
             u.region_code,
             u.is_vip,
             o.promo_code,
             o.gross_amount
        from cte_all_orders as o
       inner join cte_clean_users as u
          on o.user_id = u.user_id
  ),
     cte_promo_enriched AS (
      select owu.order_id,
             owu.user_id,
             owu.user_name,
             owu.region_code,
             owu.gross_amount,
             coalesce(pr.discount_pct, 0) as discount_pct,
             round(owu.gross_amount * (100 - coalesce(pr.discount_pct, 0)) / 100.0, 2) as net_amount
        from cte_orders_with_users as owu
        left join raw_promos as pr
          on owu.promo_code = pr.promo_code
         and owu.gross_amount >= 1000
       where pr.promo_active = 1
  ),
     cte_payment_matched AS (
      select pe.order_id,
             pe.user_id,
             pe.user_name,
             pe.region_code,
             pe.gross_amount,
             pe.net_amount,
             sp.paid_amount
        from cte_promo_enriched as pe
       inner join cte_settled_payments as sp
          on pe.order_id = sp.order_id
  )
select pm.order_id,
       pm.user_id,
       pm.user_name,
       pm.region_code,
       pm.gross_amount,
       pm.net_amount,
       pm.paid_amount
  from cte_payment_matched as pm
 limit 50;

CREATE OR REPLACE TABLE mart_regional_summary AS
WITH cte_region_agg AS (
      select m.region_code,
             count(*) as orders_cnt,
             sum(m.net_amount) as total_net_revenue
        from mart_order_analytics as m
       group by m.region_code
      having sum(m.net_amount) > 1000
  )
select ra.region_code,
       ra.orders_cnt,
       ra.total_net_revenue
  from cte_region_agg as ra
 where ra.orders_cnt >= 1;
