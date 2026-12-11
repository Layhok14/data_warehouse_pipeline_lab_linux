"""Durable Kafka-to-ClickHouse raw CDC landing consumer.

The consumer commits Kafka offsets only after ClickHouse confirms the batch
insert. A crash between insert and offset commit can replay records; the
ReplacingMergeTree key (topic, partition, offset) makes the landing table
logically idempotent when queried with FINAL.
"""

import json
import logging
import os
import signal
import time
from datetime import UTC, datetime

import clickhouse_connect
from confluent_kafka import Consumer, KafkaError, KafkaException

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("dlp-cdc-consumer")

BOOTSTRAP = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "kafka:9092")


def kafka_tls():
    """Settings for Kafka over TLS (KAFKA_SECURITY_PROTOCOL=SSL)."""
    if os.getenv("KAFKA_SECURITY_PROTOCOL", "PLAINTEXT").upper() != "SSL":
        return {}
    return {
        "security.protocol": "SSL",
        "ssl.ca.location": os.environ["KAFKA_SSL_CA_FILE"],
        "ssl.endpoint.identification.algorithm": "https",
    }


def clickhouse_tls():
    """Settings for ClickHouse over HTTPS (CLICKHOUSE_SECURE=true)."""
    if os.getenv("CLICKHOUSE_SECURE", "false").lower() != "true":
        return {}
    return {"secure": True, "verify": True, "ca_cert": os.environ["CLICKHOUSE_CA_FILE"]}


GROUP_ID = os.getenv("KAFKA_GROUP_ID", "loan-dw-clickhouse-raw-v1")
TOPICS = [
    "loan_oltp.public.customers",
    "loan_oltp.public.loan_products",
    "loan_oltp.public.loan_applications",
    "loan_oltp.public.loan_status_history",
    "loan_oltp.public.cdc_demo_events",
]
BATCH_SIZE = int(os.getenv("CDC_BATCH_SIZE", "300"))
FLUSH_SECONDS = float(os.getenv("CDC_FLUSH_SECONDS", "1.0"))
MAX_INSERT_RETRIES = int(os.getenv("CDC_MAX_INSERT_RETRIES", "5"))
if BATCH_SIZE < 1 or FLUSH_SECONDS <= 0 or MAX_INSERT_RETRIES < 1:
    raise RuntimeError("CDC_BATCH_SIZE, CDC_FLUSH_SECONDS and CDC_MAX_INSERT_RETRIES must be positive")

ch = clickhouse_connect.get_client(
    host=os.getenv("CLICKHOUSE_HOST", "clickhouse"),
    port=int(os.getenv("CLICKHOUSE_PORT", "8123")),
    username=os.getenv("CLICKHOUSE_USER", "loan_user"),
    password=os.environ["CLICKHOUSE_PASSWORD"],
    database=os.getenv("CLICKHOUSE_DATABASE", "loan_dw"),
    connect_timeout=10,
    send_receive_timeout=30,
    **clickhouse_tls(),
)

consumer = Consumer(
    {
        "bootstrap.servers": BOOTSTRAP,
        "group.id": GROUP_ID,
        "auto.offset.reset": "earliest",
        "enable.auto.commit": False,
        "enable.partition.eof": False,
        "allow.auto.create.topics": False,
        # Debezium creates a topic with its first event; notice it quickly.
        "topic.metadata.refresh.interval.ms": 10000,
        **kafka_tls(),
    }
)

running = True


def stop(_signum, _frame):
    global running
    running = False


signal.signal(signal.SIGTERM, stop)
signal.signal(signal.SIGINT, stop)


def decode(raw):
    if raw is None:
        return None
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {"_raw": raw.decode("utf-8", errors="replace")}


def as_json(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, default=str) if value is not None else ""


def flush(batch):
    if not batch:
        return 0
    # Batch item: (topic, partition, offset, key, payload, op, source_ts_ms, kafka_ts)
    rows = []
    for topic, partition, offset, key, payload, op, source_ts_ms, kafka_ts in batch:
        rows.append(
            (
                f"{topic}:{partition}:{offset}",
                topic,
                partition,
                offset,
                as_json(key),
                as_json(payload),
                op or "unknown",
                source_ts_ms,
                kafka_ts,
                datetime.now(UTC),
            )
        )
    # Retry transient ClickHouse failures without committing Kafka offsets.
    # If all attempts fail, terminate; Docker restarts the process and Kafka
    # redelivers the uncommitted records (at-least-once delivery).
    for attempt in range(1, MAX_INSERT_RETRIES + 1):
        try:
            ch.insert(
                "cdc_events",
                rows,
                column_names=[
                    "event_id",
                    "topic",
                    "kafka_partition",
                    "kafka_offset",
                    "message_key",
                    "payload",
                    "operation",
                    "source_ts_ms",
                    "kafka_timestamp",
                    "ingested_at",
                ],
            )
            break
        except Exception:
            if attempt >= MAX_INSERT_RETRIES:
                log.exception("ClickHouse insert failed after %d attempts; offsets remain uncommitted", attempt)
                raise
            delay = min(2 ** (attempt - 1), 30)
            log.exception(
                "ClickHouse insert attempt %d/%d failed; retrying in %d seconds", attempt, MAX_INSERT_RETRIES, delay
            )
            time.sleep(delay)
    # Synchronous commit only after ClickHouse insert succeeds.
    consumer.commit(asynchronous=False)
    log.info("Landed %d CDC events in ClickHouse", len(rows))
    return len(rows)


def main():
    consumer.subscribe(TOPICS)
    log.info("Subscribed to %s; bootstrap=%s group=%s", TOPICS, BOOTSTRAP, GROUP_ID)
    batch = []
    last_flush = time.monotonic()
    try:
        while running:
            msg = consumer.poll(0.25)
            if msg is not None:
                if msg.error():
                    # A topic Debezium has not created yet, or a retriable broker
                    # error, must not put the consumer into a restart loop.
                    if msg.error().retriable() or msg.error().code() == KafkaError.UNKNOWN_TOPIC_OR_PART:
                        log.warning("Transient Kafka error: %s", msg.error())
                        continue
                    raise KafkaException(msg.error())
                key = decode(msg.key())
                payload = decode(msg.value())
                # A null value is the Kafka tombstone Debezium emits after a delete.
                op = "tombstone" if payload is None else payload.get("op") if isinstance(payload, dict) else None
                source = payload.get("source", {}) if isinstance(payload, dict) else {}
                source_ts = source.get("ts_ms") if isinstance(source, dict) else None
                if source_ts is None and isinstance(payload, dict):
                    source_ts = payload.get("ts_ms")
                ts_type, ts_value = msg.timestamp()
                if ts_value is None or ts_value < 0:
                    kafka_ts = datetime.now(UTC)
                else:
                    kafka_ts = datetime.fromtimestamp(ts_value / 1000, tz=UTC)
                batch.append(
                    (
                        msg.topic(),
                        msg.partition(),
                        msg.offset(),
                        key,
                        payload,
                        op,
                        source_ts,
                        kafka_ts,
                    )
                )
            if batch and (len(batch) >= BATCH_SIZE or time.monotonic() - last_flush >= FLUSH_SECONDS):
                flush(batch)
                batch.clear()
                last_flush = time.monotonic()
        if batch:
            flush(batch)
            batch.clear()
    finally:
        consumer.close()
        ch.close()
        log.info("CDC consumer stopped")


if __name__ == "__main__":
    main()
