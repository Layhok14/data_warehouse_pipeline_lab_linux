"""Portfolio analytics queries (ClickHouse). Every figure uses the same filtered set of loans."""

from datetime import UTC, date, datetime, timedelta

PERIODS = (0, 30, 90, 365)  # Days; 0 = all time
CITY_LIMIT = 7
TREND_MIN_DAYS = 14  # Keeps the trend readable when the portfolio is new

# Upper bounds are inclusive. 50,000 is the dual-approval limit.
SIZE_BANDS = (
    ("≤5K", 5000),
    ("5–10K", 10000),
    ("10–25K", 25000),
    ("25–50K", 50000),
    ("50–100K", 100000),
    (">100K", None),
)
AGE_BANDS = (("Today", 0), ("1–2 d", 2), ("3–7 d", 7), ("8–14 d", 14), (">14 d", None))

LOANS = """
    SELECT a.loan_id AS loan_id, a.application_date AS application_date, a.loan_amount AS loan_amount,
           a.tenor_months AS tenor_months, a.loan_status AS loan_status,
           a.source_created_at AS created_at, a.customer_key AS customer_key,
           p.product_name AS product_name,
           a.loan_status IN ('APPROVED', 'DISBURSED') AS is_approved
    FROM loan_dw.fact_loan_application AS a FINAL
    LEFT JOIN (SELECT product_key, product_code, product_name FROM loan_dw.dim_product FINAL) AS p
        ON p.product_key = a.product_key
    WHERE a.is_deleted = 0
      AND ({product:String} = '' OR p.product_code = {product:String})
"""
IN_PERIOD = "({days:UInt32} = 0 OR application_date > today() - {days:UInt32})"
PREVIOUS_PERIOD = "application_date > today() - 2 * {days:UInt32} AND application_date <= today() - {days:UInt32}"


def band_index(column, bands):
    conditions = ", ".join(f"{column} <= {limit}, {i}" for i, (_, limit) in enumerate(bands) if limit is not None)
    return f"multiIf({conditions}, {len(bands) - 1})"


def fill_bands(rows, bands):
    found = {int(row[0]): (int(row[1]), float(row[2] or 0)) for row in rows}
    return [
        {"label": label, "applications": found.get(i, (0, 0.0))[0], "amount": found.get(i, (0, 0.0))[1]}
        for i, (label, _) in enumerate(bands)
    ]


def build_trend(rows, days, today):
    """Daily rows -> a gap-free series by day, week or month, whichever suits the span."""
    first = min((row[0] for row in rows), default=today)
    start = today - timedelta(days=days - 1) if days else min(first, today - timedelta(days=TREND_MIN_DAYS - 1))
    span = (today - start).days + 1
    unit = "day" if span <= 31 else "week" if span <= 120 else "month"

    def bucket(day: date) -> date:
        if unit == "week":
            return day - timedelta(days=day.weekday())
        return day.replace(day=1) if unit == "month" else day

    series, day = {}, start
    while day <= today:
        series.setdefault(bucket(day), [0, 0.0, 0.0])
        day += timedelta(days=1)
    for day, count, amount, approved in rows:
        point = series.setdefault(bucket(day), [0, 0.0, 0.0])
        point[0] += int(count)
        point[1] += float(amount or 0)
        point[2] += float(approved or 0)
    return unit, [
        {"period": str(key), "applications": v[0], "amount": v[1], "approved_amount": v[2]}
        for key, v in sorted(series.items())
    ]


def portfolio_summary(client, days: int, product: str):
    params = {"days": days, "product": product}

    def query(sql):
        return client.query(sql, parameters=params).result_rows

    loans = f"(SELECT * FROM ({LOANS}) WHERE {IN_PERIOD})"

    def totals(source):
        row = query(f"""
            SELECT count(), sum(loan_amount), sumIf(loan_amount, is_approved), countIf(is_approved),
                   countIf(loan_status = 'PENDING'), sumIf(loan_amount, loan_status = 'PENDING'),
                   countIf(loan_status = 'APPROVED'), countIf(loan_status = 'REJECTED'),
                   countIf(loan_status = 'DISBURSED'), countIf(loan_status = 'CANCELLED'),
                   sumIf(loan_amount, loan_status = 'DISBURSED')
            FROM {source}
        """)[0]
        count, decided = int(row[0]), int(row[3]) + int(row[7])
        return {
            "total_applications": count,
            "total_requested": float(row[1] or 0),
            "approved_amount": float(row[2] or 0),
            "approved_total": int(row[3]),
            "pending": int(row[4]),
            "pending_amount": float(row[5] or 0),
            "approved": int(row[6]),
            "rejected": int(row[7]),
            "disbursed": int(row[8]),
            "cancelled": int(row[9]),
            "disbursed_amount": float(row[10] or 0),
            "average_amount": float(row[1] or 0) / count if count else None,
            "approval_rate": int(row[3]) / decided if decided else None,
        }

    current = totals(loans)
    previous = totals(f"(SELECT * FROM ({LOANS}) WHERE {PREVIOUS_PERIOD})") if days else None

    daily = query(f"""
        SELECT application_date, count(), sum(loan_amount), sumIf(loan_amount, is_approved)
        FROM {loans} GROUP BY application_date ORDER BY application_date
    """)
    unit, trend = build_trend(daily, days, datetime.now(UTC).date())

    products = query(f"""
        SELECT product_name, count() AS applications, sum(loan_amount) AS amount,
               countIf(is_approved), countIf(loan_status = 'REJECTED')
        FROM {loans} GROUP BY product_name ORDER BY amount DESC, product_name
    """)
    cities = query(f"""
        SELECT if(c.city = '', 'Unknown', c.city) AS city, count() AS applications, sum(l.loan_amount) AS amount
        FROM {loans} AS l
        LEFT JOIN (SELECT customer_key, any(city) AS city FROM loan_dw.dim_customer FINAL GROUP BY customer_key) AS c
            ON c.customer_key = l.customer_key
        GROUP BY city ORDER BY amount DESC, city
    """)
    city_items = [{"label": row[0], "applications": int(row[1]), "amount": float(row[2] or 0)} for row in cities]
    if len(city_items) > CITY_LIMIT:
        rest = city_items[CITY_LIMIT - 1 :]
        city_items = city_items[: CITY_LIMIT - 1] + [
            {
                "label": f"Other ({len(rest)} cities)",
                "applications": sum(x["applications"] for x in rest),
                "amount": sum(x["amount"] for x in rest),
            }
        ]

    sizes = query(f"""
        SELECT {band_index("loan_amount", SIZE_BANDS)} AS band, count(), sum(loan_amount)
        FROM {loans} GROUP BY band
    """)
    tenors = query(f"""
        SELECT tenor_months, count(), sum(loan_amount) FROM {loans} GROUP BY tenor_months ORDER BY tenor_months
    """)
    ages = query(f"""
        SELECT {band_index("dateDiff('day', created_at, now('UTC'))", AGE_BANDS)} AS band, count(), sum(loan_amount)
        FROM {loans} WHERE loan_status = 'PENDING' GROUP BY band
    """)
    # First decision after submission; the time check ignores events of a reused loan ID.
    decision = query(f"""
        SELECT count(), avg(hours) FROM (
            SELECT l.loan_id, dateDiff('minute', any(l.created_at), min(e.changed_at)) / 60 AS hours
            FROM {loans} AS l
            INNER JOIN (SELECT loan_id, changed_at FROM loan_dw.fact_loan_status_event FINAL
                        WHERE new_status IN ('APPROVED', 'REJECTED')) AS e ON e.loan_id = l.loan_id
            WHERE e.changed_at >= l.created_at
            GROUP BY l.loan_id
        )
    """)[0]
    updated = query("""
        SELECT max(finished_at) FROM loan_dw.etl_audit WHERE status = 'SUCCESS' HAVING count() > 0
    """)
    options = query("SELECT product_code, product_name FROM loan_dw.dim_product FINAL ORDER BY product_name")

    return {
        "days": days,
        "product": product,
        **current,
        "decision_hours": float(decision[1]) if decision[0] else None,
        "previous": previous,
        "trend_unit": unit,
        "trend": trend,
        "products": [
            {
                "label": row[0] or "Unknown",
                "applications": int(row[1]),
                "amount": float(row[2] or 0),
                "approval_rate": int(row[3]) / (int(row[3]) + int(row[4])) if row[3] + row[4] else None,
            }
            for row in products
        ],
        "cities": city_items,
        "sizes": fill_bands(sizes, SIZE_BANDS),
        "tenors": [
            {"label": f"{int(row[0])} mo", "applications": int(row[1]), "amount": float(row[2] or 0)} for row in tenors
        ],
        "pending_age": fill_bands(ages, AGE_BANDS),
        "product_options": [{"code": row[0], "name": row[1]} for row in options],
        "updated_at": updated[0][0].replace(tzinfo=UTC) if updated else None,
    }
