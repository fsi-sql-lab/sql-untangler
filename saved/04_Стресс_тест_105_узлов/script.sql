-- ============================================================================

-- ДЕМО 04: СТРЕСС-ТЕСТ — ПЕРЕПЛЕТЁННАЯ СЕТЬ DWH НА 105 УЗЛОВ

--   • 15 общих таблиц стейджинга (stg_core_01 .. stg_core_15)

--   • 10 промежуточных таблиц-хабов (int_hub_01 .. int_hub_10) + 30 CTE

--   • 5 финальных кросс-доменных витрин (mart_omni_01 .. mart_omni_05) + 45 CTE

-- ============================================================================


CREATE TABLE stg_core_01 (
    entity_id integer,
    parent_key integer,
    amount_01 decimal(12, 2),
    status varchar(50)
);

INSERT INTO stg_core_01 (entity_id, parent_key, amount_01, status)
VALUES
    (1, 1, 10.00, 'active'),
    (2, 2, 20.00, 'active'),
    (3, 3, 30.00, 'active'),
    (4, 4, 40.00, 'active');

CREATE TABLE stg_core_02 (
    entity_id integer,
    parent_key integer,
    amount_02 decimal(12, 2),
    status varchar(50)
);

INSERT INTO stg_core_02 (entity_id, parent_key, amount_02, status)
VALUES
    (1, 1, 100.00, 'active'),
    (2, null, 200.00, 'active'),
    (3, 3, 300.00, 'active'),
    (4, 4, 400.00, 'active');

CREATE TABLE stg_core_03 (
    entity_id integer,
    parent_key integer,
    amount_03 decimal(12, 2),
    status varchar(50)
);

INSERT INTO stg_core_03 (entity_id, parent_key, amount_03, status)
VALUES
    (1, 1, 30.00, 'active'),
    (2, 2, 60.00, 'active'),
    (3, 3, 90.00, 'active'),
    (4, 4, 120.00, 'active');

CREATE TABLE stg_core_04 (
    entity_id integer,
    parent_key integer,
    amount_04 decimal(12, 2),
    status varchar(50)
);

INSERT INTO stg_core_04 (entity_id, parent_key, amount_04, status)
VALUES
    (1, 1, 40.00, 'active'),
    (2, 2, 80.00, 'active'),
    (3, 3, 120.00, 'active'),
    (4, 4, 160.00, 'active');

CREATE TABLE stg_core_05 (
    entity_id integer,
    parent_key integer,
    amount_05 decimal(12, 2),
    status varchar(50)
);

INSERT INTO stg_core_05 (entity_id, parent_key, amount_05, status)
VALUES
    (1, 1, 150.00, 'active'),
    (2, 2, 250.00, 'active'),
    (3, 3, 350.00, 'blocked'),
    (4, 4, 450.00, 'active');

CREATE TABLE stg_core_06 (
    entity_id integer,
    parent_key integer,
    amount_06 decimal(12, 2),
    status varchar(50)
);

INSERT INTO stg_core_06 (entity_id, parent_key, amount_06, status)
VALUES
    (1, 1, 60.00, 'active'),
    (2, 2, 120.00, 'active'),
    (3, 3, 180.00, 'active'),
    (4, 4, 240.00, 'active');

CREATE TABLE stg_core_07 (
    entity_id integer,
    parent_key integer,
    amount_07 decimal(12, 2),
    status varchar(50)
);

INSERT INTO stg_core_07 (entity_id, parent_key, amount_07, status)
VALUES
    (1, 1, 50.00, 'active'),
    (1, 1, 55.00, 'active'),
    (2, 2, 60.00, 'active'),
    (3, 3, 70.00, 'active'),
    (4, 4, 80.00, 'active');

CREATE TABLE stg_core_08 (
    entity_id integer,
    parent_key integer,
    amount_08 decimal(12, 2),
    status varchar(50)
);

INSERT INTO stg_core_08 (entity_id, parent_key, amount_08, status)
VALUES
    (1, 1, 80.00, 'active'),
    (2, 2, 160.00, 'active'),
    (3, 3, 240.00, 'active'),
    (4, 4, 320.00, 'active');

CREATE TABLE stg_core_09 (
    entity_id integer,
    parent_key integer,
    amount_09 decimal(12, 2),
    status varchar(50)
);

INSERT INTO stg_core_09 (entity_id, parent_key, amount_09, status)
VALUES
    (1, 1, 90.00, 'active'),
    (2, 2, 180.00, 'active'),
    (3, 3, 270.00, 'active'),
    (4, 4, 360.00, 'active');

CREATE TABLE stg_core_10 (
    entity_id integer,
    parent_key integer,
    amount_10 decimal(12, 2),
    status varchar(50)
);

INSERT INTO stg_core_10 (entity_id, parent_key, amount_10, status)
VALUES
    (1, 1, 100.00, 'active'),
    (2, 2, 200.00, 'active'),
    (3, 3, 300.00, 'active'),
    (4, 4, 400.00, 'active');

CREATE TABLE stg_core_11 (
    entity_id integer,
    parent_key integer,
    amount_11 decimal(12, 2),
    status varchar(50)
);

INSERT INTO stg_core_11 (entity_id, parent_key, amount_11, status)
VALUES
    (1, 1, 110.00, 'active'),
    (2, 2, 220.00, 'active'),
    (3, 3, 330.00, 'active'),
    (4, 4, 440.00, 'active');

CREATE TABLE stg_core_12 (
    entity_id integer,
    parent_key integer,
    amount_12 decimal(12, 2),
    status varchar(50)
);

INSERT INTO stg_core_12 (entity_id, parent_key, amount_12, status)
VALUES
    (1, 1, 120.00, 'active'),
    (2, 2, 240.00, 'active'),
    (3, 3, 360.00, 'active'),
    (4, 4, 480.00, 'active');

CREATE TABLE stg_core_13 (
    entity_id integer,
    parent_key integer,
    amount_13 decimal(12, 2),
    status varchar(50)
);

INSERT INTO stg_core_13 (entity_id, parent_key, amount_13, status)
VALUES
    (1, 1, 130.00, 'active'),
    (2, 2, 260.00, 'active'),
    (3, 3, 390.00, 'active'),
    (4, 4, 520.00, 'active');

CREATE TABLE stg_core_14 (
    entity_id integer,
    parent_key integer,
    amount_14 decimal(12, 2),
    status varchar(50)
);

INSERT INTO stg_core_14 (entity_id, parent_key, amount_14, status)
VALUES
    (1, 1, 140.00, 'active'),
    (2, 2, 280.00, 'active'),
    (3, 3, 420.00, 'active'),
    (4, 4, 560.00, 'active');

CREATE TABLE stg_core_15 (
    entity_id integer,
    parent_key integer,
    amount_15 decimal(12, 2),
    status varchar(50)
);

INSERT INTO stg_core_15 (entity_id, parent_key, amount_15, status)
VALUES
    (1, 1, 150.00, 'active'),
    (2, 2, 300.00, 'active'),
    (3, 3, 450.00, 'active'),
    (4, 4, 600.00, 'active');

CREATE OR REPLACE TABLE int_hub_01 AS
WITH h_01_prep_a AS (
      select a.entity_id,
             a.parent_key,
             a.amount_01 + b.amount_02 as pair_sum,
             a.status
        from stg_core_01 as a
       inner join stg_core_02 as b
          on a.parent_key = b.entity_id
       where a.status = 'active'
  ),
     h_01_prep_b AS (
      select c.entity_id,
             c.amount_05 as aux_val,
             p.amount_09 as upstream_val
        from stg_core_05 as c
       inner join stg_core_09 as p
          on c.entity_id = p.entity_id
       where c.status = 'active'
  ),
     h_01_merged AS (
      select pa.entity_id,
             pa.pair_sum + pb.aux_val + pb.upstream_val as hub_val,
             pa.status
        from h_01_prep_a as pa
       inner join h_01_prep_b as pb
          on pa.entity_id = pb.entity_id
  )
select m.entity_id,
       m.hub_val,
       m.status
  from h_01_merged as m
 where m.hub_val > 0;

CREATE OR REPLACE TABLE int_hub_02 AS
WITH h_02_prep_a AS (
      select a.entity_id,
             a.parent_key,
             a.amount_03 + b.amount_04 as pair_sum,
             a.status
        from stg_core_03 as a
       inner join stg_core_04 as b
          on a.parent_key = b.entity_id
       where a.status = 'active'
  ),
     h_02_prep_b AS (
      select c.entity_id,
             c.amount_07 as aux_val,
             p.hub_val as upstream_val
        from stg_core_07 as c
       inner join int_hub_01 as p
          on c.entity_id = p.entity_id
       where c.status = 'active'
  ),
     h_02_merged AS (
      select pa.entity_id,
             pa.pair_sum + pb.aux_val + pb.upstream_val as hub_val,
             pa.status
        from h_02_prep_a as pa
       inner join h_02_prep_b as pb
          on pa.entity_id = pb.entity_id
  )
select m.entity_id,
       m.hub_val,
       m.status
  from h_02_merged as m
 where m.hub_val > 0;

CREATE OR REPLACE TABLE int_hub_03 AS
WITH h_03_prep_a AS (
      select a.entity_id,
             a.parent_key,
             a.amount_05 + b.amount_06 as pair_sum,
             a.status
        from stg_core_05 as a
       inner join stg_core_06 as b
          on a.parent_key = b.entity_id
       where a.status = 'active'
  ),
     h_03_prep_b AS (
      select c.entity_id,
             c.amount_09 as aux_val,
             p.hub_val as upstream_val
        from stg_core_09 as c
       inner join int_hub_02 as p
          on c.entity_id = p.entity_id
       where c.status = 'active'
  ),
     h_03_merged AS (
      select pa.entity_id,
             pa.pair_sum + pb.aux_val + pb.upstream_val as hub_val,
             pa.status
        from h_03_prep_a as pa
       inner join h_03_prep_b as pb
          on pa.entity_id = pb.entity_id
  )
select m.entity_id,
       m.hub_val,
       m.status
  from h_03_merged as m
 where m.hub_val > 0;

CREATE OR REPLACE TABLE int_hub_04 AS
WITH h_04_prep_a AS (
      select a.entity_id,
             a.parent_key,
             a.amount_07 + b.amount_08 as pair_sum,
             a.status
        from stg_core_07 as a
       inner join stg_core_08 as b
          on a.parent_key = b.entity_id
       where a.status = 'active'
  ),
     h_04_prep_b AS (
      select c.entity_id,
             c.amount_11 as aux_val,
             p.hub_val as upstream_val
        from stg_core_11 as c
       inner join int_hub_03 as p
          on c.entity_id = p.entity_id
       where c.status = 'active'
  ),
     h_04_merged AS (
      select pa.entity_id,
             pa.pair_sum + pb.aux_val + pb.upstream_val as hub_val,
             pa.status
        from h_04_prep_a as pa
       inner join h_04_prep_b as pb
          on pa.entity_id = pb.entity_id
  )
select m.entity_id,
       m.hub_val,
       m.status
  from h_04_merged as m
 where m.hub_val > 0;

CREATE OR REPLACE TABLE int_hub_05 AS
WITH h_05_prep_a AS (
      select a.entity_id,
             a.parent_key,
             a.amount_09 + b.amount_10 as pair_sum,
             a.status
        from stg_core_09 as a
       inner join stg_core_10 as b
          on a.parent_key = b.entity_id
       where a.status = 'active'
  ),
     h_05_prep_b AS (
      select c.entity_id,
             c.amount_13 as aux_val,
             p.hub_val as upstream_val
        from stg_core_13 as c
       inner join int_hub_04 as p
          on c.entity_id = p.entity_id
       where c.status = 'active'
  ),
     h_05_merged AS (
      select pa.entity_id,
             pa.pair_sum + pb.aux_val + pb.upstream_val as hub_val,
             pa.status
        from h_05_prep_a as pa
       inner join h_05_prep_b as pb
          on pa.entity_id = pb.entity_id
  )
select m.entity_id,
       m.hub_val,
       m.status
  from h_05_merged as m
 where m.hub_val > 0;

CREATE OR REPLACE TABLE int_hub_06 AS
WITH h_06_prep_a AS (
      select a.entity_id,
             a.parent_key,
             a.amount_11 + b.amount_12 as pair_sum,
             a.status
        from stg_core_11 as a
       inner join stg_core_12 as b
          on a.parent_key = b.entity_id
       where a.status = 'active'
  ),
     h_06_prep_b AS (
      select c.entity_id,
             c.amount_15 as aux_val,
             p.hub_val as upstream_val
        from stg_core_15 as c
       inner join int_hub_05 as p
          on c.entity_id = p.entity_id
       where c.status = 'active'
  ),
     h_06_merged AS (
      select pa.entity_id,
             pa.pair_sum + pb.aux_val + pb.upstream_val as hub_val,
             pa.status
        from h_06_prep_a as pa
       inner join h_06_prep_b as pb
          on pa.entity_id = pb.entity_id
  )
select m.entity_id,
       m.hub_val,
       m.status
  from h_06_merged as m
 where m.hub_val > 0;

CREATE OR REPLACE TABLE int_hub_07 AS
WITH h_07_prep_a AS (
      select a.entity_id,
             a.parent_key,
             a.amount_13 + b.amount_14 as pair_sum,
             a.status
        from stg_core_13 as a
       inner join stg_core_14 as b
          on a.parent_key = b.entity_id
       where a.status = 'active'
  ),
     h_07_prep_b AS (
      select c.entity_id,
             c.amount_02 as aux_val,
             p.hub_val as upstream_val
        from stg_core_02 as c
       inner join int_hub_06 as p
          on c.entity_id = p.entity_id
       where c.status = 'active'
  ),
     h_07_merged AS (
      select pa.entity_id,
             pa.pair_sum + pb.aux_val + pb.upstream_val as hub_val,
             pa.status
        from h_07_prep_a as pa
       inner join h_07_prep_b as pb
          on pa.entity_id = pb.entity_id
  )
select m.entity_id,
       m.hub_val,
       m.status
  from h_07_merged as m
 where m.hub_val > 0;

CREATE OR REPLACE TABLE int_hub_08 AS
WITH h_08_prep_a AS (
      select a.entity_id,
             a.parent_key,
             a.amount_15 + b.amount_01 as pair_sum,
             a.status
        from stg_core_15 as a
       inner join stg_core_01 as b
          on a.parent_key = b.entity_id
       where a.status = 'active'
  ),
     h_08_prep_b AS (
      select c.entity_id,
             c.amount_04 as aux_val,
             p.hub_val as upstream_val
        from stg_core_04 as c
       inner join int_hub_07 as p
          on c.entity_id = p.entity_id
       where c.status = 'active'
  ),
     h_08_merged AS (
      select pa.entity_id,
             pa.pair_sum + pb.aux_val + pb.upstream_val as hub_val,
             pa.status
        from h_08_prep_a as pa
       inner join h_08_prep_b as pb
          on pa.entity_id = pb.entity_id
  )
select m.entity_id,
       m.hub_val,
       m.status
  from h_08_merged as m
 where m.hub_val > 0;

CREATE OR REPLACE TABLE int_hub_09 AS
WITH h_09_prep_a AS (
      select a.entity_id,
             a.parent_key,
             a.amount_02 + b.amount_03 as pair_sum,
             a.status
        from stg_core_02 as a
       inner join stg_core_03 as b
          on a.parent_key = b.entity_id
       where a.status = 'active'
  ),
     h_09_prep_b AS (
      select c.entity_id,
             c.amount_06 as aux_val,
             p.hub_val as upstream_val
        from stg_core_06 as c
       inner join int_hub_08 as p
          on c.entity_id = p.entity_id
       where c.status = 'active'
  ),
     h_09_merged AS (
      select pa.entity_id,
             pa.pair_sum + pb.aux_val + pb.upstream_val as hub_val,
             pa.status
        from h_09_prep_a as pa
       inner join h_09_prep_b as pb
          on pa.entity_id = pb.entity_id
  )
select m.entity_id,
       m.hub_val,
       m.status
  from h_09_merged as m
 where m.hub_val > 0;

CREATE OR REPLACE TABLE int_hub_10 AS
WITH h_10_prep_a AS (
      select a.entity_id,
             a.parent_key,
             a.amount_04 + b.amount_05 as pair_sum,
             a.status
        from stg_core_04 as a
       inner join stg_core_05 as b
          on a.parent_key = b.entity_id
       where a.status = 'active'
  ),
     h_10_prep_b AS (
      select c.entity_id,
             c.amount_08 as aux_val,
             p.hub_val as upstream_val
        from stg_core_08 as c
       inner join int_hub_09 as p
          on c.entity_id = p.entity_id
       where c.status = 'active'
  ),
     h_10_merged AS (
      select pa.entity_id,
             pa.pair_sum + pb.aux_val + pb.upstream_val as hub_val,
             pa.status
        from h_10_prep_a as pa
       inner join h_10_prep_b as pb
          on pa.entity_id = pb.entity_id
  )
select m.entity_id,
       m.hub_val,
       m.status
  from h_10_merged as m
 where m.hub_val > 0;

CREATE OR REPLACE TABLE mart_omni_01 AS
WITH m1_step_1 AS (
      select u1.entity_id,
             u1.hub_val + u2.hub_val as s1_val
        from int_hub_01 as u1
       inner join int_hub_02 as u2
          on u1.entity_id = u2.entity_id
  ),
     m1_step_2 AS (
      select u3.entity_id,
             u3.hub_val + d1.amount_04 as s2_val
        from int_hub_04 as u3
       inner join stg_core_04 as d1
          on u3.entity_id = d1.entity_id
       where d1.status = 'active'
  ),
     m1_step_3 AS (
      select u4.entity_id,
             u4.hub_val + d2.amount_06 as s3_val
        from int_hub_06 as u4
        left join stg_core_06 as d2
          on u4.entity_id = d2.entity_id
  ),
     m1_diamond_left AS (
      select a.entity_id,
             a.s1_val + b.s2_val as dl_val
        from m1_step_1 as a
       inner join m1_step_2 as b
          on a.entity_id = b.entity_id
  ),
     m1_diamond_right AS (
      select b.entity_id,
             b.s2_val + c.s3_val as dr_val
        from m1_step_2 as b
       inner join m1_step_3 as c
          on b.entity_id = c.entity_id
  ),
     m1_diamond_join AS (
      select l.entity_id,
             l.dl_val + r.dr_val as dm_val
        from m1_diamond_left as l
       inner join m1_diamond_right as r
          on l.entity_id = r.entity_id
  ),
     m1_cross_mart AS (
      select dj.entity_id,
             dj.dm_val + pm.hub_val as cm_val
        from m1_diamond_join as dj
       inner join int_hub_08 as pm
          on dj.entity_id = pm.entity_id
  ),
     m1_union_stream AS (
      select cm.entity_id,
             cm.cm_val as stream_val
        from m1_cross_mart as cm
      union all
      select h5.entity_id,
             h5.hub_val as stream_val
        from int_hub_08 as h5
       where h5.hub_val > 50
  ),
     m1_final_agg AS (
      select us.entity_id,
             count(*) as branches_cnt,
             sum(us.stream_val) as omni_total
        from m1_union_stream as us
       group by us.entity_id
  )
select fa.entity_id,
       fa.branches_cnt,
       round(fa.omni_total, 2) as omni_total
  from m1_final_agg as fa
 where fa.omni_total > 0;

CREATE OR REPLACE TABLE mart_omni_02 AS
WITH m2_step_1 AS (
      select u1.entity_id,
             u1.hub_val + u2.hub_val as s1_val
        from int_hub_03 as u1
       inner join int_hub_04 as u2
          on u1.entity_id = u2.entity_id
  ),
     m2_step_2 AS (
      select u3.entity_id,
             u3.hub_val + d1.amount_07 as s2_val
        from int_hub_06 as u3
       inner join stg_core_07 as d1
          on u3.entity_id = d1.entity_id
       where d1.status = 'active'
  ),
     m2_step_3 AS (
      select u4.entity_id,
             u4.hub_val + d2.amount_11 as s3_val
        from int_hub_08 as u4
        left join stg_core_11 as d2
          on u4.entity_id = d2.entity_id
  ),
     m2_diamond_left AS (
      select a.entity_id,
             a.s1_val + b.s2_val as dl_val
        from m2_step_1 as a
       inner join m2_step_2 as b
          on a.entity_id = b.entity_id
  ),
     m2_diamond_right AS (
      select b.entity_id,
             b.s2_val + c.s3_val as dr_val
        from m2_step_2 as b
       inner join m2_step_3 as c
          on b.entity_id = c.entity_id
  ),
     m2_diamond_join AS (
      select l.entity_id,
             l.dl_val + r.dr_val as dm_val
        from m2_diamond_left as l
       inner join m2_diamond_right as r
          on l.entity_id = r.entity_id
  ),
     m2_cross_mart AS (
      select dj.entity_id,
             dj.dm_val + pm.omni_total as cm_val
        from m2_diamond_join as dj
       inner join mart_omni_01 as pm
          on dj.entity_id = pm.entity_id
  ),
     m2_union_stream AS (
      select cm.entity_id,
             cm.cm_val as stream_val
        from m2_cross_mart as cm
      union all
      select h5.entity_id,
             h5.hub_val as stream_val
        from int_hub_10 as h5
       where h5.hub_val > 50
  ),
     m2_final_agg AS (
      select us.entity_id,
             count(*) as branches_cnt,
             sum(us.stream_val) as omni_total
        from m2_union_stream as us
       group by us.entity_id
  )
select fa.entity_id,
       fa.branches_cnt,
       round(fa.omni_total, 2) as omni_total
  from m2_final_agg as fa
 where fa.omni_total > 0;

CREATE OR REPLACE TABLE mart_omni_03 AS
WITH m3_step_1 AS (
      select u1.entity_id,
             u1.hub_val + u2.hub_val as s1_val
        from int_hub_05 as u1
       inner join int_hub_06 as u2
          on u1.entity_id = u2.entity_id
  ),
     m3_step_2 AS (
      select u3.entity_id,
             u3.hub_val + d1.amount_10 as s2_val
        from int_hub_08 as u3
       inner join stg_core_10 as d1
          on u3.entity_id = d1.entity_id
       where d1.status = 'active'
  ),
     m3_step_3 AS (
      select u4.entity_id,
             u4.hub_val + d2.amount_01 as s3_val
        from int_hub_10 as u4
        left join stg_core_01 as d2
          on u4.entity_id = d2.entity_id
  ),
     m3_diamond_left AS (
      select a.entity_id,
             a.s1_val + b.s2_val as dl_val
        from m3_step_1 as a
       inner join m3_step_2 as b
          on a.entity_id = b.entity_id
  ),
     m3_diamond_right AS (
      select b.entity_id,
             b.s2_val + c.s3_val as dr_val
        from m3_step_2 as b
       inner join m3_step_3 as c
          on b.entity_id = c.entity_id
  ),
     m3_diamond_join AS (
      select l.entity_id,
             l.dl_val + r.dr_val as dm_val
        from m3_diamond_left as l
       inner join m3_diamond_right as r
          on l.entity_id = r.entity_id
  ),
     m3_cross_mart AS (
      select dj.entity_id,
             dj.dm_val + pm.omni_total as cm_val
        from m3_diamond_join as dj
       inner join mart_omni_02 as pm
          on dj.entity_id = pm.entity_id
  ),
     m3_union_stream AS (
      select cm.entity_id,
             cm.cm_val as stream_val
        from m3_cross_mart as cm
      union all
      select h5.entity_id,
             h5.hub_val as stream_val
        from int_hub_02 as h5
       where h5.hub_val > 50
  ),
     m3_final_agg AS (
      select us.entity_id,
             count(*) as branches_cnt,
             sum(us.stream_val) as omni_total
        from m3_union_stream as us
       group by us.entity_id
  )
select fa.entity_id,
       fa.branches_cnt,
       round(fa.omni_total, 2) as omni_total
  from m3_final_agg as fa
 where fa.omni_total > 0;

CREATE OR REPLACE TABLE mart_omni_04 AS
WITH m4_step_1 AS (
      select u1.entity_id,
             u1.hub_val + u2.hub_val as s1_val
        from int_hub_07 as u1
       inner join int_hub_08 as u2
          on u1.entity_id = u2.entity_id
  ),
     m4_step_2 AS (
      select u3.entity_id,
             u3.hub_val + d1.amount_13 as s2_val
        from int_hub_10 as u3
       inner join stg_core_13 as d1
          on u3.entity_id = d1.entity_id
       where d1.status = 'active'
  ),
     m4_step_3 AS (
      select u4.entity_id,
             u4.hub_val + d2.amount_06 as s3_val
        from int_hub_02 as u4
        left join stg_core_06 as d2
          on u4.entity_id = d2.entity_id
  ),
     m4_diamond_left AS (
      select a.entity_id,
             a.s1_val + b.s2_val as dl_val
        from m4_step_1 as a
       inner join m4_step_2 as b
          on a.entity_id = b.entity_id
  ),
     m4_diamond_right AS (
      select b.entity_id,
             b.s2_val + c.s3_val as dr_val
        from m4_step_2 as b
       inner join m4_step_3 as c
          on b.entity_id = c.entity_id
  ),
     m4_diamond_join AS (
      select l.entity_id,
             l.dl_val + r.dr_val as dm_val
        from m4_diamond_left as l
       inner join m4_diamond_right as r
          on l.entity_id = r.entity_id
  ),
     m4_cross_mart AS (
      select dj.entity_id,
             dj.dm_val + pm.omni_total as cm_val
        from m4_diamond_join as dj
       inner join mart_omni_03 as pm
          on dj.entity_id = pm.entity_id
  ),
     m4_union_stream AS (
      select cm.entity_id,
             cm.cm_val as stream_val
        from m4_cross_mart as cm
      union all
      select h5.entity_id,
             h5.hub_val as stream_val
        from int_hub_04 as h5
       where h5.hub_val > 50
  ),
     m4_final_agg AS (
      select us.entity_id,
             count(*) as branches_cnt,
             sum(us.stream_val) as omni_total
        from m4_union_stream as us
       group by us.entity_id
  )
select fa.entity_id,
       fa.branches_cnt,
       round(fa.omni_total, 2) as omni_total
  from m4_final_agg as fa
 where fa.omni_total > 0;

CREATE OR REPLACE TABLE mart_omni_05 AS
WITH m5_step_1 AS (
      select u1.entity_id,
             u1.hub_val + u2.hub_val as s1_val
        from int_hub_09 as u1
       inner join int_hub_10 as u2
          on u1.entity_id = u2.entity_id
  ),
     m5_step_2 AS (
      select u3.entity_id,
             u3.hub_val + d1.amount_01 as s2_val
        from int_hub_02 as u3
       inner join stg_core_01 as d1
          on u3.entity_id = d1.entity_id
       where d1.status = 'active'
  ),
     m5_step_3 AS (
      select u4.entity_id,
             u4.hub_val + d2.amount_11 as s3_val
        from int_hub_04 as u4
        left join stg_core_11 as d2
          on u4.entity_id = d2.entity_id
  ),
     m5_diamond_left AS (
      select a.entity_id,
             a.s1_val + b.s2_val as dl_val
        from m5_step_1 as a
       inner join m5_step_2 as b
          on a.entity_id = b.entity_id
  ),
     m5_diamond_right AS (
      select b.entity_id,
             b.s2_val + c.s3_val as dr_val
        from m5_step_2 as b
       inner join m5_step_3 as c
          on b.entity_id = c.entity_id
  ),
     m5_diamond_join AS (
      select l.entity_id,
             l.dl_val + r.dr_val as dm_val
        from m5_diamond_left as l
       inner join m5_diamond_right as r
          on l.entity_id = r.entity_id
  ),
     m5_cross_mart AS (
      select dj.entity_id,
             dj.dm_val + pm.omni_total as cm_val
        from m5_diamond_join as dj
       inner join mart_omni_04 as pm
          on dj.entity_id = pm.entity_id
  ),
     m5_union_stream AS (
      select cm.entity_id,
             cm.cm_val as stream_val
        from m5_cross_mart as cm
      union all
      select h5.entity_id,
             h5.hub_val as stream_val
        from int_hub_06 as h5
       where h5.hub_val > 50
  ),
     m5_final_agg AS (
      select us.entity_id,
             count(*) as branches_cnt,
             sum(us.stream_val) as omni_total
        from m5_union_stream as us
       group by us.entity_id
  )
select fa.entity_id,
       fa.branches_cnt,
       round(fa.omni_total, 2) as omni_total
  from m5_final_agg as fa
 where fa.omni_total > 0;
