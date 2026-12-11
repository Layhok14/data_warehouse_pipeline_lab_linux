"""CDC Control Room: pipeline health, captured events and the live demo table."""

import json
import logging
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import psycopg
from confluent_kafka import Consumer, TopicPartition
from psycopg.rows import dict_row

logger = logging.getLogger("digital-lending-api")

KAFKA_BOOTSTRAP = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "kafka:9092")


def kafka_tls():
    """Client settings for Kafka over TLS (KAFKA_SECURITY_PROTOCOL=SSL)."""
    if os.getenv("KAFKA_SECURITY_PROTOCOL", "PLAINTEXT").upper() != "SSL":
        return {}
    return {
        "security.protocol": "SSL",
        "ssl.ca.location": os.environ["KAFKA_SSL_CA_FILE"],
        "ssl.endpoint.identification.algorithm": "https",
    }


def clickhouse_tls():
    """Client settings for ClickHouse over HTTPS (CLICKHOUSE_SECURE=true)."""
    if os.getenv("CLICKHOUSE_SECURE", "false").lower() != "true":
        return {}
    return {"secure": True, "verify": True, "ca_cert": os.environ["CLICKHOUSE_CA_FILE"]}


CONSUMER_GROUP = os.getenv("KAFKA_GROUP_ID", "loan-dw-clickhouse-raw-v1")
CONNECT_URL = os.getenv("DEBEZIUM_CONNECT_URL", "http://connect:8083").rstrip("/")
CONNECTOR = os.getenv("DEBEZIUM_CONNECTOR", "loan-oltp-postgres-source")
SLOT = os.getenv("DEBEZIUM_SLOT", "loan_dw_debezium")
TOPIC_PREFIX = "loan_oltp.public."
DEMO_TABLE = "cdc_demo_events"
TABLES = ("customers", "loan_products", "loan_applications", "loan_status_history", DEMO_TABLE)
TOPICS = tuple(TOPIC_PREFIX + table for table in TABLES)
OPERATIONS = {
    "c": "Insert",
    "u": "Update",
    "d": "Delete",
    "r": "Snapshot",
    "tombstone": "Tombstone",
    "unknown": "Tombstone",
}
DEMO_STATUSES = ("NEW", "IN_PROGRESS", "COMPLETED")

LAG_WARNING = 100  # Events waiting for the consumer
WAL_WARNING_BYTES = 512 * 1024**2  # WAL PostgreSQL keeps for Debezium
CACHE_SECONDS = 3  # Shared by every open Control Room

_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="cdc")
_cache = {}
_cache_lock = threading.Lock()


def stage(key, name, state, detail, metric="", value=""):
    """state: ok, warning, error."""
    return {"key": key, "name": name, "state": state, "detail": detail, "metric": metric, "value": value}


# ---------------------------------------------------------------- checks


def check_postgres(dsn):
    with psycopg.connect(dsn, connect_timeout=3) as connection:
        slot = connection.execute(
            """
            SELECT active, wal_status,
                   pg_wal_lsn_diff(pg_current_wal_lsn(), confirmed_flush_lsn)::bigint
            FROM pg_replication_slots WHERE slot_name = %s
        """,
            (SLOT,),
        ).fetchone()
    if not slot:
        return stage("postgres", "PostgreSQL", "error", "Replication slot is missing", "WAL held"), None
    active, wal_status, held = slot
    if wal_status == "lost":
        return stage("postgres", "PostgreSQL", "error", "Required WAL was removed; a new snapshot is needed"), held
    if not active:
        return stage("postgres", "PostgreSQL", "error", "Nothing is reading the replication slot"), held
    if held and held > WAL_WARNING_BYTES:
        return stage("postgres", "PostgreSQL", "warning", "Holding a lot of WAL for Debezium"), held
    return stage("postgres", "PostgreSQL", "ok", "Replication slot active"), held


def connect_api(path, method="GET"):
    request = urllib.request.Request(CONNECT_URL + path, method=method)
    with urllib.request.urlopen(request, timeout=3) as response:
        body = response.read()
        return json.loads(body) if body else None


def check_debezium():
    try:
        status = connect_api(f"/connectors/{urllib.parse.quote(CONNECTOR)}/status")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return stage("debezium", "Debezium", "error", "Connector is not registered")
        return stage("debezium", "Debezium", "error", f"Kafka Connect answered {exc.code}")
    states = [status["connector"]["state"]] + [task["state"] for task in status.get("tasks", [])]
    trace = next(
        (task["trace"] for task in status.get("tasks", []) if task.get("trace")), status["connector"].get("trace", "")
    )
    if "FAILED" in states:
        reason = (trace.splitlines() or ["Task failed"])[0].split("Exception: ", 1)[-1]
        return stage("debezium", "Debezium", "error", reason[:220])
    if len(states) < 2:
        return stage("debezium", "Debezium", "warning", "Connector has no running task yet")
    if set(states) != {"RUNNING"}:
        return stage("debezium", "Debezium", "warning", "Connector is " + ", ".join(sorted(set(states))).lower())
    return stage("debezium", "Debezium", "ok", "Connector and task running")


def check_kafka():
    """Broker, topics and consumer lag. Reading committed offsets does not join the group."""
    consumer = Consumer(
        {
            "bootstrap.servers": KAFKA_BOOTSTRAP,
            "group.id": CONSUMER_GROUP,
            "enable.auto.commit": False,
            "socket.timeout.ms": 3000,
            "log_level": 0,
            **kafka_tls(),
        }
    )
    try:
        metadata = consumer.list_topics(timeout=3)
        present = [t for t in TOPICS if t in metadata.topics and metadata.topics[t].error is None]
        partitions = [TopicPartition(t, p) for t in present for p in metadata.topics[t].partitions]
        lag, per_topic = 0, {t: 0 for t in present}
        if partitions:
            for item in consumer.committed(partitions, timeout=3):
                low, high = consumer.get_watermark_offsets(TopicPartition(item.topic, item.partition), timeout=3)
                waiting = max(high - (item.offset if item.offset >= 0 else low), 0)
                lag += waiting
                per_topic[item.topic] += waiting
        return present, lag, per_topic
    finally:
        consumer.close()


def check_clickhouse(client_factory):
    client = client_factory()
    try:
        total, last = client.query("SELECT count(), max(ingested_at) FROM loan_dw.v_cdc_events").result_rows[0]
        return int(total), last.replace(tzinfo=UTC) if total else None
    finally:
        client.close()


def _outcome(future, timeout=9):
    try:
        return future.result(timeout=timeout), None
    except Exception as exc:  # A failed check is a finding, not a server error.
        logger.warning("CDC check failed: %s", exc)
        return None, exc


def pipeline_status(dsn, client_factory):
    with _cache_lock:  # One set of checks at a time, however many browsers are open.
        cached = _cache.get("status")
        if cached and time.monotonic() - cached[0] < CACHE_SECONDS:
            return cached[1]
        futures = {
            "postgres": _pool.submit(check_postgres, dsn),
            "debezium": _pool.submit(check_debezium),
            "kafka": _pool.submit(check_kafka),
            "clickhouse": _pool.submit(check_clickhouse, client_factory),
        }
        results = {key: _outcome(future) for key, future in futures.items()}

        (postgres, _), (debezium, _) = results["postgres"], results["debezium"]
        pg_stage, held = postgres or (stage("postgres", "PostgreSQL", "error", "Database cannot be reached"), None)
        dbz_stage = debezium or stage("debezium", "Debezium", "error", "Kafka Connect cannot be reached")

        present, lag, per_topic = results["kafka"][0] or ([], None, {})
        if results["kafka"][0] is None:
            kafka_stage = stage("kafka", "Kafka", "error", "Broker cannot be reached")
            consumer_stage = stage("consumer", "Consumer", "error", "Lag is unknown while Kafka is down")
        else:
            # A topic appears with the first event of its table, so a missing one is normal.
            missing = len(TOPICS) - len(present)
            kafka_stage = stage(
                "kafka",
                "Kafka",
                "ok",
                f"Broker available; {missing} {'table has' if missing == 1 else 'tables have'} no events yet"
                if missing
                else "Broker and topics available",
            )
            consumer_stage = stage(
                "consumer",
                "Consumer",
                "warning" if lag > LAG_WARNING else "ok",
                "Falling behind" if lag > LAG_WARNING else "Catching up" if lag else "Up to date",
            )
        total, last = results["clickhouse"][0] or (None, None)
        ch_stage = (
            stage("clickhouse", "ClickHouse", "ok", "Receiving events" if total else "Ready, no events yet")
            if results["clickhouse"][0]
            else stage("clickhouse", "ClickHouse", "error", "Warehouse cannot be reached")
        )

        # Events waiting with nothing landing recently means the consumer is stuck.
        if lag and last and kafka_stage["state"] != "error":
            stuck = _cache.get("lag_since")
            if stuck is None or stuck[1] != last:
                _cache["lag_since"] = (time.monotonic(), last)
            elif time.monotonic() - stuck[0] > 60:
                consumer_stage.update(state="error", detail="Events are waiting and none are being processed")
        else:
            _cache.pop("lag_since", None)

        pg_stage.update(metric="WAL held", value=held)
        dbz_stage.update(metric="Connector", value=CONNECTOR)
        kafka_stage.update(metric="Topics", value=f"{len(present)} of {len(TOPICS)}")
        consumer_stage.update(metric="Events waiting", value=lag)
        ch_stage.update(metric="Events stored", value=total)
        stages = [pg_stage, dbz_stage, kafka_stage, consumer_stage, ch_stage]
        worst = next((s for s in ("error", "warning") if any(x["state"] == s for x in stages)), "ok")
        result = {
            "state": worst,
            "stages": stages,
            "lag_by_table": {t.removeprefix(TOPIC_PREFIX): n for t, n in per_topic.items()},
            "last_event_at": last,
            "checked_at": datetime.now(UTC),
        }
        _cache["status"] = (time.monotonic(), result)
        return result


def restart_failed():
    connect_api(f"/connectors/{urllib.parse.quote(CONNECTOR)}/restart?includeTasks=true&onlyFailed=true", "POST")
    with _cache_lock:
        _cache.pop("status", None)


# ---------------------------------------------------------------- events


def activity(client, minutes: int, demo_only: bool):
    """Counts, latency and a gap-free timeline for the chosen window."""
    topics = [TOPIC_PREFIX + DEMO_TABLE] if demo_only else list(TOPICS)
    params = {"minutes": minutes, "topics": topics}
    step = 1 if minutes <= 60 else 30 if minutes <= 1440 else 360
    where = "topic IN {topics:Array(String)} AND ingested_at >= now64(3, 'UTC') - toIntervalMinute({minutes:UInt32})"

    rows = client.query(
        f"""
        SELECT toUnixTimestamp(toStartOfInterval(ingested_at, INTERVAL {step} MINUTE, 'UTC')) AS slot,
               operation, count()
        FROM loan_dw.v_cdc_events WHERE {where} AND operation IN ('c','u','d','r')
        GROUP BY slot, operation
    """,
        parameters=params,
    ).result_rows
    counts = {}
    for slot, operation, count in rows:
        counts.setdefault(int(slot), {})[operation] = int(count)
    now = int(time.time())
    size = step * 60
    start = (now - minutes * 60) // size * size
    timeline = [
        {"at": datetime.fromtimestamp(t, UTC), **{op: counts.get(t, {}).get(op, 0) for op in "cudr"}}
        for t in range(start, now + 1, size)
    ]

    tables = client.query(
        f"""
        SELECT topic, countIf(operation = 'c'), countIf(operation = 'u'), countIf(operation = 'd'),
               countIf(operation = 'r'), max(ingested_at)
        FROM loan_dw.v_cdc_events WHERE {where} GROUP BY topic
    """,
        parameters=params,
    ).result_rows
    found = {row[0]: row for row in tables}
    latency = client.query(
        f"""
        SELECT count(), quantileExact(0.5)(ms), quantileExact(0.95)(ms) FROM (
            SELECT toUnixTimestamp64Milli(ingested_at) - toInt64(source_ts_ms) AS ms
            FROM loan_dw.v_cdc_events
            WHERE {where} AND operation IN ('c','u','d') AND source_ts_ms IS NOT NULL)
        WHERE ms >= 0
    """,
        parameters=params,
    ).result_rows[0]
    return {
        "minutes": minutes,
        "step_minutes": step,
        "timeline": timeline,
        "tables": [
            {
                "table": t.removeprefix(TOPIC_PREFIX),
                "c": int(r[1]),
                "u": int(r[2]),
                "d": int(r[3]),
                "r": int(r[4]),
                "last_at": r[5].replace(tzinfo=UTC) if any(r[1:5]) else None,
            }
            for t in topics
            for r in [found.get(t, (t, 0, 0, 0, 0, None))]
        ],
        "latency_ms": {"median": float(latency[1]), "p95": float(latency[2])} if latency[0] else None,
    }


def list_events(client, demo_only: bool, table="", operation="", search="", limit=50, offset=0):
    topics = [TOPIC_PREFIX + DEMO_TABLE] if demo_only else [TOPIC_PREFIX + table] if table else list(TOPICS)
    operations = {"": [], "tombstone": ["tombstone", "unknown"]}.get(operation, [operation])
    rows = client.query(
        """
        SELECT topic, kafka_partition, kafka_offset, message_key, operation, source_ts_ms, kafka_timestamp, ingested_at
        FROM loan_dw.v_cdc_events
        WHERE topic IN {topics:Array(String)}
          AND (empty({operations:Array(String)}) OR operation IN {operations:Array(String)})
          AND ({search:String} = '' OR positionCaseInsensitive(payload, {search:String}) > 0
               OR positionCaseInsensitive(message_key, {search:String}) > 0)
        ORDER BY ingested_at DESC, topic, kafka_partition, kafka_offset DESC
        LIMIT {limit:UInt32} OFFSET {offset:UInt32}
    """,
        parameters={"topics": topics, "operations": operations, "search": search, "limit": limit + 1, "offset": offset},
    ).result_rows
    return {"events": [event_summary(row) for row in rows[:limit]], "more": len(rows) > limit}


def event_summary(row):
    topic, partition, offset, key, operation, source_ms, kafka_at, ingested_at = row
    return {
        "table": topic.removeprefix(TOPIC_PREFIX),
        "partition": int(partition),
        "offset": int(offset),
        "key": record_key(key),
        "operation": "tombstone" if operation == "unknown" else operation,
        "committed_at": datetime.fromtimestamp(source_ms / 1000, UTC) if source_ms else None,
        "kafka_at": kafka_at.replace(tzinfo=UTC),
        "landed_at": ingested_at.replace(tzinfo=UTC),
    }


def record_key(raw):
    try:
        return ", ".join(str(value) for value in json.loads(raw).values())
    except (ValueError, AttributeError):
        return raw or ""


def event_detail(client, table, partition, offset):
    rows = client.query(
        """
        SELECT topic, kafka_partition, kafka_offset, message_key, operation, source_ts_ms, kafka_timestamp,
               ingested_at, payload
        FROM loan_dw.v_cdc_events
        WHERE topic = {topic:String} AND kafka_partition = {partition:UInt32} AND kafka_offset = {offset:UInt64}
    """,
        parameters={"topic": TOPIC_PREFIX + table, "partition": partition, "offset": offset},
    ).result_rows
    if not rows:
        return None
    try:
        payload = json.loads(rows[0][8]) if rows[0][8] else None
    except ValueError:
        payload = None
    body = payload if isinstance(payload, dict) else {}
    return {
        **event_summary(rows[0][:8]),
        "before": body.get("before"),
        "after": body.get("after"),
        "source": body.get("source"),
        "envelope": payload,
    }


# ---------------------------------------------------------------- live demo


class DemoError(Exception):
    pass


def demo_connection():
    """Uses the role that can reach only the demo table."""
    password = os.getenv("DEMO_PG_PASSWORD", "")
    if not password:
        raise DemoError("The live demo is not configured. Set DEMO_PG_PASSWORD.")
    return psycopg.connect(
        host=os.getenv("DEMO_PG_HOST", "postgres"),
        port=int(os.getenv("DEMO_PG_PORT", "5432")),
        dbname=os.getenv("DEMO_PG_DATABASE", "loan_oltp"),
        user=os.getenv("DEMO_PG_USER", "loan_demo_app"),
        password=password,
        connect_timeout=3,
        row_factory=dict_row,
    )


def _name_column(connection) -> str:
    """The demo table names its column "name"; tables created before 1.0 use "student_name"."""
    row = connection.execute("""
        SELECT column_name FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'cdc_demo_events' AND column_name IN ('name', 'student_name')
        ORDER BY column_name = 'name' DESC LIMIT 1
    """).fetchone()
    return row["column_name"] if row else "name"


def demo_rows():
    with demo_connection() as connection:
        column = _name_column(connection)
        return connection.execute(f"""
            SELECT demo_id, {column} AS name, city, status, created_at, updated_at
            FROM public.cdc_demo_events ORDER BY demo_id DESC LIMIT 50
        """).fetchall()


def demo_write(action, demo_id=None, values=None):
    values = values or {}
    with demo_connection() as connection:
        column = _name_column(connection)  # A fixed identifier, never user input.
        if action == "insert":
            row = connection.execute(
                f"""
                INSERT INTO public.cdc_demo_events ({column}, city, status)
                VALUES (%(name)s, %(city)s, %(status)s) RETURNING demo_id
            """,
                values,
            ).fetchone()
        elif action == "update":
            row = connection.execute(
                f"""
                UPDATE public.cdc_demo_events
                SET {column} = %(name)s, city = %(city)s, status = %(status)s, updated_at = now()
                WHERE demo_id = %(demo_id)s RETURNING demo_id
            """,
                {**values, "demo_id": demo_id},
            ).fetchone()
        else:
            row = connection.execute(
                "DELETE FROM public.cdc_demo_events WHERE demo_id = %s RETURNING demo_id", (demo_id,)
            ).fetchone()
    return row["demo_id"] if row else None


def trace(client, demo_id: int, since: datetime, operation: str):
    """Latest event for a demo record committed at or after `since`."""
    rows = client.query(
        """
        SELECT topic, kafka_partition, kafka_offset, message_key, operation, source_ts_ms, kafka_timestamp, ingested_at
        FROM loan_dw.v_cdc_events
        WHERE topic = {topic:String} AND JSONExtractInt(message_key, 'demo_id') = {id:Int64}
          AND operation = {operation:String} AND source_ts_ms >= {since:UInt64}
        ORDER BY source_ts_ms DESC LIMIT 1
    """,
        parameters={
            "topic": TOPIC_PREFIX + DEMO_TABLE,
            "id": demo_id,
            "operation": operation,
            "since": int((since - timedelta(seconds=1)).timestamp() * 1000),
        },
    ).result_rows
    return event_summary(rows[0]) if rows else None
