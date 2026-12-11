# ============================================================
# WEEK 7 - DIGITAL LENDING DATA WAREHOUSE
# Incremental PostgreSQL OLTP -> ClickHouse OLAP
#
# Features:
#   1. Customer Dimension - SCD Type 2
#   2. Product Dimension
#   3. Loan Application Fact - Latest State
#   4. Loan Application Created Fact - Immutable Stream
#   5. Loan Status Event Fact
#   6. Incremental ETL Watermarks
#   7. ETL Audit Logging
#
# Source: PostgreSQL 17
# Target: ClickHouse
# ============================================================

import hashlib
import os
import sys
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import clickhouse_connect
import psycopg

# pii, loan_policy and cdc_monitor live in the portal folder (/app in the container).
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import pii  # noqa: E402
from cdc_monitor import clickhouse_tls  # noqa: E402
from loan_policy import mask_phone  # noqa: E402

# ============================================================
# CONFIGURATION
# ============================================================

PG_DSN = os.getenv("PG_DSN")

if not PG_DSN:
    raise RuntimeError("PG_DSN environment variable is required. Configure it in docker-compose.yml.")

# Re-read a short window each run so rows committed late by long transactions
# are not skipped. Every fact load below is idempotent, so replays are safe.
OVERLAP = int(os.getenv("ETL_OVERLAP_SECONDS", "120"))

# Session-level advisory lock: only one ETL run at a time.
ETL_LOCK_KEY = 728001
EXIT_ALREADY_RUNNING = 75

CH_HOST = os.getenv("CLICKHOUSE_HOST", "clickhouse")
CH_PORT = int(os.getenv("CLICKHOUSE_PORT", "8123"))
CH_USER = os.getenv("CLICKHOUSE_USER", "loan_user")
CH_PASSWORD = os.getenv("CLICKHOUSE_PASSWORD")
if not CH_PASSWORD:
    raise RuntimeError("CLICKHOUSE_PASSWORD environment variable is required")
CH_DATABASE = os.getenv("CLICKHOUSE_DATABASE", "loan_dw")


# ============================================================
# HELPER FUNCTIONS
# ============================================================


def skey(*parts):
    """Generate deterministic surrogate keys."""

    raw = "|".join(map(str, parts)).encode()

    return int(hashlib.sha256(raw).hexdigest()[:15], 16)


def utc(value):
    """Normalize datetime to UTC."""

    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)

    return value.astimezone(UTC)


def chdt(value):
    """
    Normalize datetime to ClickHouse DateTime64(3).

    PostgreSQL TIMESTAMPTZ:
        Microsecond precision (6 digits)

    ClickHouse DateTime64(3):
        Millisecond precision (3 digits)
    """

    value = utc(value).replace(tzinfo=None)

    milliseconds = (value.microsecond // 1000) * 1000

    return value.replace(microsecond=milliseconds)


def epoch_ms(value):
    """
    Convert timezone-aware datetime into Unix epoch milliseconds.

    Used for reliable effective-date comparison.
    """

    value = utc(value)

    return int(value.timestamp() * 1000)


def watermark(pg, name):
    """Get the last successful ETL watermark."""

    result = pg.execute(
        """
        SELECT last_success_at
        FROM etl_watermarks
        WHERE pipeline_name = %s
        """,
        (name,),
    ).fetchone()

    if result:
        return result[0]

    return datetime(1970, 1, 1, tzinfo=UTC)


def save_wm(pg, name, timestamp):
    """Save ETL watermark inside PostgreSQL transaction."""

    pg.execute(
        """
        INSERT INTO etl_watermarks (
            pipeline_name,
            last_success_at
        )
        VALUES (%s, %s)

        ON CONFLICT (pipeline_name)
        DO UPDATE SET
            last_success_at = EXCLUDED.last_success_at
        """,
        (name, timestamp),
    )


# ============================================================
# CLICKHOUSE DIMENSION LOOKUPS
# ============================================================


def current_dims(ch):
    """
    Latest customer dimension version per customer, in one query.

    Used to detect changes for SCD Type 2.
    """

    rows = ch.query(
        """
        SELECT
            customer_id,
            argMax(customer_name, effective_from),
            argMax(phone, effective_from),
            argMax(city, effective_from),
            max(toUnixTimestamp64Milli(effective_from))

        FROM loan_dw.dim_customer

        GROUP BY customer_id
        """
    ).result_rows

    return {int(row[0]): (tuple(row[1:4]), int(row[4])) for row in rows}


def resolve_customer(ch, customer_id, loan_created_at):
    """
    Resolve the customer surrogate key as of loan creation.

    Compare epoch milliseconds instead of passing a datetime
    parameter directly to DateTime64(3).

    If no historical version exists before the loan timestamp,
    use the earliest available version as a late-arriving
    dimension fallback.
    """

    timestamp_ms = epoch_ms(loan_created_at)

    result = ch.query(
        """
        SELECT customer_key

        FROM loan_dw.dim_customer

        WHERE customer_id = {cid:UInt64}

          AND toUnixTimestamp64Milli(effective_from)
              <= {ts_ms:Int64}

        ORDER BY effective_from DESC

        LIMIT 1
        """,
        parameters={"cid": int(customer_id), "ts_ms": timestamp_ms},
    ).result_rows

    if result:
        return int(result[0][0])

    # --------------------------------------------------------
    # Late-arriving dimension fallback.
    # Use the earliest known version if no version exists
    # before the fact's creation timestamp.
    # --------------------------------------------------------

    fallback = ch.query(
        """
        SELECT customer_key, effective_from

        FROM loan_dw.dim_customer

        WHERE customer_id = {cid:UInt64}

        ORDER BY effective_from ASC

        LIMIT 1
        """,
        parameters={"cid": int(customer_id)},
    ).result_rows

    if fallback:
        print(
            "WARNING: Late-arriving customer dimension. "
            f"Using earliest version for customer_id={customer_id}; "
            f"effective_from={fallback[0][1]}"
        )

        return int(fallback[0][0])

    raise RuntimeError(
        f"Missing customer dimension for customer_id={customer_id}. Customer dimension bootstrap failed."
    )


# ============================================================
# MAIN ETL PROCESS
# ============================================================


def main():
    batch_id = str(uuid.uuid4())

    started_at = datetime.now(UTC)

    read = 0
    written = 0

    pg = None
    ch = None

    try:
        # ----------------------------------------------------
        # 1. CONNECT TO POSTGRESQL
        # ----------------------------------------------------

        print("Connecting to PostgreSQL...")

        pg = psycopg.connect(PG_DSN)

        # One consistent snapshot for every extract below: a fact can never
        # reference a customer that the dimension scan did not see.
        pg.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ

        locked = pg.execute("SELECT pg_try_advisory_lock(%s)", (ETL_LOCK_KEY,)).fetchone()[0]

        if not locked:
            print("Another ETL run is already in progress.")
            sys.exit(EXIT_ALREADY_RUNNING)

        # Start the snapshot only after the lock is held.
        pg.commit()

        print("PostgreSQL connected.")

        # ----------------------------------------------------
        # 2. CONNECT TO CLICKHOUSE
        # ----------------------------------------------------

        print("Connecting to ClickHouse...")

        ch = clickhouse_connect.get_client(
            host=CH_HOST, port=CH_PORT, username=CH_USER, password=CH_PASSWORD, database=CH_DATABASE, **clickhouse_tls()
        )

        print("ClickHouse connected.")

        # Phone numbers loaded before they were masked are masked in place, the
        # same way as mask_phone(), so they compare equal on the next run.
        if ch.query("SELECT count() FROM dim_customer WHERE NOT startsWith(phone, '•')").result_rows[0][0]:
            ch.command(
                "ALTER TABLE dim_customer UPDATE phone = "
                "concat(repeat('•', toUInt64(greatest(lengthUTF8(phone) - 3, 3))), "
                "substringUTF8(phone, toInt64(greatest(lengthUTF8(phone) - 2, 1)))) "
                "WHERE NOT startsWith(phone, '•') SETTINGS mutations_sync = 2"
            )

        # Upgrade warehouses created before soft deletes were supported.
        ch.command(
            """
            ALTER TABLE loan_dw.fact_loan_application
            ADD COLUMN IF NOT EXISTS is_deleted UInt8 DEFAULT 0
            """
        )

        # ----------------------------------------------------
        # 3. CREATE ETL WATERMARK TABLE
        # ----------------------------------------------------

        pg.execute(
            """
            CREATE TABLE IF NOT EXISTS etl_watermarks (
                pipeline_name VARCHAR(100) PRIMARY KEY,
                last_success_at TIMESTAMPTZ NOT NULL
            )
            """
        )

        # Watermarks use the source clock, which also stamps the source rows.
        source_now = pg.execute("SELECT now()").fetchone()[0]

        # ====================================================
        # 4. CUSTOMER DIMENSION - SCD TYPE 2
        # ====================================================

        print("Processing customer dimension...")

        # IMPORTANT:
        # Read all customers for bootstrap and recovery.
        # Do not depend exclusively on the watermark.
        #
        # Existing dimension rows are checked before insert,
        # so unchanged customers are not duplicated.

        customers = pg.execute(
            """
            SELECT
                customer_id,
                customer_name,
                phone,
                city,
                created_at,
                updated_at

            FROM customers

            ORDER BY customer_id
            """
        ).fetchall()

        customer_rows = []
        known_dims = current_dims(ch)

        for customer_id, customer_name, phone, city, created_at, updated_at in customers:
            old = known_dims.get(customer_id)

            # Names are decrypted for reporting. Phone numbers are not needed
            # there and are kept masked.
            customer_name = pii.decrypt(customer_name, "customer_name")
            phone = mask_phone(pii.decrypt(phone, "phone"))
            attributes = (customer_name, phone, city)

            # First version of a customer
            if old is None:
                effective_at = utc(created_at)

            # New SCD Type 2 version only when
            # tracked customer attributes change.
            elif old[0] != attributes:
                effective_at = utc(updated_at)

                # A new version must sort after the current one, otherwise it
                # would never become current and be re-inserted on every run.
                if epoch_ms(effective_at) <= old[1]:
                    effective_at = datetime.fromtimestamp((old[1] + 1) / 1000, tz=UTC)

            else:
                continue

            customer_key = skey(customer_id, effective_at.isoformat())

            row_version = epoch_ms(effective_at)

            customer_rows.append(
                (
                    customer_key,
                    customer_id,
                    customer_name,
                    phone,
                    city,
                    chdt(effective_at),
                    chdt(updated_at),
                    row_version,
                )
            )

        if customer_rows:
            ch.insert(
                "dim_customer",
                customer_rows,
                column_names=[
                    "customer_key",
                    "customer_id",
                    "customer_name",
                    "phone",
                    "city",
                    "effective_from",
                    "source_updated_at",
                    "row_version",
                ],
            )

        read += len(customers)
        written += len(customer_rows)

        # Save watermark for reporting and tracking.
        # Full customer scan above provides bootstrap recovery.
        customer_cutoff = source_now

        save_wm(pg, "customers", customer_cutoff)

        print(f"Customers read={len(customers)}, dimension versions inserted={len(customer_rows)}")

        # ====================================================
        # 5. PRODUCT DIMENSION
        # ====================================================

        print("Processing product dimension...")

        products = pg.execute(
            """
            SELECT
                product_id,
                product_code,
                product_name,
                annual_interest_rate

            FROM loan_products

            ORDER BY product_id
            """
        ).fetchall()

        product_rows = []

        for product_id, code, name, rate in products:
            product_rows.append(
                (skey("product", product_id), product_id, code, name, Decimal(rate), epoch_ms(source_now))
            )

        if product_rows:
            ch.insert(
                "dim_product",
                product_rows,
                column_names=[
                    "product_key",
                    "product_id",
                    "product_code",
                    "product_name",
                    "annual_interest_rate",
                    "row_version",
                ],
            )

        read += len(products)
        written += len(product_rows)

        print(f"Products read={len(products)}, rows written={len(product_rows)}")

        # ====================================================
        # 6. LATEST-STATE APPLICATION FACT
        # ====================================================

        print("Processing loan application facts...")

        app_watermark = watermark(pg, "applications")

        app_cutoff = source_now

        applications = pg.execute(
            """
            SELECT
                loan_id,
                application_number,
                customer_id,
                product_id,
                loan_amount,
                tenor_months,
                loan_purpose,
                loan_status,
                created_at,
                updated_at

            FROM loan_applications

            WHERE updated_at > %s
              AND updated_at <= %s

            ORDER BY updated_at, loan_id
            """,
            (app_watermark - timedelta(seconds=OVERLAP), app_cutoff),
        ).fetchall()

        application_rows = []

        for (
            loan_id,
            application_number,
            customer_id,
            product_id,
            loan_amount,
            tenor,
            purpose,
            status,
            created_at,
            updated_at,
        ) in applications:
            # Customer dimension must be available first.
            customer_key = resolve_customer(ch, customer_id, created_at)

            product_key = skey("product", product_id)

            application_rows.append(
                (
                    loan_id,
                    application_number,
                    customer_key,
                    product_key,
                    utc(created_at).date(),
                    Decimal(loan_amount),
                    tenor,
                    purpose,
                    status,
                    chdt(created_at),
                    chdt(updated_at),
                    epoch_ms(updated_at),
                )
            )

        if application_rows:
            ch.insert(
                "fact_loan_application",
                application_rows,
                column_names=[
                    "loan_id",
                    "application_number",
                    "customer_key",
                    "product_key",
                    "application_date",
                    "loan_amount",
                    "tenor_months",
                    "loan_purpose",
                    "loan_status",
                    "source_created_at",
                    "source_updated_at",
                    "row_version",
                ],
            )

        read += len(applications)
        written += len(application_rows)

        save_wm(pg, "applications", app_cutoff)

        print(f"Applications read={len(applications)}, facts written={len(application_rows)}")

        # ====================================================
        # 6b. RECONCILE DELETED APPLICATIONS
        # ====================================================

        # Hard deletes leave no changed row for the watermark to find, so
        # compare keys and soft-delete facts missing from the source.

        source_loans = {
            (row[0], utc(row[1]).date())
            for row in pg.execute("SELECT loan_id, created_at FROM loan_applications").fetchall()
        }

        fact_columns = [
            "loan_id",
            "application_number",
            "customer_key",
            "product_key",
            "application_date",
            "loan_amount",
            "tenor_months",
            "loan_purpose",
            "loan_status",
            "source_created_at",
            "source_updated_at",
            "row_version",
        ]

        active_facts = ch.query(
            f"""
            SELECT {", ".join(fact_columns)}
            FROM loan_dw.fact_loan_application FINAL
            WHERE is_deleted = 0
            """
        ).result_rows

        if active_facts and not source_loans:
            # Almost certainly a source outage or reset, not a real purge.
            print("WARNING: Source has no loan applications; skipping delete reconciliation.")
            deleted_rows = []

        else:
            deleted_rows = [
                # Must outrank the stored version, but stay below any later
                # source update so a restored loan becomes active again.
                tuple(row[:-1]) + (int(row[-1]) + 1, 1)
                for row in active_facts
                if (int(row[0]), row[4]) not in source_loans
            ]

        if deleted_rows:
            ch.insert("fact_loan_application", deleted_rows, column_names=fact_columns + ["is_deleted"])

        written += len(deleted_rows)

        print(f"Deleted applications reconciled={len(deleted_rows)}")

        # ====================================================
        # 7. IMMUTABLE APPLICATION-CREATED FACT
        # ====================================================

        print("Processing application-created events...")

        created_watermark = watermark(pg, "application_created")

        created_cutoff = source_now

        created_records = pg.execute(
            """
            SELECT
                loan_id,
                created_at,
                loan_amount

            FROM loan_applications

            WHERE created_at > %s
              AND created_at <= %s

            ORDER BY created_at, loan_id
            """,
            (created_watermark - timedelta(seconds=OVERLAP), created_cutoff),
        ).fetchall()

        # The monthly materialized view counts every insert, so a replayed row
        # must not be inserted twice.
        already_loaded = {
            (int(row[0]), row[1])
            for row in ch.query(
                """
                SELECT DISTINCT loan_id, application_date
                FROM loan_dw.fact_loan_application_created
                """
            ).result_rows
        }

        created_rows = [
            (loan_id, utc(created_at).date(), Decimal(amount), chdt(created_cutoff))
            for loan_id, created_at, amount in created_records
            if (loan_id, utc(created_at).date()) not in already_loaded
        ]

        if created_rows:
            ch.insert(
                "fact_loan_application_created",
                created_rows,
                column_names=["loan_id", "application_date", "loan_amount", "ingested_at"],
            )

        read += len(created_records)
        written += len(created_rows)

        save_wm(pg, "application_created", created_cutoff)

        print(f"Application-created events read={len(created_records)}, written={len(created_rows)}")

        # ====================================================
        # 8. LOAN STATUS EVENT FACT
        # ====================================================

        print("Processing loan status events...")

        event_watermark = watermark(pg, "status_events")

        event_cutoff = source_now

        events = pg.execute(
            """
            SELECT
                h.status_event_id,
                h.loan_id,
                l.customer_id,
                l.product_id,
                h.old_status,
                h.new_status,
                h.changed_at,
                h.changed_by,
                l.created_at

            FROM loan_status_history h

            JOIN loan_applications l
                USING (loan_id)

            WHERE h.changed_at > %s
              AND h.changed_at <= %s

            ORDER BY h.changed_at, h.status_event_id
            """,
            (event_watermark - timedelta(seconds=OVERLAP), event_cutoff),
        ).fetchall()

        event_rows = []

        for (
            event_id,
            loan_id,
            customer_id,
            product_id,
            old_status,
            new_status,
            changed_at,
            changed_by,
            created_at,
        ) in events:
            customer_key = resolve_customer(ch, customer_id, created_at)

            product_key = skey("product", product_id)

            event_rows.append(
                (
                    event_id,
                    loan_id,
                    customer_key,
                    product_key,
                    utc(changed_at).date(),
                    old_status or "",
                    new_status,
                    chdt(changed_at),
                    changed_by,
                )
            )

        if event_rows:
            ch.insert(
                "fact_loan_status_event",
                event_rows,
                column_names=[
                    "status_event_id",
                    "loan_id",
                    "customer_key",
                    "product_key",
                    "event_date",
                    "old_status",
                    "new_status",
                    "changed_at",
                    "changed_by",
                ],
            )

        read += len(events)
        written += len(event_rows)

        save_wm(pg, "status_events", event_cutoff)

        print(f"Status events read={len(events)}, written={len(event_rows)}")

        # ====================================================
        # 9. COMMIT POSTGRESQL WATERMARKS
        # ====================================================

        pg.commit()

        # ====================================================
        # 10. ETL AUDIT LOG
        # ====================================================

        finished_at = datetime.now(UTC)

        ch.insert(
            "etl_audit",
            [
                (
                    "loan_oltp_to_loan_dw",
                    batch_id,
                    chdt(started_at),
                    chdt(finished_at),
                    read,
                    written,
                    "SUCCESS",
                    "Incremental ETL completed successfully",
                )
            ],
            column_names=[
                "pipeline_name",
                "batch_id",
                "started_at",
                "finished_at",
                "rows_read",
                "rows_written",
                "status",
                "message",
            ],
        )

        # ====================================================
        # 11. SUCCESS
        # ====================================================

        print("")
        print("=" * 60)
        print("ETL COMPLETED SUCCESSFULLY")
        print("=" * 60)
        print(f"Batch ID   : {batch_id}")
        print(f"Rows read  : {read}")
        print(f"Rows written: {written}")
        print(f"Started    : {started_at}")
        print(f"Finished   : {finished_at}")
        print("=" * 60)

    except Exception as exc:
        if pg is not None:
            pg.rollback()

        if ch is not None:
            try:
                ch.insert(
                    "etl_audit",
                    [
                        (
                            "loan_oltp_to_loan_dw",
                            batch_id,
                            chdt(started_at),
                            chdt(datetime.now(UTC)),
                            read,
                            written,
                            "FAILED",
                            str(exc)[:1000],
                        )
                    ],
                    column_names=[
                        "pipeline_name",
                        "batch_id",
                        "started_at",
                        "finished_at",
                        "rows_read",
                        "rows_written",
                        "status",
                        "message",
                    ],
                )

            except Exception:
                pass

        print("")
        print("=" * 60)
        print("ETL FAILED")
        print("=" * 60)
        print(str(exc))
        print("=" * 60)

        raise

    finally:
        if pg is not None:
            pg.close()

        if ch is not None:
            ch.close()


# ============================================================
# ENTRY POINT
# ============================================================

if __name__ == "__main__":
    main()
