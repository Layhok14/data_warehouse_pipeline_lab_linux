-- 1. Current application KPIs
SELECT count() total_applications, sum(loan_amount) total_requested,
 countIf(loan_status='APPROVED') approved,
 countIf(loan_status='PENDING') pending,
 countIf(loan_status='REJECTED') rejected
FROM loan_dw.fact_loan_application FINAL WHERE is_deleted=0;

-- 2. Monthly application trend
SELECT toStartOfMonth(application_date) month,count() applications,sum(loan_amount) amount
FROM loan_dw.fact_loan_application FINAL WHERE is_deleted=0 GROUP BY month ORDER BY month;

-- 3. Product performance
SELECT p.product_name,count() applications,sum(f.loan_amount) amount
FROM loan_dw.fact_loan_application AS f FINAL
JOIN loan_dw.dim_product AS p FINAL ON f.product_key=p.product_key
WHERE f.is_deleted=0
GROUP BY p.product_name ORDER BY amount DESC;

-- 4. Customer city performance (fact retains the customer version key at transaction time)
SELECT d.city,count() applications,sum(f.loan_amount) amount
FROM loan_dw.fact_loan_application AS f FINAL
JOIN loan_dw.dim_customer AS d FINAL ON f.customer_key=d.customer_key
WHERE f.is_deleted=0
GROUP BY d.city ORDER BY applications DESC;

-- 5. Status transition history
SELECT new_status,count() transition_count
FROM loan_dw.fact_loan_status_event FINAL GROUP BY new_status ORDER BY transition_count DESC;

-- 6. Materialized View target (insert-time counts: includes loans deleted later)
SELECT application_month,sum(application_count) applications,sum(requested_amount) amount
FROM loan_dw.monthly_application_summary GROUP BY application_month ORDER BY application_month;

-- 7. Customer dimension versions (next effective_from closes previous version)
SELECT customer_id,customer_name,city,effective_from,
 leadInFrame(effective_from,1,toDateTime64('9999-12-31 00:00:00',3))
 OVER(PARTITION BY customer_id ORDER BY effective_from
 ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING) AS next_version_from
FROM loan_dw.dim_customer FINAL ORDER BY customer_id,effective_from;
