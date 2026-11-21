-- ============================================================================
-- ДЕМО 03: POSTGRES PRO И ГРАНИЧНЫЕ КОНСТРУКЦИИ (RECURSIVE, LATERAL, ОКНА, SCD2)
-- ============================================================================

CREATE TABLE departments (
    dept_id integer,
    parent_dept_id integer,
    dept_name varchar(100)
);

CREATE TABLE employees (
    emp_id integer,
    dept_id integer,
    emp_name varchar(100),
    hire_date date
);

CREATE TABLE deals (
    deal_id integer,
    emp_id integer,
    deal_date date,
    deal_amount decimal(12, 2),
    deal_stage varchar(50)
);

CREATE TABLE tax_brackets (
    region varchar(50),
    valid_from date,
    valid_to date,
    tax_rate decimal(12, 2)
);

INSERT INTO departments (dept_id, parent_dept_id, dept_name)
VALUES
    (1, null, 'HQ_Core'),
    (2, 1, 'Sales_Division'),
    (3, 2, 'Enterprise_Desk');

INSERT INTO employees (emp_id, dept_id, emp_name, hire_date)
VALUES
    (101, 2, 'Emp_101_Lead', DATE '2025-03-15'),
    (102, 3, 'Emp_102_Senior', DATE '2025-07-01'),
    (103, 3, 'Emp_103_Analyst', DATE '2026-01-10');

INSERT INTO deals (deal_id, emp_id, deal_date, deal_amount, deal_stage)
VALUES
    (9001, 101, DATE '2026-10-05', 150000.00, 'won'),
    (9002, 101, DATE '2026-10-18', 280000.00, 'won'),
    (9003, 102, DATE '2026-10-12', 95000.00, 'won'),
    (9004, 103, DATE '2026-10-20', 50000.00, 'lost');

INSERT INTO tax_brackets (region, valid_from, valid_to, tax_rate)
VALUES
    ('RU', DATE '2026-01-01', DATE '2026-10-31', 0.13),
    ('RU', DATE '2026-10-10', DATE '2026-12-31', 0.15);

CREATE OR REPLACE TABLE mart_edge_cases AS
WITH RECURSIVE org_hierarchy AS (
      select d.dept_id,
             d.parent_dept_id,
             d.dept_name,
             1 as lvl
        from departments as d
       where d.parent_dept_id is null
      union all
      select ch.dept_id,
             ch.parent_dept_id,
             ch.dept_name,
             p.lvl + 1 as lvl
        from departments as ch
       inner join org_hierarchy as p
          on ch.parent_dept_id = p.dept_id
  ),
     ranked_deals AS (
      select dl.deal_id,
             dl.emp_id,
             dl.deal_date,
             dl.deal_amount,
             row_number() over (partition by dl.emp_id order by dl.deal_amount desc) as rn
        from deals as dl
       where dl.deal_stage = 'won'
  ),
     top_emp_deals AS (
      select rd.deal_id,
             rd.emp_id,
             rd.deal_date,
             rd.deal_amount
        from ranked_deals as rd
       where rd.rn = 1
  )
select e.emp_id,
       e.emp_name,
       oh.dept_name,
       oh.lvl as org_depth,
       td.deal_id as best_deal_id,
       td.deal_amount as best_deal_amount,
       tb.tax_rate,
       lat_cnt.total_won_cnt
  from (
        select emp_id,
               dept_id,
               emp_name
          from employees
      ) as e
 inner join org_hierarchy as oh
    on e.dept_id = oh.dept_id
 inner join top_emp_deals as td
    on e.emp_id = td.emp_id
  left join tax_brackets as tb
    on td.deal_date >= tb.valid_from
   and td.deal_date <= tb.valid_to
 cross join lateral (
        select count(*) as total_won_cnt
          from deals as d_lat
         where d_lat.emp_id = e.emp_id
           and d_lat.deal_stage = 'won'
      ) as lat_cnt;
