-- Aggregate employees by department.
-- Source: docs/examples/data/employees.json
SELECT department.name AS dept, count(*) AS n, avg(salary.base) AS avg_base
FROM src GROUP BY 1 ORDER BY 1;
