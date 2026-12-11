-- Raw, append-oriented Debezium event landing table.
-- Apply manually to existing ClickHouse installations; entrypoint init scripts
-- are only executed when the ClickHouse data directory is first initialized.
CREATE TABLE IF NOT EXISTS loan_dw.cdc_events
(
    event_id String,
    topic LowCardinality(String),
    kafka_partition UInt32,
    kafka_offset UInt64,
    message_key String,
    payload String,
    operation LowCardinality(String),
    source_ts_ms Nullable(UInt64),
    kafka_timestamp DateTime64(3, 'UTC'),
    ingested_at DateTime64(3, 'UTC')
)
ENGINE = ReplacingMergeTree(ingested_at)
PARTITION BY toYYYYMM(kafka_timestamp)
ORDER BY (topic, kafka_partition, kafka_offset);

-- Operational view: latest logical copy of each Kafka record.
CREATE VIEW IF NOT EXISTS loan_dw.v_cdc_events AS
SELECT
    event_id, topic, kafka_partition, kafka_offset,
    message_key, payload, operation, source_ts_ms,
    kafka_timestamp, ingested_at
FROM loan_dw.cdc_events FINAL;
