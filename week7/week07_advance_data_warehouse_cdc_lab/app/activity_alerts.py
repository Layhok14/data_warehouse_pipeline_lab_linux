"""Alerts that tell administrators what other users did.

Alerts are read from the existing audit records, so nothing is stored twice.
Only how far each administrator has read is kept here.
"""

from sqlalchemy import text

LIST_LIMIT = 50
COUNT_LIMIT = 100

# Account changes are already in the activity log, so only events that happen
# before a session exists are taken from the sign-in log.
SIGN_IN_LABELS = {
    "LOGIN_SUCCESS": "Signed in",
    "LOGIN_FAILED": "Sign-in failed",
    "LOGIN_BLOCKED": "Sign-in blocked: the account is locked",
    "PASSWORD_RESET_REQUESTED": "Requested a password reset link",
    "PASSWORD_RESET_COMPLETED": "Reset the password with an email link",
}

# A refused page view is always worth an alert; other views are optional.
# Failed sign-ins on the administrator's own account are included.
FEED = """
    (SELECT 'activity' AS source, activity_id AS id, username, role,
            COALESCE(summary, activity_label, resource) AS message,
            COALESCE(http_status, 0) >= 400 AS failed, created_at,
            activity_id > :activity_id AS unread
     FROM app_activity_audit
     WHERE user_id IS DISTINCT FROM :uid
       AND (:views OR action NOT IN ('View', 'Read', 'Session') OR http_status = 403)
       {activity}
     ORDER BY activity_id DESC LIMIT :limit)
    UNION ALL
    (SELECT 'sign_in', a.audit_id, a.username, u.role, a.event_type,
            a.event_type IN ('LOGIN_FAILED', 'LOGIN_BLOCKED'), a.created_at,
            a.audit_id > :audit_id
     FROM app_auth_audit a LEFT JOIN app_users u ON u.username = a.username
     WHERE a.event_type = ANY(:events)
       AND (a.username <> :username OR a.event_type IN ('LOGIN_FAILED', 'LOGIN_BLOCKED'))
       {sign_in}
     ORDER BY a.audit_id DESC LIMIT :limit)
"""
LIST_SQL = text(
    f"SELECT * FROM ({FEED.format(activity='', sign_in='')}) f ORDER BY created_at DESC, id DESC LIMIT :limit"
)
COUNT_SQL = text(
    "SELECT COUNT(*) FROM ("
    + FEED.format(activity="AND activity_id > :activity_id", sign_in="AND a.audit_id > :audit_id")
    + ") f"
)


def ensure_schema(connection):
    connection.execute(
        text("""
        CREATE TABLE IF NOT EXISTS app_alert_reads (
            user_id BIGINT PRIMARY KEY REFERENCES app_users(user_id) ON DELETE CASCADE,
            activity_id BIGINT NOT NULL,
            audit_id BIGINT NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    )


def _latest(connection):
    return connection.execute(
        text("""
        SELECT COALESCE((SELECT MAX(activity_id) FROM app_activity_audit), 0),
               COALESCE((SELECT MAX(audit_id) FROM app_auth_audit), 0)
    """)
    ).one()


def list_alerts(connection, user, views: bool):
    """Newest alerts and the unread count. Alerts start at an administrator's first visit."""
    activity_id, audit_id = _latest(connection)
    connection.execute(
        text("""
        INSERT INTO app_alert_reads(user_id, activity_id, audit_id) VALUES (:uid, :activity, :audit)
        ON CONFLICT (user_id) DO NOTHING
    """),
        {"uid": user["user_id"], "activity": activity_id, "audit": audit_id},
    )
    read = connection.execute(
        text("SELECT activity_id, audit_id FROM app_alert_reads WHERE user_id = :uid"), {"uid": user["user_id"]}
    ).one()
    params = {
        "uid": user["user_id"],
        "username": user["username"],
        "views": views,
        "activity_id": read.activity_id,
        "audit_id": read.audit_id,
        "events": list(SIGN_IN_LABELS),
    }
    rows = connection.execute(LIST_SQL, {**params, "limit": LIST_LIMIT}).mappings().all()
    unread = connection.execute(COUNT_SQL, {**params, "limit": COUNT_LIMIT}).scalar_one()
    items = [
        {**row, "message": SIGN_IN_LABELS.get(row["message"], row["message"])}
        if row["source"] == "sign_in"
        else dict(row)
        for row in rows
    ]
    return {
        "items": items,
        "unread": min(unread, COUNT_LIMIT),
        "latest": {"activity_id": activity_id, "audit_id": audit_id},
    }


def mark_read(connection, user, activity_id: int, audit_id: int):
    """Move the read position forward, never back and never past the newest record."""
    newest_activity, newest_audit = _latest(connection)
    connection.execute(
        text("""
        INSERT INTO app_alert_reads(user_id, activity_id, audit_id) VALUES (:uid, :activity, :audit)
        ON CONFLICT (user_id) DO UPDATE SET
            activity_id = GREATEST(app_alert_reads.activity_id, EXCLUDED.activity_id),
            audit_id = GREATEST(app_alert_reads.audit_id, EXCLUDED.audit_id),
            updated_at = NOW()
    """),
        {"uid": user["user_id"], "activity": min(activity_id, newest_activity), "audit": min(audit_id, newest_audit)},
    )
