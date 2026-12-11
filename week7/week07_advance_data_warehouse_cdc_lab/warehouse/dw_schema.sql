CREATE DATABASE IF NOT EXISTS loan_dw;

CREATE TABLE IF NOT EXISTS loan_dw.dim_customer (
 customer_key UInt64, customer_id UInt64, customer_name String, phone String,
 city String, effective_from DateTime64(3,'UTC'),
 source_updated_at DateTime64(3,'UTC'), row_version UInt64
) ENGINE=ReplacingMergeTree(row_version)
ORDER BY(customer_id,effective_from);

CREATE TABLE IF NOT EXISTS loan_dw.dim_product (
 product_key UInt64, product_id UInt64, product_code String, product_name String,
 annual_interest_rate Decimal(5,2), row_version UInt64
) ENGINE=ReplacingMergeTree(row_version) ORDER BY product_id;

CREATE TABLE IF NOT EXISTS loan_dw.fact_loan_application (
 loan_id UInt64, application_number String, customer_key UInt64, product_key UInt64,
 application_date Date, loan_amount Decimal(15,2), tenor_months UInt16,
 loan_purpose String, loan_status String, source_created_at DateTime64(3,'UTC'),
 source_updated_at DateTime64(3,'UTC'), row_version UInt64,
 is_deleted UInt8 DEFAULT 0 -- 1 = loan no longer exists in the OLTP source
) ENGINE=ReplacingMergeTree(row_version)
PARTITION BY toYYYYMM(application_date) ORDER BY(application_date,loan_id);

CREATE TABLE IF NOT EXISTS loan_dw.fact_loan_application_created (
 loan_id UInt64, application_date Date, loan_amount Decimal(15,2),
 ingested_at DateTime64(3,'UTC')
) ENGINE=ReplacingMergeTree
PARTITION BY toYYYYMM(application_date) ORDER BY loan_id;

CREATE TABLE IF NOT EXISTS loan_dw.fact_loan_status_event (
 status_event_id UInt64, loan_id UInt64, customer_key UInt64, product_key UInt64,
 event_date Date, old_status String, new_status String,
 changed_at DateTime64(3,'UTC'), changed_by String
) ENGINE=ReplacingMergeTree
PARTITION BY toYYYYMM(event_date) ORDER BY status_event_id;

CREATE TABLE IF NOT EXISTS loan_dw.monthly_application_summary (
 application_month Date, application_count UInt64, requested_amount Decimal(18,2)
) ENGINE=SummingMergeTree ORDER BY application_month;

CREATE MATERIALIZED VIEW IF NOT EXISTS loan_dw.mv_monthly_application_summary
TO loan_dw.monthly_application_summary AS
SELECT toStartOfMonth(application_date) AS application_month,
       count() AS application_count, sum(loan_amount) AS requested_amount
FROM loan_dw.fact_loan_application_created GROUP BY application_month;

CREATE TABLE IF NOT EXISTS loan_dw.etl_audit (
 pipeline_name String, batch_id String, started_at DateTime64(3,'UTC'),
 finished_at DateTime64(3,'UTC'), rows_read UInt64, rows_written UInt64,
 status String, message String
) ENGINE=MergeTree ORDER BY(pipeline_name,started_at);

-- Upgrade for warehouses created before soft deletes were supported.
ALTER TABLE loan_dw.fact_loan_application ADD COLUMN IF NOT EXISTS is_deleted UInt8 DEFAULT 0;
