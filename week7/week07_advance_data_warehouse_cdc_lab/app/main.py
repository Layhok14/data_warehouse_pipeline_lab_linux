import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import smtplib
import ssl
import subprocess
import sys
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from email.message import EmailMessage
from pathlib import Path

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from jose import JWTError, jwt
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

import activity_alerts
import cdc_monitor
import loan_policy
import pii
import portfolio_analytics

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("digital-lending-api")


# ============================================================
# DATABASE CONFIGURATION
# ============================================================

DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL is required; configure it through the local environment")

engine = create_engine(DATABASE_URL, pool_pre_ping=True, pool_size=5, max_overflow=10)

JWT_SECRET_KEY = os.getenv("JWT_SECRET_KEY")
if not JWT_SECRET_KEY or len(JWT_SECRET_KEY) < 32:
    raise RuntimeError("JWT_SECRET_KEY is required and must be at least 32 characters")
JWT_ALGORITHM = "HS256"
ACCESS_TOKEN_MINUTES = int(os.getenv("ACCESS_TOKEN_MINUTES", "30"))
SESSION_MAX_HOURS = int(os.getenv("SESSION_MAX_HOURS", "8"))  # Absolute session limit
PASSWORD_MAX_AGE_DAYS = 60  # Same as credcheck.password_valid_until in compose.policy.yaml
PASSWORD_HISTORY_COUNT = 5
LOGIN_MAX_ATTEMPTS = 3
LOGIN_LOCK_MINUTES = 60
RESET_TOKEN_MINUTES = 30
SMTP_HOST = os.getenv("SMTP_HOST", "")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USERNAME = os.getenv("SMTP_USERNAME", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
SMTP_FROM = os.getenv("SMTP_FROM", SMTP_USERNAME)
SMTP_USE_TLS = os.getenv("SMTP_USE_TLS", "true").lower() == "true"
PORTAL_BASE_URL = os.getenv("PORTAL_BASE_URL", "http://localhost:8000").rstrip("/")
BOOTSTRAP_USERNAME = os.getenv("APP_BOOTSTRAP_USERNAME", "").strip().lower()
BOOTSTRAP_PASSWORD = os.getenv("APP_BOOTSTRAP_PASSWORD", "")
SYSTEM_ROLES = {"SUPERADMIN", "ADMIN", "LOAN_OFFICER", "ANALYST", "DEMO"}
VALID_ROLES = set(SYSTEM_ROLES)
if not BOOTSTRAP_USERNAME or len(BOOTSTRAP_PASSWORD) < 14:
    raise RuntimeError("Set APP_BOOTSTRAP_USERNAME and APP_BOOTSTRAP_PASSWORD (minimum 14 characters)")

bearer_scheme = HTTPBearer(auto_error=False)
app = FastAPI(title="Digital Loan Portal API", version=os.getenv("DLP_VERSION", "1.0.0"))

# Filled by the endpoint so the activity record can name the loan it changed.
activity_detail = ContextVar("activity_detail", default=None)


def describe_activity(method: str, path: str, status_code: int):
    """Translate API routes into readable business activities for the audit trail."""
    target_id = None
    target_type = "Platform function"

    # Known platform resources and their business names.
    if path.startswith("/api/admin/users"):
        target_type = "Platform user"
        match = re.search(r"/api/admin/users/(\d+)", path)
        target_id = match.group(1) if match else None
        labels = {
            "GET": ("Viewed user directory", "Read"),
            "POST": ("Created platform user", "Create"),
            "PATCH": ("Edited platform user account", "Edit"),
            "DELETE": ("Deleted platform user account", "Delete"),
        }
        if path.endswith("/unlock"):
            labels = {"POST": ("Unlocked user account", "Unlock")}
    elif path.startswith("/api/admin/roles"):
        target_type = "Access role"
        match = re.search(r"/api/admin/roles/(\d+)", path)
        target_id = match.group(1) if match else None
        labels = {
            "GET": ("Viewed role catalogue", "Read"),
            "POST": ("Created custom role", "Create"),
            "PATCH": ("Edited custom role", "Edit"),
            "DELETE": ("Deleted custom role", "Delete"),
        }
    elif path.startswith("/api/admin/privileged-approvals"):
        target_type = "Privileged approval"
        match = re.search(r"/api/admin/privileged-approvals/(\d+)", path)
        target_id = match.group(1) if match else None
        labels = {
            "GET": ("Viewed approval queue", "Read"),
            "POST": ("Reviewed approval request", "Review"),
        }
    elif path.startswith("/api/loans"):
        target_type = "Loan application"
        match = re.search(r"/api/loans/(\d+)", path)
        target_id = match.group(1) if match else None
        if path.endswith("/status"):
            labels = {
                "PATCH": ("Changed loan application status", "Status change"),
                "GET": ("Viewed loan application status", "View"),
            }
        else:
            labels = {
                "GET": ("Viewed loan applications", "View"),
                "POST": ("Created loan application", "Create"),
                "PATCH": ("Edited loan application details", "Edit"),
                "DELETE": ("Deleted loan application", "Delete"),
            }
    elif path.startswith("/api/products"):
        target_type = "Loan product"
        labels = {"GET": ("Viewed loan products", "View")}
    elif path.startswith("/api/analytics"):
        target_type = "Portfolio analytics"
        labels = {"GET": ("Viewed portfolio analytics", "View")}
    elif path.startswith("/api/cdc/demo"):
        target_type = "CDC live demo"
        match = re.search(r"/demo/(\d+)", path)
        target_id = match.group(1) if match else None
        labels = {
            "GET": ("Viewed CDC live demo", "View"),
            "POST": ("Inserted demo record", "Create"),
            "PUT": ("Updated demo record", "Edit"),
            "DELETE": ("Deleted demo record", "Delete"),
        }
    elif path.startswith("/api/cdc"):
        target_type = "CDC pipeline"
        labels = {
            "GET": ("Viewed CDC event", "View"),
            "POST": ("Restarted CDC connector", "Run"),
        }
    elif path.startswith("/api/etl"):
        target_type = "Data pipeline"
        labels = {
            "POST": ("Updated reporting data", "Run"),
            "GET": ("Viewed reporting status", "View"),
        }
    elif path.startswith("/api/auth/refresh"):
        target_type = "User session"
        labels = {"POST": ("Extended session", "Session")}
    elif path.startswith("/api/auth/change-password"):
        target_type = "User credentials"
        labels = {"POST": ("Changed own password", "Security change")}
    elif path.startswith("/api/auth/logout"):
        target_type = "User session"
        labels = {"POST": ("Signed out", "Sign out")}
    elif path.startswith("/api/auth/me"):
        target_type = "User profile"
        labels = {"GET": ("Viewed own account profile", "View")}
    else:
        target_type = "Platform function"
        labels = {
            "GET": ("Viewed platform information", "View"),
            "POST": ("Executed platform operation", "Execute"),
            "PUT": ("Updated platform information", "Edit"),
            "PATCH": ("Updated platform information", "Edit"),
            "DELETE": ("Deleted platform information", "Delete"),
        }

    label, verb = labels.get(method, (f"Accessed {target_type.lower()}", method))
    if status_code == 202 and method in {"PATCH", "DELETE"}:
        label = f"Submitted {verb.lower()} approval request for {target_type.lower()}"
    elif status_code >= 400:
        wording = {"Status change": "change status of", "Security change": "change", "Sign out": "end"}
        label = f"Attempted to {wording.get(verb, verb.lower())} {target_type.lower()} (unsuccessful)"
    summary = label
    if target_id:
        summary = f"{label} · {target_type} ID {target_id}"
    return verb, label, target_type, target_id, summary


ACTIVITY_NAMES = {
    "Loan application": "SELECT application_number FROM loan_applications WHERE CAST(loan_id AS text) = :id",
    "Platform user": "SELECT username FROM app_users WHERE CAST(user_id AS text) = :id",
}


def record_user_activity(token, method, path, status_code, ip_address, user_agent, detail=None):
    try:
        claims = jwt.decode(token, JWT_SECRET_KEY, algorithms=[JWT_ALGORITHM])
        uid = int(claims.get("sub"))
    except (JWTError, TypeError, ValueError):
        return  # Expired or forged tokens have no identity to audit.
    try:
        action, activity_label, target_type, target_id, summary = describe_activity(method, path, status_code)
        with engine.begin() as connection:
            if detail and status_code < 400:
                target_id = target_id or detail.get("id")
                if detail.get("text"):
                    summary = f"{activity_label} · {detail['text']}"
            elif target_id and target_type in ACTIVITY_NAMES:
                name = connection.execute(text(ACTIVITY_NAMES[target_type]), {"id": target_id}).scalar()
                summary = f"{activity_label} · {name}" if name else summary
            connection.execute(
                text("""
                INSERT INTO app_activity_audit
                    (user_id, username, role, action, resource,
                     activity_label, target_type, target_id, summary,
                     http_status, ip_address, user_agent)
                SELECT user_id, username, role, :action, :resource,
                       :activity_label, :target_type, :target_id, :summary,
                       :status, :ip, :agent
                FROM app_users WHERE user_id=:uid
            """),
                {
                    "uid": uid,
                    "action": action,
                    "resource": path[:255],
                    "activity_label": activity_label,
                    "target_type": target_type,
                    "target_id": target_id,
                    "summary": summary,
                    "status": status_code,
                    "ip": ip_address,
                    "agent": user_agent,
                },
            )
    except Exception:
        logger.exception("Unable to record API activity audit event")


DOCS_CSP = (
    "default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; img-src 'self' data: https://fastapi.tiangolo.com; "
    "object-src 'none'; base-uri 'self'; frame-ancestors 'none'"
)

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    # Every portal file is served locally (app/static/vendor), so nothing else is allowed.
    "Content-Security-Policy": (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; "
        "font-src 'self' data:; "
        "img-src 'self' data:; "
        "connect-src 'self'; "
        "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
    ),
}


@app.middleware("http")
async def capture_user_activity(request: Request, call_next):
    detail = {}
    activity_detail.set(detail)
    response = await call_next(request)
    path = request.url.path
    response.headers.update(SECURITY_HEADERS)
    if path in ("/docs", "/redoc", "/docs/oauth2-redirect"):
        # FastAPI's API reference pages load their viewer from a CDN.
        response.headers["Content-Security-Policy"] = DOCS_CSP
    if request.url.scheme == "https":
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
    if path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    elif path == "/" or path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"

    # Login and audit-reader requests are excluded. Login outcomes are recorded by
    # the authentication audit. No request bodies, query strings, or credentials are stored.
    if (
        path.startswith("/api/")
        and path
        not in {
            "/api/auth/login",
            "/api/auth/refresh",
            "/api/admin/auth-audit",
            "/api/admin/activity-audit",
            "/api/admin/alerts",
            "/api/admin/alerts/read",
            # Polled by the Control Room; opening an event is audited.
            "/api/cdc/status",
            "/api/cdc/activity",
            "/api/cdc/events",
        }
        and not path.endswith("/trace")
        and request.method not in {"OPTIONS", "HEAD"}
    ):
        authorization = request.headers.get("authorization", "")
        if authorization.lower().startswith("bearer "):
            # Synchronous database work must not block the event loop.
            await run_in_threadpool(
                record_user_activity,
                authorization.split(" ", 1)[1],
                request.method,
                path,
                response.status_code,
                request.client.host if request.client else None,
                request.headers.get("user-agent", "")[:1000],
                detail,
            )
    return response


app.mount("/static", StaticFiles(directory="static"), name="static")


# ============================================================
# PYDANTIC MODELS
# ============================================================


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=256)


class LoanCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    customer_name: str = Field(min_length=2, max_length=150)
    phone: str = Field(min_length=6, max_length=30)
    city: str = Field(min_length=2, max_length=100)
    product_code: str
    loan_amount: Decimal = Field(gt=0, le=Decimal("10000000"), decimal_places=2)
    tenor_months: int = Field(ge=1, le=120)
    loan_purpose: str = Field(min_length=3, max_length=1000)


class StatusUpdate(BaseModel):
    # The actor is always taken from the access token, never from the request body.
    model_config = ConfigDict(str_strip_whitespace=True)

    loan_status: str = Field(min_length=1, max_length=20)
    comment: str = Field(min_length=5, max_length=500)
    reason_code: str | None = Field(default=None, max_length=40)
    # The version the user reviewed; a newer record must be reviewed again.
    expected_updated_at: datetime | None = None


class ChangeReason(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    reason: str = Field(min_length=8, max_length=500)


class AlertsRead(BaseModel):
    activity_id: int = Field(ge=0, lt=2**63)
    audit_id: int = Field(ge=0, lt=2**63)


class LoanEdit(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    reason: str = Field(min_length=8, max_length=500)
    customer_name: str = Field(min_length=2, max_length=150)
    phone: str = Field(min_length=6, max_length=30)
    city: str = Field(min_length=2, max_length=100)
    product_code: str = Field(min_length=1, max_length=50)
    loan_amount: Decimal = Field(gt=0, le=Decimal("10000000"), decimal_places=2)


# ============================================================
# DATABASE-BACKED IDENTITY AND ROLE-BASED ACCESS CONTROL
# ============================================================


class RoleCreate(BaseModel):
    role_code: str = Field(min_length=2, max_length=30, pattern=r"^[A-Za-z][A-Za-z0-9_]*$")
    role_name: str = Field(min_length=2, max_length=80)
    description: str = Field(default="", max_length=500)
    permissions: dict = Field(default_factory=dict)


class RoleUpdate(BaseModel):
    role_name: str | None = Field(default=None, min_length=2, max_length=80)
    description: str | None = Field(default=None, max_length=500)
    permissions: dict | None = None
    is_active: bool | None = None


# Raw strings: regex escapes use a single backslash.
EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
# Built-in and custom role codes; existence is verified against the database.
ROLE_CODE_PATTERN = r"^[A-Z][A-Z0-9_]{1,29}$"


class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=80, pattern=r"^[A-Za-z0-9_.-]+$")
    email: str = Field(min_length=6, max_length=254, pattern=EMAIL_PATTERN)
    password: str = Field(min_length=14, max_length=256)
    role: str = Field(pattern=ROLE_CODE_PATTERN)


class UserUpdate(BaseModel):
    reason: str = Field(min_length=8, max_length=500)
    username: str | None = Field(default=None, min_length=3, max_length=80, pattern=r"^[A-Za-z0-9_.-]+$")
    email: str | None = Field(default=None, min_length=6, max_length=254, pattern=EMAIL_PATTERN)
    role: str | None = Field(default=None, pattern=ROLE_CODE_PATTERN)
    is_active: bool | None = None
    password: str | None = Field(default=None, min_length=14, max_length=256)


class PasswordResetRequest(BaseModel):
    username: str = Field(min_length=1, max_length=80)


class PasswordResetComplete(BaseModel):
    token: str = Field(min_length=32, max_length=256)
    new_password: str = Field(min_length=14, max_length=256)


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=14, max_length=256)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 310_000)
    return f"pbkdf2_sha256$310000${salt.hex()}${digest.hex()}"


def validate_new_password(password: str):
    if len(password) < 14:
        raise HTTPException(status_code=400, detail="Password must contain at least 14 characters")
    if not re.search(r"[A-Z]", password):
        raise HTTPException(status_code=400, detail="Password must include an uppercase letter")
    if not re.search(r"[a-z]", password):
        raise HTTPException(status_code=400, detail="Password must include a lowercase letter")
    if not re.search(r"\d", password):
        raise HTTPException(status_code=400, detail="Password must include a number")
    if not re.search(r"[^A-Za-z0-9]", password):
        raise HTTPException(status_code=400, detail="Password must include a symbol")


def enforce_password_history(connection, user_id: int, new_password: str, current_hash: str):
    candidates = [current_hash]
    candidates.extend(
        connection.execute(
            text("""
        SELECT password_hash FROM app_password_history
        WHERE user_id=:uid ORDER BY created_at DESC LIMIT :limit
    """),
            {"uid": user_id, "limit": PASSWORD_HISTORY_COUNT},
        )
        .scalars()
        .all()
    )
    if any(verify_password(new_password, item) for item in candidates):
        raise HTTPException(status_code=400, detail="Choose a password that has not been used in your last 5 passwords")


def send_password_reset_email(email: str, username: str, raw_token: str):
    if not SMTP_HOST or not SMTP_FROM:
        raise HTTPException(
            status_code=503, detail="Password reset email is not configured. Contact your system administrator."
        )
    message = EmailMessage()
    message["Subject"] = "Digital Loan Portal password reset"
    message["From"] = SMTP_FROM
    message["To"] = email
    reset_url = f"{PORTAL_BASE_URL}/?reset_token={raw_token}"
    message.set_content(
        f"Hello {username},\n\nA password reset was requested for your Digital Loan Portal account. "
        f"The link expires in {RESET_TOKEN_MINUTES} minutes and can only be used once:\n{reset_url}\n\n"
        "If you did not request this, ignore this email. Your password will not change."
    )
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as server:
        if SMTP_USE_TLS:
            # The certificate is checked against the local CA when one is given.
            server.starttls(context=ssl.create_default_context(cafile=os.getenv("SMTP_CA_FILE") or None))
        if SMTP_USERNAME:
            server.login(SMTP_USERNAME, SMTP_PASSWORD)
        server.send_message(message)


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, rounds, salt_hex, digest_hex = encoded.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        calculated = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(rounds))
        return hmac.compare_digest(calculated.hex(), digest_hex)
    except (ValueError, TypeError):
        return False


DUMMY_PASSWORD_HASH = hash_password(secrets.token_urlsafe(24))


def deliver_password_reset_email(email: str, username: str, raw_token: str):
    # Never reveal whether the account exists or whether delivery failed.
    try:
        send_password_reset_email(email, username, raw_token)
    except Exception:
        logger.exception("Password reset email delivery failed")


def prune_password_history(connection, user_id: int):
    connection.execute(
        text("""
        DELETE FROM app_password_history WHERE user_id=:uid AND history_id NOT IN
          (SELECT history_id FROM app_password_history WHERE user_id=:uid
           ORDER BY created_at DESC, history_id DESC LIMIT :keep)
    """),
        {"uid": user_id, "keep": PASSWORD_HISTORY_COUNT},
    )


def ensure_identity_store():
    # Additive identity tables only; existing lending/warehouse schemas are untouched.
    with engine.begin() as connection:
        connection.execute(
            text("""
            CREATE TABLE IF NOT EXISTS app_users (
                user_id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                username VARCHAR(80) NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                role VARCHAR(30) NOT NULL,
                is_active BOOLEAN NOT NULL DEFAULT TRUE,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                last_login_at TIMESTAMPTZ,
                must_change_password BOOLEAN NOT NULL DEFAULT FALSE
            )
        """)
        )
        connection.execute(
            text("""
            ALTER TABLE app_users
                ADD COLUMN IF NOT EXISTS email VARCHAR(254),
                ADD COLUMN IF NOT EXISTS password_changed_at TIMESTAMPTZ,
                ADD COLUMN IF NOT EXISTS failed_login_attempts INTEGER NOT NULL DEFAULT 0,
                ADD COLUMN IF NOT EXISTS locked_until TIMESTAMPTZ
        """)
        )
        # Older installs restricted role to the built-in codes, which blocks custom roles.
        connection.execute(text("ALTER TABLE app_users DROP CONSTRAINT IF EXISTS app_users_role_check"))
        connection.execute(
            text("""
            UPDATE app_users SET password_changed_at=COALESCE(updated_at, created_at, NOW())
            WHERE password_changed_at IS NULL
        """)
        )
        connection.execute(
            text("""
            CREATE TABLE IF NOT EXISTS app_password_history (
                history_id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                user_id BIGINT NOT NULL REFERENCES app_users(user_id) ON DELETE CASCADE,
                password_hash TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        )
        connection.execute(
            text("""
            CREATE TABLE IF NOT EXISTS app_password_reset_tokens (
                reset_id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                user_id BIGINT NOT NULL REFERENCES app_users(user_id) ON DELETE CASCADE,
                token_hash TEXT NOT NULL UNIQUE,
                expires_at TIMESTAMPTZ NOT NULL,
                used_at TIMESTAMPTZ,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        )
        connection.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_password_history_user_created "
                "ON app_password_history(user_id, created_at DESC)"
            )
        )
        connection.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_password_reset_user_expires "
                "ON app_password_reset_tokens(user_id, expires_at DESC)"
            )
        )
        connection.execute(
            text("""
            INSERT INTO app_password_history(user_id,password_hash)
            SELECT u.user_id,u.password_hash FROM app_users u
            WHERE NOT EXISTS (SELECT 1 FROM app_password_history h WHERE h.user_id=u.user_id)
        """)
        )
        connection.execute(
            text("""
            CREATE TABLE IF NOT EXISTS app_roles (
                role_id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                role_code VARCHAR(30) NOT NULL UNIQUE,
                role_name VARCHAR(80) NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                permissions JSONB NOT NULL DEFAULT '{}'::jsonb,
                is_system BOOLEAN NOT NULL DEFAULT FALSE,
                is_active BOOLEAN NOT NULL DEFAULT TRUE,
                created_by VARCHAR(80),
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                CONSTRAINT app_roles_code_format CHECK (role_code ~ '^[A-Z][A-Z0-9_]{1,29}$')
            )
        """)
        )
        connection.execute(
            text("""
            INSERT INTO app_roles(role_code, role_name, description, is_system) VALUES
                ('SUPERADMIN','Superadmin','Highest system authority',TRUE),
                ('ADMIN','Administrator','Platform administration',TRUE),
                ('LOAN_OFFICER','Loan Officer','Loan origination and servicing',TRUE),
                ('ANALYST','Analyst','Portfolio reporting and analysis',TRUE),
                ('DEMO','Demo','Demonstration access',TRUE)
            ON CONFLICT (role_code) DO NOTHING
        """)
        )
        for code, (name, description, permissions) in loan_policy.BUSINESS_ROLES.items():
            connection.execute(
                text("""
                INSERT INTO app_roles(role_code, role_name, description, permissions, is_system)
                VALUES (:code, :name, :description, CAST(:permissions AS jsonb), TRUE)
                ON CONFLICT (role_code) DO NOTHING
            """),
                {"code": code, "name": name, "description": description, "permissions": json.dumps(permissions)},
            )
        connection.execute(
            text("""
            CREATE TABLE IF NOT EXISTS app_auth_audit (
                audit_id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                username VARCHAR(80) NOT NULL,
                event_type VARCHAR(40) NOT NULL,
                actor VARCHAR(80),
                detail JSONB NOT NULL DEFAULT '{}'::jsonb,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        )
        connection.execute(
            text("""
            CREATE TABLE IF NOT EXISTS app_privileged_approvals (
                approval_id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                action_type VARCHAR(40) NOT NULL,
                target_type VARCHAR(80) NOT NULL,
                target_id VARCHAR(100) NOT NULL,
                target_label VARCHAR(180),
                requested_by_user_id BIGINT NOT NULL,
                requested_by_username VARCHAR(80) NOT NULL,
                requested_by_role VARCHAR(30) NOT NULL,
                reason TEXT NOT NULL,
                proposed_change JSONB NOT NULL DEFAULT '{}'::jsonb,
                status VARCHAR(20) NOT NULL DEFAULT 'PENDING'
                    CHECK (status IN ('PENDING','APPROVING','APPROVED','REJECTED','FAILED')),
                reviewed_by_user_id BIGINT,
                reviewed_by_username VARCHAR(80),
                review_comment TEXT,
                requested_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                reviewed_at TIMESTAMPTZ,
                executed_at TIMESTAMPTZ
            )
        """)
        )
        connection.execute(
            text("""
            CREATE INDEX IF NOT EXISTS ix_privileged_approvals_status_requested
            ON app_privileged_approvals(status, requested_at DESC)
        """)
        )
        connection.execute(
            text("""
            CREATE TABLE IF NOT EXISTS app_activity_audit (
                activity_id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                user_id BIGINT,
                username VARCHAR(80),
                role VARCHAR(30),
                action VARCHAR(40) NOT NULL,
                resource VARCHAR(255) NOT NULL,
                activity_label VARCHAR(160),
                target_type VARCHAR(80),
                target_id VARCHAR(100),
                summary TEXT,
                http_status INTEGER,
                ip_address VARCHAR(64),
                user_agent TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        )
        connection.execute(
            text("""
            ALTER TABLE app_activity_audit
                ADD COLUMN IF NOT EXISTS activity_label VARCHAR(160),
                ADD COLUMN IF NOT EXISTS target_type VARCHAR(80),
                ADD COLUMN IF NOT EXISTS target_id VARCHAR(100),
                ADD COLUMN IF NOT EXISTS summary TEXT
        """)
        )
        connection.execute(
            text("""
            CREATE INDEX IF NOT EXISTS ix_app_activity_audit_created
            ON app_activity_audit (created_at DESC)
        """)
        )
        connection.execute(
            text("""
            CREATE INDEX IF NOT EXISTS ix_app_activity_audit_user_created
            ON app_activity_audit (user_id, created_at DESC)
        """)
        )
        connection.execute(
            text("""
            CREATE TABLE IF NOT EXISTS app_loan_workflow (
                event_id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                loan_id BIGINT NOT NULL,
                application_number VARCHAR(50) NOT NULL,
                event_type VARCHAR(20) NOT NULL CHECK (event_type IN
                    ('CREATED','FIRST_APPROVAL','STATUS_CHANGE','EDITED','DELETED')),
                old_status VARCHAR(20),
                new_status VARCHAR(20),
                reason_code VARCHAR(40),
                comment TEXT,
                loan_amount NUMERIC(15,2),
                actor_user_id BIGINT,
                actor_username VARCHAR(100) NOT NULL,
                actor_role VARCHAR(30),
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        )
        connection.execute(
            text("""
            CREATE INDEX IF NOT EXISTS ix_loan_workflow_loan ON app_loan_workflow(loan_id, event_id)
        """)
        )
        activity_alerts.ensure_schema(connection)
        # Evidence of who did what is append-only.
        connection.execute(
            text("""
            CREATE OR REPLACE FUNCTION app_block_audit_change() RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION 'Audit records are append-only (%)', TG_TABLE_NAME;
            END $$ LANGUAGE plpgsql
        """)
        )
        for table in ("app_loan_workflow", "app_auth_audit", "app_activity_audit"):
            connection.execute(
                text(f"""
                CREATE OR REPLACE TRIGGER {table}_append_only
                BEFORE UPDATE OR DELETE ON {table}
                FOR EACH ROW EXECUTE FUNCTION app_block_audit_change()
            """)
            )
        # Applications that pre-date the workflow table keep their history.
        connection.execute(
            text("""
            INSERT INTO app_loan_workflow(loan_id, application_number, event_type, old_status,
                new_status, loan_amount, actor_user_id, actor_username, actor_role, created_at)
            SELECT h.loan_id, l.application_number,
                   CASE WHEN h.old_status IS NULL THEN 'CREATED' ELSE 'STATUS_CHANGE' END,
                   h.old_status, h.new_status, l.loan_amount, u.user_id, h.changed_by, u.role, h.changed_at
            FROM loan_status_history h
            JOIN loan_applications l USING (loan_id)
            LEFT JOIN app_users u ON u.username = h.changed_by
            WHERE NOT EXISTS (SELECT 1 FROM app_loan_workflow w
                              WHERE w.loan_id = h.loan_id AND w.created_at >= l.created_at)
            ORDER BY h.status_event_id
        """)
        )
        existing = connection.execute(
            text("SELECT user_id FROM app_users WHERE username=:username"), {"username": BOOTSTRAP_USERNAME}
        ).fetchone()
        if not existing:
            bootstrap_hash = hash_password(BOOTSTRAP_PASSWORD)
            bootstrap_id = connection.execute(
                text("""
                INSERT INTO app_users(username,password_hash,role,is_active,password_changed_at)
                VALUES (:username,:password_hash,'SUPERADMIN',TRUE,NOW())
                RETURNING user_id
            """),
                {"username": BOOTSTRAP_USERNAME, "password_hash": bootstrap_hash},
            ).scalar_one()
            connection.execute(
                text("INSERT INTO app_password_history(user_id,password_hash) VALUES (:uid,:hash)"),
                {"uid": bootstrap_id, "hash": bootstrap_hash},
            )
            connection.execute(
                text("""
                INSERT INTO app_auth_audit(username,event_type,actor,detail)
                VALUES (:username,'BOOTSTRAP_CREATED',:username,'{"source":"environment"}'::jsonb)
            """),
                {"username": BOOTSTRAP_USERNAME},
            )


# True once customers.phone_digest exists (added by security/postgres.ps1). Until
# then customer fields are stored as before, so the portal works in both states.
customer_encryption = False


def prepare_customer_encryption():
    """Encrypt customer rows and stored change requests that are still plain text."""
    global customer_encryption
    with engine.begin() as connection:
        if not connection.execute(
            text("""
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = 'customers' AND column_name = 'phone_digest'
        """)
        ).first():
            logger.warning("Customer data is stored unencrypted: run security/postgres.ps1")
            return
        rows = (
            connection.execute(
                text("""
            SELECT customer_id, customer_name, phone FROM customers
            WHERE phone NOT LIKE 'enc:v1:%' OR customer_name NOT LIKE 'enc:v1:%' OR phone_digest IS NULL
            FOR UPDATE
        """)
            )
            .mappings()
            .all()
        )
        for row in rows:
            phone = pii.decrypt(row["phone"], "phone")
            connection.execute(
                text("""
                UPDATE customers SET customer_name = :name, phone = :phone, phone_digest = :digest
                WHERE customer_id = :id
            """),
                {
                    "id": row["customer_id"],
                    "name": pii.encrypt(pii.decrypt(row["customer_name"], "customer_name"), "customer_name"),
                    "phone": pii.encrypt(phone, "phone"),
                    "digest": pii.phone_digest(phone),
                },
            )
        requests = (
            connection.execute(
                text("""
            SELECT approval_id, proposed_change FROM app_privileged_approvals
            WHERE action_type = 'LOAN_EDIT'
              AND (proposed_change->>'phone' NOT LIKE 'enc:v1:%'
                   OR proposed_change->>'customer_name' NOT LIKE 'enc:v1:%')
        """)
            )
            .mappings()
            .all()
        )
        for item in requests:
            change = (
                item["proposed_change"]
                if isinstance(item["proposed_change"], dict)
                else json.loads(item["proposed_change"])
            )
            connection.execute(
                text("UPDATE app_privileged_approvals SET proposed_change = CAST(:c AS jsonb) WHERE approval_id = :id"),
                {"id": item["approval_id"], "c": json.dumps(pii.seal(change), default=str)},
            )
        if rows or requests:
            logger.info("Encrypted %s customers and %s change requests", len(rows), len(requests))
    customer_encryption = True


@app.on_event("startup")
def initialize_identity_store():
    ensure_identity_store()
    prepare_customer_encryption()


def current_user(credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme)):
    if credentials is None:
        raise HTTPException(status_code=401, detail="Authentication required", headers={"WWW-Authenticate": "Bearer"})
    try:
        claims = jwt.decode(credentials.credentials, JWT_SECRET_KEY, algorithms=[JWT_ALGORITHM])
        uid = int(claims.get("sub"))
        issued_at = int(claims.get("iat"))
        with engine.connect() as connection:
            row = (
                connection.execute(
                    text("""
                SELECT user_id, username, role, is_active, must_change_password, password_changed_at
                FROM app_users WHERE user_id=:uid
            """),
                    {"uid": uid},
                )
                .mappings()
                .first()
            )
        if not row or not row["is_active"]:
            raise HTTPException(status_code=401, detail="Account unavailable")
        # A password change or reset invalidates every token issued before it.
        if row["password_changed_at"] and issued_at < int(row["password_changed_at"].timestamp()):
            raise HTTPException(
                status_code=401,
                detail="Session ended because the password was changed",
                headers={"WWW-Authenticate": "Bearer"},
            )
        permissions = {}
        if row["role"] not in VALID_ROLES:
            permissions = role_permissions(row["role"])
            if permissions is None:
                raise HTTPException(status_code=401, detail="Account role is unavailable")
        return {
            "user_id": row["user_id"],
            "username": row["username"],
            "role": row["role"],
            "is_superadmin": row["role"] == "SUPERADMIN",
            "permissions": permissions,
            "auth_time": int(claims.get("auth_time") or issued_at),
            "must_change_password": bool(
                row["must_change_password"]
                or not row["password_changed_at"]
                or row["password_changed_at"] <= datetime.now(UTC) - timedelta(days=PASSWORD_MAX_AGE_DAYS)
            ),
        }
    except (JWTError, TypeError, ValueError):
        raise HTTPException(
            status_code=401, detail="Invalid or expired access token", headers={"WWW-Authenticate": "Bearer"}
        ) from None


def create_access_token(user_id: int, auth_time: int | None = None) -> str:
    now = datetime.now(UTC)
    return jwt.encode(
        {
            "sub": str(user_id),
            "iat": now,
            "exp": now + timedelta(minutes=ACCESS_TOKEN_MINUTES),
            "auth_time": auth_time or int(now.timestamp()),
        },
        JWT_SECRET_KEY,
        algorithm=JWT_ALGORITHM,
    )


def role_permissions(role: str):
    """Permissions of an active custom role; None when it is missing or inactive."""
    if role in SYSTEM_ROLES:
        return {}
    with engine.connect() as connection:
        row = connection.execute(
            text("SELECT permissions FROM app_roles WHERE role_code=:role AND is_active=TRUE"), {"role": role}
        ).first()
    return (row[0] or {}) if row else None


def has_permission(user, permission) -> bool:
    """Check a custom role's (feature, action) grant, e.g. ("loans", "view")."""
    if permission is None:
        return False
    if isinstance(permission, list):
        return any(has_permission(user, item) for item in permission)
    feature, action = permission
    actions = (user.get("permissions") or {}).get(feature)
    return isinstance(actions, list) and action in actions


def ensure_assignable_role(connection, role: str, actor):
    """Accept built-in roles and active custom roles only."""
    if role == "SUPERADMIN" and actor["role"] != "SUPERADMIN":
        raise HTTPException(status_code=403, detail="Only Superadmin can assign the SUPERADMIN role")
    if role in SYSTEM_ROLES:
        return
    if not connection.execute(
        text("SELECT 1 FROM app_roles WHERE role_code=:role AND is_active=TRUE"), {"role": role}
    ).first():
        raise HTTPException(status_code=400, detail="Selected role does not exist or is inactive")


def require_roles(*roles, permission=None):
    """Allow the listed built-in roles, or a custom role holding `permission`.

    Endpoints without a `permission` (administration, ETL) are never reachable
    by custom roles.
    """

    def checker(user=Depends(current_user)):
        if user.get("must_change_password"):
            raise HTTPException(status_code=403, detail="Password change required before accessing the portal")
        if user["role"] != "SUPERADMIN" and user["role"] not in roles and not has_permission(user, permission):
            raise HTTPException(status_code=403, detail="Insufficient permissions")
        return user

    return checker


@app.get("/api/admin/roles")
def list_roles(actor=Depends(require_roles("ADMIN"))):
    with engine.connect() as connection:
        rows = (
            connection.execute(
                text("""
            SELECT role_id, role_code, role_name, description, permissions,
                   is_system, is_active, created_by, created_at, updated_at
            FROM app_roles ORDER BY is_system DESC, role_name
        """)
            )
            .mappings()
            .all()
        )
    catalogue = {row["role_code"]: dict(row) for row in rows}
    builtins = [
        ("SUPERADMIN", "Superadmin", "Highest system authority"),
        ("ADMIN", "Administrator", "Platform administration"),
        ("LOAN_OFFICER", "Loan Officer", "Loan origination and servicing"),
        ("ANALYST", "Analyst", "Portfolio reporting and analysis"),
        ("DEMO", "Demo", "Demonstration access"),
    ]
    for code, name, description in builtins:
        catalogue.setdefault(
            code,
            {
                "role_id": None,
                "role_code": code,
                "role_name": name,
                "description": description,
                "permissions": {},
                "is_system": True,
                "is_active": True,
                "created_by": None,
                "created_at": None,
                "updated_at": None,
            },
        )
    return list(catalogue.values())


@app.post("/api/admin/roles", status_code=201)
def create_custom_role(payload: RoleCreate, actor=Depends(require_roles("SUPERADMIN"))):
    code = payload.role_code.strip().upper()
    if code in SYSTEM_ROLES:
        raise HTTPException(status_code=409, detail="System role codes are reserved")
    with engine.begin() as connection:
        try:
            row = (
                connection.execute(
                    text("""
                INSERT INTO app_roles(role_code, role_name, description, permissions,
                                      is_system, created_by)
                VALUES (:code, :name, :description, CAST(:permissions AS jsonb),
                        FALSE, :actor)
                RETURNING role_id, role_code, role_name, description, permissions,
                          is_system, is_active, created_by, created_at, updated_at
            """),
                    {
                        "code": code,
                        "name": payload.role_name.strip(),
                        "description": payload.description.strip(),
                        "permissions": json.dumps(payload.permissions),
                        "actor": actor["username"],
                    },
                )
                .mappings()
                .one()
            )
        except IntegrityError:
            raise HTTPException(status_code=409, detail="Role code already exists") from None
    return dict(row)


@app.patch("/api/admin/roles/{role_id}")
def update_custom_role(role_id: int, payload: RoleUpdate, actor=Depends(require_roles("SUPERADMIN"))):
    changes = payload.model_dump(exclude_unset=True, exclude_none=True)
    if not changes:
        raise HTTPException(status_code=400, detail="No role changes supplied")
    with engine.begin() as connection:
        role = (
            connection.execute(
                text("""
            SELECT role_code, is_system FROM app_roles
            WHERE role_id=:id FOR UPDATE
        """),
                {"id": role_id},
            )
            .mappings()
            .first()
        )
        if not role:
            raise HTTPException(status_code=404, detail="Custom role not found")
        if role["is_system"] or role["role_code"] in SYSTEM_ROLES:
            raise HTTPException(status_code=403, detail="System roles cannot be modified")
        assignments, params = [], {"id": role_id}
        for key, value in changes.items():
            if key == "permissions":
                assignments.append("permissions=CAST(:permissions AS jsonb)")
                params["permissions"] = json.dumps(value)
            else:
                assignments.append(f"{key}=:{key}")
                params[key] = value.strip() if isinstance(value, str) else value
        assignments.append("updated_at=NOW()")
        row = (
            connection.execute(
                text(
                    "UPDATE app_roles SET "
                    + ", ".join(assignments)
                    + " WHERE role_id=:id RETURNING role_id, role_code, role_name, description, permissions,"
                    + " is_system, is_active, updated_at"
                ),
                params,
            )
            .mappings()
            .one()
        )
    return dict(row)


@app.delete("/api/admin/roles/{role_id}")
def delete_custom_role(role_id: int, actor=Depends(require_roles("SUPERADMIN"))):
    with engine.begin() as connection:
        role = (
            connection.execute(
                text("""
            SELECT role_code, is_system FROM app_roles
            WHERE role_id=:id FOR UPDATE
        """),
                {"id": role_id},
            )
            .mappings()
            .first()
        )
        if not role:
            raise HTTPException(status_code=404, detail="Custom role not found")
        if role["is_system"] or role["role_code"] in SYSTEM_ROLES:
            raise HTTPException(status_code=403, detail="System roles cannot be deleted")
        assigned = connection.execute(
            text("SELECT count(*) FROM app_users WHERE role=:code"), {"code": role["role_code"]}
        ).scalar_one()
        if assigned:
            raise HTTPException(status_code=409, detail="This role is assigned to users; reassign them before deletion")
        connection.execute(text("DELETE FROM app_roles WHERE role_id=:id"), {"id": role_id})
    return {"message": "Custom role deleted", "role_code": role["role_code"]}


@app.post("/api/auth/login")
def login(payload: LoginRequest):
    username = payload.username.strip().lower()
    locked = False
    valid = False
    row = None
    now = datetime.now(UTC)
    with engine.begin() as connection:
        row = (
            connection.execute(
                text("""
            SELECT user_id, username, password_hash, role, is_active, must_change_password,
                   password_changed_at, failed_login_attempts, locked_until, last_login_at
            FROM app_users WHERE username=:username FOR UPDATE
        """),
                {"username": username},
            )
            .mappings()
            .first()
        )
        if row and row["locked_until"] and row["locked_until"] > now:
            locked = True
            connection.execute(
                text("""
                INSERT INTO app_auth_audit(username,event_type,detail)
                VALUES (:username,'LOGIN_BLOCKED','{"reason":"account_locked"}'::jsonb)
            """),
                {"username": username},
            )
        else:
            # Verify against a dummy hash for unknown users so timing does not reveal them.
            password_ok = verify_password(payload.password, row["password_hash"] if row else DUMMY_PASSWORD_HASH)
            valid = bool(row and row["is_active"] and password_ok)
            if not valid:
                if row:
                    # An expired lock starts a fresh attempt window.
                    previous = 0 if row["locked_until"] else int(row["failed_login_attempts"] or 0)
                    attempts = previous + 1
                    locked = attempts >= LOGIN_MAX_ATTEMPTS
                    connection.execute(
                        text("""
                        UPDATE app_users SET failed_login_attempts=:attempts, locked_until=:locked
                        WHERE user_id=:uid
                    """),
                        {
                            "attempts": attempts,
                            "locked": now + timedelta(minutes=LOGIN_LOCK_MINUTES) if locked else None,
                            "uid": row["user_id"],
                        },
                    )
                connection.execute(
                    text("""
                    INSERT INTO app_auth_audit(username,event_type,detail)
                    VALUES (:username,'LOGIN_FAILED','{"reason":"invalid_credentials"}'::jsonb)
                """),
                    {"username": username[:80] or "unknown"},
                )
            else:
                connection.execute(
                    text("""
                    UPDATE app_users SET last_login_at=NOW(), failed_login_attempts=0,
                        locked_until=NULL WHERE user_id=:uid
                """),
                    {"uid": row["user_id"]},
                )
                connection.execute(
                    text("""
                    INSERT INTO app_auth_audit(username,event_type,actor)
                    VALUES (:username,'LOGIN_SUCCESS',:username)
                """),
                    {"username": username},
                )
    if locked:
        raise HTTPException(
            status_code=423,
            detail="Account locked after 3 invalid attempts. "
            "Try again after 60 minutes, or ask a Superadmin to unlock it.",
        )
    if not valid:
        raise HTTPException(status_code=401, detail="Invalid username or password")
    expired = not row["password_changed_at"] or row["password_changed_at"] <= now - timedelta(
        days=PASSWORD_MAX_AGE_DAYS
    )
    if expired:
        with engine.begin() as connection:
            connection.execute(
                text("UPDATE app_users SET must_change_password=TRUE WHERE user_id=:uid"), {"uid": row["user_id"]}
            )
    token = create_access_token(row["user_id"])
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": ACCESS_TOKEN_MINUTES * 60,
        "user": {
            "user_id": row["user_id"],
            "username": row["username"],
            "role": row["role"],
            "permissions": role_permissions(row["role"]) or {},
            "is_superadmin": row["role"] == "SUPERADMIN",
            "must_change_password": bool(row["must_change_password"] or expired),
            "password_expired": bool(expired),
            "last_login_at": row["last_login_at"],
        },
    }


@app.post("/api/auth/password-reset/request")
def request_password_reset(payload: PasswordResetRequest, background: BackgroundTasks):
    username = payload.username.strip().lower()
    raw_token = secrets.token_urlsafe(40)
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
    with engine.begin() as connection:
        row = (
            connection.execute(
                text("""
            SELECT user_id, username, email, is_active FROM app_users
            WHERE username=:username
        """),
                {"username": username},
            )
            .mappings()
            .first()
        )
        # Always return the same response to avoid account enumeration.
        if row and row["is_active"] and row["email"]:
            connection.execute(
                text("""
                UPDATE app_password_reset_tokens SET used_at=NOW()
                WHERE user_id=:uid AND used_at IS NULL
            """),
                {"uid": row["user_id"]},
            )
            connection.execute(
                text("""
                INSERT INTO app_password_reset_tokens(user_id,token_hash,expires_at)
                VALUES (:uid,:hash,:expires)
            """),
                {
                    "uid": row["user_id"],
                    "hash": token_hash,
                    "expires": datetime.now(UTC) + timedelta(minutes=RESET_TOKEN_MINUTES),
                },
            )
            connection.execute(
                text("""
                INSERT INTO app_auth_audit(username,event_type,detail)
                VALUES (:username,'PASSWORD_RESET_REQUESTED','{"channel":"email"}'::jsonb)
            """),
                {"username": username},
            )
    if row and row["is_active"] and row["email"]:
        # Sent after the response so delivery time does not reveal valid accounts.
        background.add_task(deliver_password_reset_email, row["email"], row["username"], raw_token)
    return {
        "message": "If the account is active and has a registered email address, "
        "password reset instructions will be sent."
    }


@app.post("/api/auth/password-reset/complete")
def complete_password_reset(payload: PasswordResetComplete):
    validate_new_password(payload.new_password)
    token_hash = hashlib.sha256(payload.token.encode()).hexdigest()
    with engine.begin() as connection:
        token_row = (
            connection.execute(
                text("""
            SELECT t.reset_id,t.user_id,u.username,u.password_hash
            FROM app_password_reset_tokens t
            JOIN app_users u ON u.user_id=t.user_id
            WHERE t.token_hash=:hash AND t.used_at IS NULL AND t.expires_at>NOW()
              AND u.is_active=TRUE FOR UPDATE OF t,u
        """),
                {"hash": token_hash},
            )
            .mappings()
            .first()
        )
        if not token_row:
            raise HTTPException(status_code=400, detail="This reset link is invalid or has expired. Request a new one.")
        enforce_password_history(connection, token_row["user_id"], payload.new_password, token_row["password_hash"])
        new_hash = hash_password(payload.new_password)
        connection.execute(
            text("""
            INSERT INTO app_password_history(user_id,password_hash)
            VALUES (:uid,:hash)
        """),
            {"uid": token_row["user_id"], "hash": token_row["password_hash"]},
        )
        prune_password_history(connection, token_row["user_id"])
        connection.execute(
            text("""
            UPDATE app_users SET password_hash=:hash,password_changed_at=NOW(),
                must_change_password=FALSE,failed_login_attempts=0,locked_until=NULL,updated_at=NOW()
            WHERE user_id=:uid
        """),
            {"hash": new_hash, "uid": token_row["user_id"]},
        )
        connection.execute(
            text("UPDATE app_password_reset_tokens SET used_at=NOW() WHERE reset_id=:id"), {"id": token_row["reset_id"]}
        )
        connection.execute(
            text("""
            INSERT INTO app_auth_audit(username,event_type,actor,detail)
            VALUES (:username,'PASSWORD_RESET_COMPLETED',:username,'{"channel":"email"}'::jsonb)
        """),
            {"username": token_row["username"]},
        )
    return {"message": "Password reset successfully. You can now sign in."}


@app.get("/api/auth/me")
def who_am_i(user=Depends(current_user)):
    return user


@app.post("/api/auth/change-password")
def change_password(payload: PasswordChange, user=Depends(current_user)):
    validate_new_password(payload.new_password)
    if payload.current_password == payload.new_password:
        raise HTTPException(status_code=400, detail="New password must be different from the current password")

    with engine.begin() as connection:
        target = (
            connection.execute(
                text("""
            SELECT password_hash, must_change_password
            FROM app_users WHERE user_id=:uid FOR UPDATE
        """),
                {"uid": user["user_id"]},
            )
            .mappings()
            .first()
        )

        if not target or not verify_password(payload.current_password, target["password_hash"]):
            raise HTTPException(status_code=400, detail="Current password is incorrect")

        enforce_password_history(connection, user["user_id"], payload.new_password, target["password_hash"])
        connection.execute(
            text("""
            INSERT INTO app_password_history(user_id,password_hash)
            VALUES (:uid,:hash)
        """),
            {"uid": user["user_id"], "hash": target["password_hash"]},
        )
        prune_password_history(connection, user["user_id"])
        connection.execute(
            text("""
            UPDATE app_users
            SET password_hash=:password_hash,password_changed_at=NOW(),
                must_change_password=FALSE,updated_at=NOW()
            WHERE user_id=:uid
        """),
            {"password_hash": hash_password(payload.new_password), "uid": user["user_id"]},
        )

        connection.execute(
            text("""
            INSERT INTO app_auth_audit(username,event_type,actor,detail)
            VALUES (:username,'PASSWORD_CHANGED',:actor,CAST(:detail AS jsonb))
        """),
            {
                "username": user["username"],
                "actor": user["username"],
                "detail": json.dumps({"first_login": bool(target["must_change_password"])}),
            },
        )

    return {
        "message": "Password changed successfully",
        # Earlier tokens are now invalid, so hand the client a replacement.
        "access_token": create_access_token(user["user_id"]),
        "token_type": "bearer",
        "expires_in": ACCESS_TOKEN_MINUTES * 60,
        "user": {
            "user_id": user["user_id"],
            "username": user["username"],
            "role": user["role"],
            "must_change_password": False,
        },
    }


@app.post("/api/auth/refresh")
def refresh_session(user=Depends(current_user)):
    """Extend an active session up to the absolute limit."""
    age = datetime.now(UTC).timestamp() - user["auth_time"]
    if age > SESSION_MAX_HOURS * 3600:
        raise HTTPException(status_code=401, detail="Maximum session length reached. Sign in again.")
    return {
        "access_token": create_access_token(user["user_id"], user["auth_time"]),
        "token_type": "bearer",
        "expires_in": ACCESS_TOKEN_MINUTES * 60,
    }


@app.post("/api/auth/logout")
def logout(user=Depends(current_user)):
    # Stateless access token expires naturally; client must discard it.
    with engine.begin() as connection:
        connection.execute(
            text("""
            INSERT INTO app_auth_audit(username,event_type,actor)
            VALUES (:username,'LOGOUT',:username)
        """),
            {"username": user["username"]},
        )
    return {"message": "Signed out. Discard the access token in the client."}


@app.get("/api/admin/users")
def list_users(user=Depends(require_roles("ADMIN"))):
    with engine.connect() as connection:
        rows = (
            connection.execute(
                text("""
            SELECT user_id, username, email, role, is_active, must_change_password,
                   locked_until, created_at, updated_at, last_login_at
            FROM app_users ORDER BY user_id
        """)
            )
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]


@app.post("/api/admin/users", status_code=201)
def create_user(payload: UserCreate, actor=Depends(require_roles("ADMIN"))):
    validate_new_password(payload.password)
    username = payload.username.strip().lower()
    try:
        with engine.begin() as connection:
            ensure_assignable_role(connection, payload.role, actor)
            initial_hash = hash_password(payload.password)
            result = (
                connection.execute(
                    text("""
                INSERT INTO app_users(username,email,password_hash,role,must_change_password,password_changed_at)
                VALUES (:username,:email,:password_hash,:role,TRUE,NOW())
                RETURNING user_id,username,email,role,is_active,must_change_password,created_at
            """),
                    {
                        "username": username,
                        "email": payload.email.strip().lower(),
                        "password_hash": initial_hash,
                        "role": payload.role,
                    },
                )
                .mappings()
                .one()
            )
            connection.execute(
                text("""
                INSERT INTO app_password_history(user_id,password_hash)
                VALUES (:uid,:hash)
            """),
                {"uid": result["user_id"], "hash": initial_hash},
            )
            connection.execute(
                text("""
                INSERT INTO app_auth_audit(username,event_type,actor,detail)
                VALUES (:username,'USER_CREATED',:actor,CAST(:detail AS jsonb))
            """),
                {"username": username, "actor": actor["username"], "detail": json.dumps({"role": payload.role})},
            )
        return dict(result)
    except HTTPException:
        raise
    except IntegrityError:
        raise HTTPException(status_code=409, detail="Username already exists") from None
    except Exception:
        logger.exception("User creation failed")
        raise HTTPException(status_code=500, detail="Unable to create user") from None


def _apply_update_user(user_id: int, payload: UserUpdate, actor):
    if all(
        value is None for value in (payload.username, payload.email, payload.role, payload.is_active, payload.password)
    ):
        raise HTTPException(status_code=400, detail="At least one field must be supplied")
    with engine.begin() as connection:
        target = (
            connection.execute(
                text("""
            SELECT user_id, username, role, is_active, password_hash FROM app_users WHERE user_id=:uid FOR UPDATE
        """),
                {"uid": user_id},
            )
            .mappings()
            .first()
        )
        if not target:
            raise HTTPException(status_code=404, detail="User not found")
        if target["role"] == "SUPERADMIN":
            raise HTTPException(
                status_code=403, detail="Superadmin accounts cannot be edited through standard user management"
            )
        if payload.role is not None:
            ensure_assignable_role(connection, payload.role, actor)
        new_role = payload.role or target["role"]
        new_active = target["is_active"] if payload.is_active is None else payload.is_active
        if target["role"] == "ADMIN" and target["is_active"] and (new_role != "ADMIN" or not new_active):
            admins = connection.execute(
                text("""
                SELECT count(*) FROM app_users WHERE role='ADMIN' AND is_active=TRUE
            """)
            ).scalar_one()
            if admins <= 1:
                raise HTTPException(status_code=400, detail="Cannot deactivate or demote the last active administrator")
        # Sign-in lowercases the username, so it must be stored in lowercase.
        new_username = payload.username.strip().lower() if payload.username is not None else target["username"]
        if payload.username is not None and len(new_username) < 3:
            raise HTTPException(status_code=400, detail="Username must contain at least 3 characters")
        if payload.username is not None and new_username.lower() != target["username"].lower():
            duplicate = connection.execute(
                text("""
                SELECT 1 FROM app_users
                WHERE lower(username) = lower(:username) AND user_id <> :uid
            """),
                {"username": new_username, "uid": user_id},
            ).first()
            if duplicate:
                raise HTTPException(status_code=409, detail="That username is already in use")

        if payload.password:
            validate_new_password(payload.password)
        password_hash = hash_password(payload.password) if payload.password else None
        if password_hash:
            enforce_password_history(connection, user_id, payload.password, target["password_hash"])
            connection.execute(
                text("INSERT INTO app_password_history(user_id,password_hash) VALUES (:uid,:hash)"),
                {"uid": user_id, "hash": target["password_hash"]},
            )
        connection.execute(
            text("""
            UPDATE app_users SET username=:username,
                email=COALESCE(CAST(:email AS TEXT),email),
                role=:role,is_active=:active,
                password_hash=COALESCE(CAST(:password_hash AS TEXT),password_hash),
                must_change_password=CASE WHEN CAST(:password_hash AS TEXT) IS NOT NULL
                    THEN TRUE ELSE must_change_password END,
                password_changed_at=CASE WHEN CAST(:password_hash AS TEXT) IS NOT NULL
                    THEN NOW() ELSE password_changed_at END,
                failed_login_attempts=CASE WHEN CAST(:password_hash AS TEXT) IS NOT NULL
                    THEN 0 ELSE failed_login_attempts END,
                locked_until=CASE WHEN CAST(:password_hash AS TEXT) IS NOT NULL THEN NULL ELSE locked_until END,
                updated_at=NOW()
            WHERE user_id=:uid
        """),
            {
                "username": new_username,
                "role": new_role,
                "active": new_active,
                "email": payload.email.strip().lower() if payload.email else None,
                "password_hash": password_hash,
                "uid": user_id,
            },
        )
        connection.execute(
            text("""
            INSERT INTO app_auth_audit(username,event_type,actor,detail)
            VALUES (:username,'USER_UPDATED',:actor,CAST(:detail AS jsonb))
        """),
            {
                "username": new_username,
                "actor": actor["username"],
                "detail": json.dumps(
                    {
                        "previous_username": target["username"],
                        "username": new_username,
                        "role": new_role,
                        "is_active": new_active,
                        "email_changed": bool(payload.email),
                        "password_changed": bool(payload.password),
                    }
                ),
            },
        )
    return {
        "user_id": user_id,
        "username": new_username,
        "role": new_role,
        "is_active": new_active,
        "must_change_password": bool(payload.password),
    }


def _apply_delete_user(user_id: int, actor):
    """
    Permanently delete a user account. Authentication audit history is retained.
    """
    if int(actor["user_id"]) == int(user_id):
        raise HTTPException(status_code=400, detail="You cannot delete your own account")

    with engine.begin() as connection:
        target = (
            connection.execute(
                text("""
            SELECT user_id, username, role, is_active
            FROM app_users
            WHERE user_id = :uid
            FOR UPDATE
        """),
                {"uid": user_id},
            )
            .mappings()
            .first()
        )

        if not target:
            raise HTTPException(status_code=404, detail="User not found")
        if target["role"] == "SUPERADMIN":
            raise HTTPException(status_code=403, detail="Superadmin accounts cannot be deleted")

        if target["role"] == "ADMIN" and target["is_active"]:
            admins = connection.execute(
                text("""
                SELECT count(*)
                FROM app_users
                WHERE role = 'ADMIN' AND is_active = TRUE
            """)
            ).scalar_one()
            if admins <= 1:
                raise HTTPException(status_code=400, detail="Cannot delete the last active administrator")

        # Preserve the audit record before removing the account.
        connection.execute(
            text("""
            INSERT INTO app_auth_audit(username, event_type, actor, detail)
            VALUES (:username, 'USER_DELETED', :actor, CAST(:detail AS jsonb))
        """),
            {
                "username": target["username"],
                "actor": actor["username"],
                "detail": json.dumps(
                    {"deleted_user_id": user_id, "role": target["role"], "was_active": bool(target["is_active"])}
                ),
            },
        )

        connection.execute(
            text("""
            DELETE FROM app_users WHERE user_id = :uid
        """),
            {"uid": user_id},
        )

    return {"message": "User account deleted", "user_id": user_id, "username": target["username"]}


@app.get("/api/admin/auth-audit")
def auth_audit(limit: int = 100, actor=Depends(require_roles("ADMIN"))):
    limit = max(1, min(limit, 500))
    with engine.connect() as connection:
        rows = (
            connection.execute(
                text("""
            SELECT audit_id,username,event_type,actor,detail,created_at
            FROM app_auth_audit ORDER BY created_at DESC LIMIT :limit
        """),
                {"limit": limit},
            )
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]


@app.get("/api/admin/activity-audit")
def activity_audit(limit: int = 500, actor=Depends(require_roles("ADMIN"))):
    limit = max(1, min(limit, 2000))
    with engine.connect() as connection:
        rows = (
            connection.execute(
                text("""
            SELECT activity_id, user_id, username, role, action, resource,
                   activity_label, target_type, target_id, summary,
                   http_status, ip_address, user_agent, created_at
            FROM app_activity_audit
            ORDER BY created_at DESC, activity_id DESC
            LIMIT :limit
        """),
                {"limit": limit},
            )
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]


@app.get("/api/admin/alerts")
def admin_alerts(views: bool = False, actor=Depends(require_roles("ADMIN"))):
    with engine.begin() as connection:
        return activity_alerts.list_alerts(connection, actor, views)


@app.post("/api/admin/alerts/read")
def admin_alerts_read(payload: AlertsRead, actor=Depends(require_roles("ADMIN"))):
    with engine.begin() as connection:
        activity_alerts.mark_read(connection, actor, payload.activity_id, payload.audit_id)
    return {"message": "Alerts marked as read"}


# ============================================================
# HELPER FUNCTIONS
# ============================================================


def rowdict(row):
    return dict(row._mapping)


def ch_client():
    import clickhouse_connect

    return clickhouse_connect.get_client(
        host=os.getenv("CLICKHOUSE_HOST", "clickhouse"),
        port=int(os.getenv("CLICKHOUSE_PORT", "8123")),
        username=os.getenv("CLICKHOUSE_USER", "loan_user"),
        password=os.environ["CLICKHOUSE_PASSWORD"],
        database=os.getenv("CLICKHOUSE_DATABASE", "loan_dw"),
        **cdc_monitor.clickhouse_tls(),
    )


_warehouse_schema_ready = False


def ensure_warehouse_schema(client):
    """Add columns introduced after the warehouse was first initialized."""
    global _warehouse_schema_ready
    if not _warehouse_schema_ready:
        client.command("""
            ALTER TABLE loan_dw.fact_loan_application
            ADD COLUMN IF NOT EXISTS is_deleted UInt8 DEFAULT 0
        """)
        _warehouse_schema_ready = True


# ============================================================
# HOME PAGE
# ============================================================


@app.get("/", response_class=HTMLResponse)
def home():
    return Path("static/index.html").read_text(encoding="utf-8")


# ============================================================
# HEALTH CHECK
# ============================================================


@app.get("/health")
def health():
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))

        return {"status": "ok", "database": "postgresql"}

    except Exception:
        logger.exception("Health check failed")
        raise HTTPException(status_code=503, detail="Database unavailable") from None


# ============================================================

# ============================================================
# MAKER-CHECKER: PRIVILEGED ACTION APPROVAL WORKFLOW
# ============================================================


class ApprovalReview(BaseModel):
    decision: str = Field(pattern=r"^(APPROVE|REJECT)$")
    comment: str = Field(default="", max_length=1000)


def _queue_privileged_action(action_type, target_type, target_id, target_label, proposed_change, reason, actor):
    if not reason or len(reason.strip()) < 8:
        raise HTTPException(status_code=400, detail="Provide a reason of at least 8 characters")
    if action_type == "USER_EDIT" and proposed_change.get("password"):
        raise HTTPException(status_code=400, detail="Use the dedicated password-reset workflow.")
    with engine.begin() as connection:
        # Serialize submissions so the same change cannot be queued twice.
        connection.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": f"approval:{action_type}:{target_id}"}
        )
        if connection.execute(
            text("""
            SELECT 1 FROM app_privileged_approvals
            WHERE action_type=:action_type AND target_id=:target_id
              AND status IN ('PENDING','APPROVING')
        """),
            {"action_type": action_type, "target_id": str(target_id)},
        ).first():
            raise HTTPException(status_code=409, detail="A request for this change is already awaiting approval")
        row = (
            connection.execute(
                text("""
            INSERT INTO app_privileged_approvals
                (action_type,target_type,target_id,target_label,
                 requested_by_user_id,requested_by_username,requested_by_role,
                 reason,proposed_change)
            VALUES (:action_type,:target_type,:target_id,:target_label,
                    :uid,:username,:role,:reason,CAST(:change AS jsonb))
            RETURNING approval_id,status,requested_at
        """),
                {
                    "action_type": action_type,
                    "target_type": target_type,
                    "target_id": str(target_id),
                    "target_label": str(target_label)[:180],
                    "uid": actor["user_id"],
                    "username": actor["username"],
                    "role": actor["role"],
                    "reason": reason.strip(),
                    "change": json.dumps(proposed_change, default=str),
                },
            )
            .mappings()
            .one()
        )
    return {
        "message": "Submitted for independent approval. No changes have been applied.",
        "approval_id": row["approval_id"],
        "status": row["status"],
        "requested_at": row["requested_at"],
    }


@app.get("/api/admin/privileged-approvals")
def list_privileged_approvals(status: str = "PENDING", limit: int = 200, actor=Depends(require_roles("ADMIN"))):
    status = status.strip().upper()
    if status not in {"ALL", "PENDING", "APPROVING", "APPROVED", "REJECTED", "FAILED"}:
        raise HTTPException(status_code=400, detail="Invalid approval status")
    limit = max(1, min(limit, 500))
    clause = "" if status == "ALL" else "WHERE status=:status"
    params = {"limit": limit}
    if status != "ALL":
        params["status"] = status
    with engine.connect() as connection:
        rows = (
            connection.execute(
                text(f"""
            SELECT approval_id,action_type,target_type,target_id,target_label,
                   requested_by_user_id,requested_by_username,requested_by_role,
                   reason,proposed_change,status,reviewed_by_username,
                   review_comment,requested_at,reviewed_at,executed_at
            FROM app_privileged_approvals {clause}
            ORDER BY requested_at DESC LIMIT :limit
        """),
                params,
            )
            .mappings()
            .all()
        )
    items = []
    for row in rows:
        item = dict(row)
        # Credential hashes never leave the server.
        if "password_hash" in (item["proposed_change"] or {}):
            item["proposed_change"] = {"password": "[hidden]"}
        elif isinstance(item["proposed_change"], dict):
            item["proposed_change"] = pii.reveal(dict(item["proposed_change"]))
        items.append(item)
    add_current_values(items)
    return items


def add_current_values(items):
    """Attach today's values to pending edits so reviewers see before and after."""
    queries = {
        "LOAN_EDIT": """
            SELECT l.loan_id AS id, c.customer_name, c.phone, c.city, p.product_code, l.loan_amount
            FROM loan_applications l JOIN customers c USING (customer_id)
            JOIN loan_products p USING (product_id) WHERE l.loan_id = ANY(:ids)""",
        "USER_EDIT": "SELECT user_id AS id, username, email, role, is_active FROM app_users WHERE user_id = ANY(:ids)",
    }
    with engine.connect() as connection:
        for action, query in queries.items():
            pending = [i for i in items if i["action_type"] == action and i["status"] == "PENDING"]
            if not pending:
                continue
            rows = connection.execute(text(query), {"ids": [int(i["target_id"]) for i in pending]}).mappings()
            current = {row["id"]: pii.reveal(dict(row)) for row in rows}
            for item in pending:
                item["current_values"] = current.get(int(item["target_id"]))


@app.post("/api/admin/privileged-approvals/{approval_id}/review")
def review_privileged_approval(approval_id: int, payload: ApprovalReview, actor=Depends(require_roles("ADMIN"))):
    with engine.begin() as connection:
        request_row = (
            connection.execute(
                text("""
            SELECT * FROM app_privileged_approvals
            WHERE approval_id=:id FOR UPDATE
        """),
                {"id": approval_id},
            )
            .mappings()
            .first()
        )
        if not request_row:
            raise HTTPException(status_code=404, detail="Approval request not found")
        if request_row["status"] != "PENDING":
            raise HTTPException(status_code=409, detail="This request has already been reviewed or claimed")
        if int(request_row["requested_by_user_id"]) == int(actor["user_id"]):
            raise HTTPException(status_code=403, detail="You cannot review your own request")
        if payload.decision == "REJECT":
            if len(payload.comment.strip()) < 5:
                raise HTTPException(status_code=400, detail="Explain the rejection (at least 5 characters)")
            connection.execute(
                text("""
                UPDATE app_privileged_approvals
                SET status='REJECTED', proposed_change=proposed_change - 'password_hash',
                    reviewed_by_user_id=:uid, reviewed_by_username=:username,
                    review_comment=:comment,reviewed_at=NOW()
                WHERE approval_id=:id
            """),
                {
                    "uid": actor["user_id"],
                    "username": actor["username"],
                    "comment": payload.comment.strip(),
                    "id": approval_id,
                },
            )
            return {
                "message": "Request rejected. No changes were applied.",
                "approval_id": approval_id,
                "status": "REJECTED",
            }
        connection.execute(
            text("""
            UPDATE app_privileged_approvals
            SET status='APPROVING',reviewed_by_user_id=:uid,reviewed_by_username=:username,
                review_comment=:comment,reviewed_at=NOW()
            WHERE approval_id=:id
        """),
            {
                "uid": actor["user_id"],
                "username": actor["username"],
                "comment": payload.comment.strip(),
                "id": approval_id,
            },
        )

    proposed = request_row["proposed_change"]
    if isinstance(proposed, str):
        proposed = json.loads(proposed)
    proposed = pii.reveal(dict(proposed))
    target_id = int(request_row["target_id"])
    try:
        action = request_row["action_type"]
        if action == "USER_EDIT":
            clean = {k: v for k, v in proposed.items() if k in {"username", "email", "role", "is_active"}}
            _apply_update_user(target_id, UserUpdate(reason=request_row["reason"], **clean), actor)
        elif action == "USER_DELETE":
            _apply_delete_user(target_id, actor)
        elif action == "USER_PASSWORD_RESET":
            with engine.begin() as connection:
                target = (
                    connection.execute(
                        text("""
                    SELECT username, role, password_hash FROM app_users
                    WHERE user_id=:uid FOR UPDATE
                """),
                        {"uid": target_id},
                    )
                    .mappings()
                    .first()
                )
                if not target:
                    raise HTTPException(status_code=404, detail="User not found")
                # The target may have been promoted after the request was queued.
                if target["role"] == "SUPERADMIN":
                    raise HTTPException(status_code=403, detail="Superadmin credentials are protected")
                connection.execute(
                    text("""
                    INSERT INTO app_password_history(user_id,password_hash) VALUES (:uid,:hash)
                """),
                    {"uid": target_id, "hash": target["password_hash"]},
                )
                prune_password_history(connection, target_id)
                connection.execute(
                    text("""
                    UPDATE app_users SET password_hash=:password_hash,
                        password_changed_at=NOW(), must_change_password=TRUE,
                        failed_login_attempts=0, locked_until=NULL, updated_at=NOW()
                    WHERE user_id=:uid
                """),
                    {"password_hash": proposed["password_hash"], "uid": target_id},
                )
                connection.execute(
                    text("""
                    INSERT INTO app_auth_audit(username,event_type,actor,detail)
                    VALUES (:username,'PASSWORD_RESET_APPROVED',:actor,
                            CAST(:detail AS jsonb))
                """),
                    {
                        "username": target["username"],
                        "actor": actor["username"],
                        "detail": json.dumps({"approved_by": actor["username"]}),
                    },
                )
        elif action == "LOAN_EDIT":
            clean = {
                k: v
                for k, v in proposed.items()
                if k in {"customer_name", "phone", "city", "product_code", "loan_amount"}
            }
            _apply_edit_loan(target_id, LoanEdit(reason=request_row["reason"], **clean), actor, request_row)
        elif action == "LOAN_DELETE":
            _apply_delete_loan(target_id, actor, request_row)
        else:
            raise RuntimeError("Unsupported privileged action")
        with engine.begin() as connection:
            connection.execute(
                text("""
                UPDATE app_privileged_approvals SET status='APPROVED',executed_at=NOW(),
                    proposed_change=proposed_change - 'password_hash'
                WHERE approval_id=:id AND status='APPROVING'
            """),
                {"id": approval_id},
            )
        return {"message": "Approved and executed successfully.", "approval_id": approval_id, "status": "APPROVED"}
    except Exception as exc:
        logger.exception("Approval execution failed for request %s", approval_id)
        with engine.begin() as connection:
            connection.execute(
                text("""
                UPDATE app_privileged_approvals SET status='FAILED',
                    proposed_change=proposed_change - 'password_hash',
                    review_comment=COALESCE(review_comment,'') || :failure
                WHERE approval_id=:id
            """),
                {"failure": ("\nExecution failed: " + str(getattr(exc, "detail", exc)))[:900], "id": approval_id},
            )
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(
            status_code=409, detail="Approval recorded, but execution failed. Review the audit trail."
        ) from exc


@app.post("/api/admin/users/{user_id}/unlock")
def unlock_user(user_id: int, payload: ChangeReason, actor=Depends(require_roles("SUPERADMIN"))):
    """Clear a sign-in lock at once. Password, role and status are not changed."""
    with engine.begin() as connection:
        target = (
            connection.execute(
                text("""
            SELECT username, locked_until > NOW() AS locked FROM app_users
            WHERE user_id=:uid FOR UPDATE
        """),
                {"uid": user_id},
            )
            .mappings()
            .first()
        )
        if not target:
            raise HTTPException(status_code=404, detail="User not found")
        if not target["locked"]:
            raise HTTPException(status_code=409, detail="This account is not locked")
        connection.execute(
            text("""
            UPDATE app_users SET failed_login_attempts=0, locked_until=NULL, updated_at=NOW()
            WHERE user_id=:uid
        """),
            {"uid": user_id},
        )
        connection.execute(
            text("""
            INSERT INTO app_auth_audit(username,event_type,actor,detail)
            VALUES (:username,'ACCOUNT_UNLOCKED',:actor,CAST(:detail AS jsonb))
        """),
            {
                "username": target["username"],
                "actor": actor["username"],
                "detail": json.dumps({"reason": payload.reason}),
            },
        )
    return {"message": "Account unlocked", "user_id": user_id, "username": target["username"]}


@app.patch("/api/admin/users/{user_id}", status_code=202)
def update_user(user_id: int, payload: UserUpdate, actor=Depends(require_roles("ADMIN"))):
    with engine.connect() as connection:
        target = (
            connection.execute(
                text("SELECT username, role, password_hash FROM app_users WHERE user_id=:id"), {"id": user_id}
            )
            .mappings()
            .first()
        )
        if not target:
            raise HTTPException(status_code=404, detail="User not found")
        if target["role"] == "SUPERADMIN":
            raise HTTPException(
                status_code=403, detail="Superadmin accounts are protected from standard account changes"
            )
        if payload.role is not None:
            ensure_assignable_role(connection, payload.role, actor)
        if payload.password is not None:
            validate_new_password(payload.password)
            enforce_password_history(connection, user_id, payload.password, target["password_hash"])
    proposed = payload.model_dump(exclude_unset=True, exclude_none=True)
    proposed.pop("reason", None)
    if not proposed:
        raise HTTPException(status_code=400, detail="No account changes supplied")
    if "password" in proposed and len(proposed) > 1:
        raise HTTPException(status_code=400, detail="Submit a password reset separately from other account changes")
    if "password" in proposed:
        proposed = {"password_hash": hash_password(proposed["password"])}
        return _queue_privileged_action(
            "USER_PASSWORD_RESET", "Platform user", user_id, target["username"], proposed, payload.reason, actor
        )
    return _queue_privileged_action(
        "USER_EDIT", "Platform user", user_id, target["username"], proposed, payload.reason, actor
    )


@app.delete("/api/admin/users/{user_id}", status_code=202)
def delete_user(user_id: int, payload: ChangeReason, actor=Depends(require_roles("ADMIN"))):
    if int(actor["user_id"]) == int(user_id):
        raise HTTPException(status_code=400, detail="You cannot request deletion of your own account")
    with engine.connect() as connection:
        target = (
            connection.execute(text("SELECT username,role,is_active FROM app_users WHERE user_id=:id"), {"id": user_id})
            .mappings()
            .first()
        )
    if not target:
        raise HTTPException(status_code=404, detail="User not found")
    if target["role"] == "SUPERADMIN":
        raise HTTPException(status_code=403, detail="Superadmin accounts cannot be deleted")
    return _queue_privileged_action(
        "USER_DELETE",
        "Platform user",
        user_id,
        target["username"],
        {"role": target["role"], "is_active": target["is_active"]},
        payload.reason,
        actor,
    )


@app.patch("/api/loans/{loan_id}", status_code=202)
def edit_loan(
    loan_id: int, payload: LoanEdit, user=Depends(require_roles("ADMIN", "LOAN_OFFICER", permission=("loans", "edit")))
):
    with engine.connect() as connection:
        target = get_loan(connection, loan_id)
    reject_if(loan_policy.edit_blocked_reason(target))
    proposed = payload.model_dump(exclude={"reason"})
    proposed["loan_amount"] = str(payload.loan_amount)
    if customer_encryption:
        proposed = pii.seal(proposed)
    return _queue_privileged_action(
        "LOAN_EDIT", "Loan application", loan_id, target["application_number"], proposed, payload.reason, user
    )


@app.delete("/api/loans/{loan_id}", status_code=202)
def delete_loan(
    loan_id: int,
    payload: ChangeReason,
    user=Depends(require_roles("ADMIN", "LOAN_OFFICER", permission=("loans", "delete"))),
):
    with engine.connect() as connection:
        target = get_loan(connection, loan_id)
        reject_if(loan_policy.delete_blocked_reason(target, loan_events(connection, target)))
    return _queue_privileged_action(
        "LOAN_DELETE",
        "Loan application",
        loan_id,
        target["application_number"],
        {"loan_status": target["loan_status"]},
        payload.reason,
        user,
    )


# LOAN WORKFLOW SUPPORT
# ============================================================


def reject_if(reason, status_code=409):
    if reason:
        raise HTTPException(status_code=status_code, detail=reason)


def get_loan(connection, loan_id: int, lock: bool = False):
    row = (
        connection.execute(
            text(
                """
        SELECT l.loan_id, l.application_number, l.customer_id, l.product_id, l.loan_amount,
               l.tenor_months, l.loan_purpose, l.loan_status, l.created_at, l.updated_at,
               c.customer_name, c.phone, c.city,
               p.product_code, p.product_name, p.annual_interest_rate
        FROM loan_applications l
        JOIN customers c USING (customer_id)
        JOIN loan_products p USING (product_id)
        WHERE l.loan_id = :id
    """
                + (" FOR UPDATE OF l" if lock else "")
            ),
            {"id": loan_id},
        )
        .mappings()
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Loan application not found")
    return pii.reveal(dict(row))


def loan_events(connection, loan):
    # The time filter ignores events of an earlier loan whose ID was reused.
    return [
        dict(row)
        for row in connection.execute(
            text("""
        SELECT event_id, event_type, old_status, new_status, reason_code, comment, loan_amount,
               actor_user_id, actor_username, actor_role, created_at
        FROM app_loan_workflow
        WHERE loan_id = :id AND created_at >= :since
        ORDER BY event_id
    """),
            {"id": loan["loan_id"], "since": loan["created_at"]},
        ).mappings()
    ]


def add_loan_event(
    connection,
    loan_id,
    application_number,
    event_type,
    user,
    old_status=None,
    new_status=None,
    amount=None,
    reason_code=None,
    comment=None,
):
    connection.execute(
        text("""
        INSERT INTO app_loan_workflow(loan_id, application_number, event_type, old_status, new_status,
            reason_code, comment, loan_amount, actor_user_id, actor_username, actor_role)
        VALUES (:id, :number, :type, :old, :new, :code, :comment, :amount, :uid, :username, :role)
    """),
        {
            "id": loan_id,
            "number": application_number,
            "type": event_type,
            "old": old_status,
            "new": new_status,
            "code": reason_code,
            "comment": comment,
            "amount": amount,
            "uid": user["user_id"],
            "username": user["username"],
            "role": user["role"],
        },
    )
    detail = activity_detail.get()
    if detail is not None:
        change = f": {old_status} to {new_status}" if event_type == "STATUS_CHANGE" else ""
        note = " (first approval)" if event_type == "FIRST_APPROVAL" else ""
        detail.update(id=str(loan_id), text=f"{application_number}{change}{note}")


def pending_loan_change(connection, loan_id: int):
    return connection.execute(
        text("""
        SELECT action_type FROM app_privileged_approvals
        WHERE target_id = :id AND action_type IN ('LOAN_EDIT','LOAN_DELETE')
          AND status IN ('PENDING','APPROVING') LIMIT 1
    """),
        {"id": str(loan_id)},
    ).scalar()


def has_authority(user, new_status: str) -> bool:
    roles, permission = loan_policy.AUTHORITY[new_status]
    return user["role"] == "SUPERADMIN" or user["role"] in roles or has_permission(user, permission)


def visible_phone(user, phone):
    if user["role"] in loan_policy.PHONE_VISIBLE_ROLES or has_permission(user, ("customers", "view")):
        return phone
    return loan_policy.mask_phone(phone)


# ============================================================
# LOAN PRODUCTS
# ============================================================


@app.get("/api/products")
def products(
    user=Depends(
        require_roles(
            "ADMIN",
            "LOAN_OFFICER",
            "ANALYST",
            "DEMO",
            # Loan forms need the product list too.
            permission=[("products", "view"), ("loans", "create"), ("loans", "edit")],
        )
    ),
):
    query = text("""
        SELECT
            product_id,
            product_code,
            product_name,
            annual_interest_rate
        FROM loan_products
        ORDER BY product_name
    """)

    try:
        with engine.connect() as connection:
            rows = connection.execute(query).fetchall()

        return [rowdict(row) for row in rows]

    except Exception:
        logger.exception("Unable to retrieve loan products")
        raise HTTPException(status_code=500, detail="Unable to retrieve loan products") from None


# ============================================================
# CREATE LOAN APPLICATION
# ============================================================


@app.post("/api/loans", status_code=201)
def create_loan(
    payload: LoanCreate, user=Depends(require_roles("ADMIN", "LOAN_OFFICER", "DEMO", permission=("loans", "create")))
):
    try:
        with engine.begin() as connection:
            # 1. Validate loan product
            product = connection.execute(
                text("""
                    SELECT product_id
                    FROM loan_products
                    WHERE product_code = :code
                """),
                {"code": payload.product_code},
            ).fetchone()

            if not product:
                raise HTTPException(status_code=400, detail="Unknown loan product")

            # 2. Find or register the customer. An application never changes an
            # existing customer record; that requires an approved amendment.
            name, phone, city = payload.customer_name, payload.phone, payload.city
            if customer_encryption:
                insert = """
                    INSERT INTO customers (customer_name, phone, city, phone_digest)
                    VALUES (:name, :phone, :city, :digest)
                    ON CONFLICT (phone_digest) DO NOTHING
                    RETURNING customer_id"""
                lookup = (
                    "SELECT customer_id, customer_name, city FROM customers WHERE phone_digest = :digest FOR UPDATE"
                )
                values = {
                    "name": pii.encrypt(name, "customer_name"),
                    "phone": pii.encrypt(phone, "phone"),
                    "city": city,
                    "digest": pii.phone_digest(phone),
                }
            else:
                insert = """
                    INSERT INTO customers (customer_name, phone, city)
                    VALUES (:name, :phone, :city)
                    ON CONFLICT (phone) DO NOTHING
                    RETURNING customer_id"""
                lookup = "SELECT customer_id, customer_name, city FROM customers WHERE phone = :phone FOR UPDATE"
                values = {"name": name, "phone": phone, "city": city}
            customer = connection.execute(text(insert), values).fetchone()

            if not customer:
                customer = connection.execute(text(lookup), values).fetchone()
                if (
                    pii.decrypt(customer.customer_name, "customer_name").strip().lower() != name.lower()
                    or customer.city.strip().lower() != city.lower()
                ):
                    raise HTTPException(
                        status_code=409,
                        detail="This phone number belongs to an existing customer with a different name "
                        "or city. Verify the customer's identity and use the registered details, "
                        "or request an amendment.",
                    )
                if connection.execute(
                    text("""
                        SELECT 1 FROM loan_applications
                        WHERE customer_id = :customer_id AND product_id = :product_id
                          AND loan_amount = :amount AND loan_status = 'PENDING'
                          AND created_at > NOW() - INTERVAL '10 minutes'
                    """),
                    {
                        "customer_id": customer.customer_id,
                        "product_id": product.product_id,
                        "amount": payload.loan_amount,
                    },
                ).first():
                    raise HTTPException(
                        status_code=409, detail="An identical application for this customer was just submitted"
                    )

            # 3. Create loan application
            loan = connection.execute(
                text("""
                    INSERT INTO loan_applications (
                        application_number,
                        customer_id,
                        product_id,
                        loan_amount,
                        tenor_months,
                        loan_purpose,
                        loan_status
                    )
                    VALUES (
                        'TEMP-' || gen_random_uuid()::text,
                        :customer_id,
                        :product_id,
                        :amount,
                        :tenor,
                        :purpose,
                        'PENDING'
                    )
                    RETURNING loan_id, created_at
                """),
                {
                    "customer_id": customer.customer_id,
                    "product_id": product.product_id,
                    "amount": payload.loan_amount,
                    "tenor": payload.tenor_months,
                    "purpose": payload.loan_purpose.strip(),
                },
            ).fetchone()

            # 4. Generate application number
            application_number = f"LN{loan.loan_id:06d}"

            connection.execute(
                text("""
                    UPDATE loan_applications
                    SET application_number = :number
                    WHERE loan_id = :loan_id
                """),
                {"number": application_number, "loan_id": loan.loan_id},
            )

            # 5. Record initial loan status
            connection.execute(
                text("""
                    INSERT INTO loan_status_history (
                        loan_id,
                        old_status,
                        new_status,
                        changed_by
                    )
                    VALUES (
                        :loan_id,
                        NULL,
                        'PENDING',
                        :changed_by
                    )
                """),
                {"loan_id": loan.loan_id, "changed_by": user["username"]},
            )
            add_loan_event(
                connection,
                loan.loan_id,
                application_number,
                "CREATED",
                user,
                new_status="PENDING",
                amount=payload.loan_amount,
            )

        return {
            "message": "Submitted successfully",
            "loan_id": loan.loan_id,
            "application_number": application_number,
            "status": "PENDING",
            "created_at": loan.created_at.isoformat(),
        }

    except HTTPException:
        raise

    except Exception:
        logger.exception("Unable to create loan application")
        raise HTTPException(status_code=500, detail="Unable to create loan application") from None


# ============================================================
# LIST LOAN APPLICATIONS
# ============================================================


@app.get("/api/loans")
def list_loans(
    status: str | None = None,
    search: str | None = None,
    user=Depends(require_roles("ADMIN", "LOAN_OFFICER", "ANALYST", "DEMO", permission=("loans", "view"))),
):
    # Normalize optional filters
    status = status.strip().upper() if status and status.strip() else None
    search = search.strip() if search and search.strip() else None

    # Explicit CAST resolves PostgreSQL ambiguous NULL parameters.
    query = text("""
        SELECT
            l.loan_id,
            l.application_number,
            c.customer_name,
            c.phone,
            c.city,
            p.product_name,
            p.product_code,
            l.loan_amount,
            l.tenor_months,
            l.loan_status,
            l.created_at,
            l.updated_at,
            EXISTS (
                SELECT 1 FROM app_privileged_approvals a
                WHERE a.target_id = l.loan_id::text
                  AND a.action_type IN ('LOAN_EDIT','LOAN_DELETE')
                  AND a.status IN ('PENDING','APPROVING')
            ) AS change_pending

        FROM loan_applications l

        JOIN customers c
            USING (customer_id)

        JOIN loan_products p
            USING (product_id)

        WHERE (
            CAST(:status AS TEXT) IS NULL
            OR l.loan_status = CAST(:status AS TEXT)
        )

        ORDER BY l.created_at DESC

        LIMIT :limit
    """)

    try:
        with engine.connect() as connection:
            rows = connection.execute(
                query,
                {
                    "status": status,
                    # Names are encrypted, so a search reads more rows and filters here.
                    "limit": 5000 if search else 250,
                },
            ).fetchall()

        loans = []
        needle = search.lower() if search else None
        for row in rows:
            loan = pii.reveal(rowdict(row))
            if (
                needle
                and needle not in (loan["customer_name"] or "").lower()
                and needle not in loan["application_number"].lower()
                and search != loan["phone"]
            ):
                continue
            if len(loans) >= 250:
                break
            loan["phone"] = visible_phone(user, loan["phone"])
            loan["can_edit"] = loan_policy.edit_blocked_reason(loan) is None and not loan["change_pending"]
            loan["can_delete"] = loan["loan_status"] in ("PENDING", "CANCELLED") and not loan["change_pending"]
            loans.append(loan)
        return loans

    except Exception:
        logger.exception("Unable to retrieve loan applications")
        raise HTTPException(status_code=500, detail="Unable to retrieve loan applications") from None


# ============================================================
# REVIEW ONE LOAN APPLICATION
# ============================================================


@app.get("/api/loans/{loan_id}")
def loan_detail(
    loan_id: int, user=Depends(require_roles("ADMIN", "LOAN_OFFICER", "ANALYST", "DEMO", permission=("loans", "view")))
):
    with engine.connect() as connection:
        loan = get_loan(connection, loan_id)
        events = loan_events(connection, loan)
        change_pending = pending_loan_change(connection, loan_id)

    actions = []
    for status in loan_policy.TRANSITIONS[loan["loan_status"]]:
        if not has_authority(user, status):
            continue
        reason = loan_policy.blocked_reason(status, loan, events, user, bool(change_pending))
        actions.append(
            {
                "status": status,
                "allowed": reason is None,
                "blocked_reason": reason,
                "reason_codes": loan_policy.REASON_CODES.get(status, {}),
            }
        )

    loan["phone"] = visible_phone(user, loan["phone"])
    # Reviewer comments are internal; demo users see only the status trail.
    if user["role"] == "DEMO":
        for event in events:
            event["comment"] = event["reason_code"] = None
    for event in events:
        event.pop("actor_user_id")
    loan.update(
        {
            "events": events,
            "actions": actions,
            "change_pending": change_pending,
            "approvals_required": loan_policy.approvals_required(loan["loan_amount"]),
            "approvals_obtained": len(loan_policy.current_approvals(events))
            + sum(e["new_status"] == "APPROVED" for e in events[-1:]),
            "dual_approval_threshold": float(loan_policy.DUAL_APPROVAL_THRESHOLD),
        }
    )
    return loan


# ============================================================
# EDIT LOAN APPLICATION DETAILS
# ============================================================


def _apply_edit_loan(loan_id: int, payload: LoanEdit, user, request_row):
    """
    Customer fields update the shared customer record.
    Product and amount update only this loan application.
    """
    try:
        with engine.begin() as connection:
            loan = get_loan(connection, loan_id, lock=True)
            reject_if(loan_policy.edit_blocked_reason(loan))

            product = connection.execute(
                text("""
                    SELECT product_id
                    FROM loan_products
                    WHERE product_code = :product_code
                """),
                {"product_code": payload.product_code.strip()},
            ).fetchone()

            if not product:
                raise HTTPException(status_code=400, detail="Selected loan product does not exist")

            # Customer details are shared across applications for this customer.
            name, phone = payload.customer_name.strip(), payload.phone.strip()
            values = {
                "customer_name": name,
                "phone": phone,
                "city": payload.city.strip(),
                "customer_id": loan["customer_id"],
            }
            digest = ""
            if customer_encryption:
                values.update(
                    customer_name=pii.encrypt(name, "customer_name"),
                    phone=pii.encrypt(phone, "phone"),
                    digest=pii.phone_digest(phone),
                )
                digest = ", phone_digest = :digest"
            connection.execute(
                text(f"""
                    UPDATE customers
                    SET customer_name = :customer_name,
                        phone = :phone,
                        city = :city{digest},
                        updated_at = NOW()
                    WHERE customer_id = :customer_id
                """),
                values,
            )

            # Product and amount belong only to the selected loan application.
            connection.execute(
                text("""
                    UPDATE loan_applications
                    SET product_id = :product_id,
                        loan_amount = :loan_amount,
                        updated_at = NOW()
                    WHERE loan_id = :loan_id
                """),
                {"product_id": product.product_id, "loan_amount": payload.loan_amount, "loan_id": loan_id},
            )

            # The requester is a maker of the amended terms, and the amendment
            # voids any first approval given on the earlier terms.
            add_loan_event(
                connection,
                loan_id,
                loan["application_number"],
                "EDITED",
                {
                    "user_id": request_row["requested_by_user_id"],
                    "username": request_row["requested_by_username"],
                    "role": request_row["requested_by_role"],
                },
                amount=payload.loan_amount,
                comment=f"{payload.reason} (approved by {user['username']})",
            )

        return {
            "message": "Loan application details updated",
            "loan_id": loan_id,
            "customer_name": payload.customer_name.strip(),
            "product_code": payload.product_code.strip(),
            "loan_amount": float(payload.loan_amount),
        }

    except HTTPException:
        raise
    except Exception as exc:
        if isinstance(exc, IntegrityError):
            raise HTTPException(
                status_code=409, detail="This phone number is already assigned to another customer"
            ) from exc
        logger.exception("Unable to edit loan application")
        raise HTTPException(status_code=500, detail="Unable to update loan application") from exc


# ============================================================
# DELETE LOAN APPLICATION
# ============================================================


def _apply_delete_loan(loan_id: int, user, request_row):
    """
    Permanently delete one loan application and its status-history rows.
    The customer master record is intentionally retained.
    """
    try:
        with engine.begin() as connection:
            loan = get_loan(connection, loan_id, lock=True)
            reject_if(loan_policy.delete_blocked_reason(loan, loan_events(connection, loan)))
            add_loan_event(
                connection,
                loan_id,
                loan["application_number"],
                "DELETED",
                {
                    "user_id": request_row["requested_by_user_id"],
                    "username": request_row["requested_by_username"],
                    "role": request_row["requested_by_role"],
                },
                old_status=loan["loan_status"],
                amount=loan["loan_amount"],
                comment=f"{request_row['reason']} (approved by {user['username']})",
            )

            # Remove dependent status history first to satisfy the FK relationship.
            connection.execute(
                text("""
                DELETE FROM loan_status_history
                WHERE loan_id = :loan_id
            """),
                {"loan_id": loan_id},
            )

            connection.execute(
                text("""
                DELETE FROM loan_applications
                WHERE loan_id = :loan_id
            """),
                {"loan_id": loan_id},
            )

        return {
            "message": "Loan application deleted",
            "loan_id": loan_id,
            "application_number": loan["application_number"],
        }

    except HTTPException:
        raise
    except Exception:
        logger.exception("Unable to delete loan application %s", loan_id)
        raise HTTPException(
            status_code=409,
            detail="This application cannot be deleted because it is referenced by another record. "
            "No data was changed.",
        ) from None


# ============================================================
# UPDATE LOAN STATUS
# ============================================================


@app.patch("/api/loans/{loan_id}/status")
def update_status(
    loan_id: int,
    payload: StatusUpdate,
    user=Depends(
        require_roles(
            "ADMIN", "LOAN_OFFICER", permission=[("loans", "approve"), ("loans", "disburse"), ("loans", "edit")]
        )
    ),
):
    new_status = payload.loan_status.upper()
    if new_status not in loan_policy.AUTHORITY:
        raise HTTPException(status_code=400, detail="Invalid loan status")
    if not has_authority(user, new_status):
        raise HTTPException(status_code=403, detail="Your role does not have authority for this action")

    codes = loan_policy.REASON_CODES.get(new_status, {})
    if codes and payload.reason_code not in codes:
        raise HTTPException(status_code=400, detail="Select a valid reason")

    try:
        with engine.begin() as connection:
            loan = get_loan(connection, loan_id, lock=True)
            if payload.expected_updated_at and payload.expected_updated_at != loan["updated_at"]:
                raise HTTPException(
                    status_code=409, detail="This application changed after you opened it. Review the latest details."
                )
            # Shares the submission locks so a change cannot be queued mid-decision.
            for action in ("LOAN_EDIT", "LOAN_DELETE"):
                connection.execute(
                    text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": f"approval:{action}:{loan_id}"}
                )
            events = loan_events(connection, loan)
            reject_if(
                loan_policy.blocked_reason(
                    new_status, loan, events, user, bool(pending_loan_change(connection, loan_id))
                )
            )

            detail = {
                "amount": loan["loan_amount"],
                "reason_code": payload.reason_code if codes else None,
                "comment": payload.comment,
            }
            if new_status == "APPROVED":
                required = loan_policy.approvals_required(loan["loan_amount"])
                if len(loan_policy.current_approvals(events)) + 1 < required:
                    add_loan_event(connection, loan_id, loan["application_number"], "FIRST_APPROVAL", user, **detail)
                    return {
                        "message": "First approval recorded. A second approver must complete it.",
                        "loan_id": loan_id,
                        "status": loan["loan_status"],
                    }

            connection.execute(
                text("""
                UPDATE loan_applications SET loan_status = :status, updated_at = NOW()
                WHERE loan_id = :loan_id
            """),
                {"status": new_status, "loan_id": loan_id},
            )
            connection.execute(
                text("""
                INSERT INTO loan_status_history (loan_id, old_status, new_status, changed_by)
                VALUES (:loan_id, :old, :new, :by)
            """),
                {"loan_id": loan_id, "old": loan["loan_status"], "new": new_status, "by": user["username"]},
            )
            add_loan_event(
                connection,
                loan_id,
                loan["application_number"],
                "STATUS_CHANGE",
                user,
                old_status=loan["loan_status"],
                new_status=new_status,
                **detail,
            )

        return {"message": "Loan status updated", "loan_id": loan_id, "status": new_status}

    except HTTPException:
        raise
    except Exception:
        logger.exception("Unable to update loan status")
        raise HTTPException(status_code=500, detail="Unable to update loan status") from None


# ============================================================
# OLAP DASHBOARD SUMMARY
# ============================================================


@app.get("/api/analytics/summary")
def analytics_summary(
    days: int = 0, product: str = "", user=Depends(require_roles("ADMIN", "ANALYST", permission=("analytics", "view")))
):
    if days not in portfolio_analytics.PERIODS:
        raise HTTPException(status_code=400, detail="Invalid period")

    client = None
    try:
        client = ch_client()
        ensure_warehouse_schema(client)
        return portfolio_analytics.portfolio_summary(client, days, product.strip()[:30])
    except Exception:
        logger.exception("Warehouse analytics query failed")
        raise HTTPException(
            status_code=503,
            detail="Analytics is unavailable. Try again, or ask an administrator to update reporting data.",
        ) from None
    finally:
        if client is not None:
            client.close()


# ============================================================
# RUN INCREMENTAL ETL
# ============================================================

ETL_ALREADY_RUNNING = 75  # Exit code used by etl/run_etl.py


@app.post("/api/etl/run")
def run_etl(user=Depends(require_roles("ADMIN"))):
    try:
        process = subprocess.run(
            [sys.executable, str(Path(__file__).resolve().parent / "etl" / "run_etl.py")],
            capture_output=True,
            text=True,
            timeout=180,
        )

        if process.returncode == ETL_ALREADY_RUNNING:
            raise HTTPException(status_code=409, detail="Another ETL run is already in progress")

        if process.returncode != 0:
            logger.error(
                "ETL failed (exit %s)\nstdout:\n%s\nstderr:\n%s",
                process.returncode,
                process.stdout[-4000:],
                process.stderr[-4000:],
            )
            raise HTTPException(
                status_code=500, detail="ETL execution failed; inspect application logs for diagnostic details"
            )

        return {"message": "ETL completed successfully", "output": process.stdout[-2500:]}

    except subprocess.TimeoutExpired:
        raise HTTPException(status_code=504, detail="ETL execution exceeded 180 seconds") from None

    except HTTPException:
        raise

    except Exception:
        logger.exception("ETL execution failed")
        raise HTTPException(status_code=500, detail="ETL execution failed; inspect application logs") from None


# ============================================================
# CDC CONTROL ROOM
# ============================================================
# Event payloads contain customer data, so only administrators see every table.
# Demo users see the pipeline status and the demo table.

CDC_USER = require_roles("ADMIN", "DEMO")


class DemoRecord(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=120)
    city: str = Field(min_length=1, max_length=100)
    status: str = Field(pattern=r"^(NEW|IN_PROGRESS|COMPLETED)$")


def demo_only(user) -> bool:
    return user["role"] == "DEMO"


def query_events(function, *args, **kwargs):
    client = None
    try:
        client = ch_client()
        return function(client, *args, **kwargs)
    except Exception:
        logger.exception("CDC event query failed")
        raise HTTPException(status_code=503, detail="Captured events are unavailable right now") from None
    finally:
        if client is not None:
            client.close()


@app.get("/api/cdc/status")
def cdc_status(user=Depends(CDC_USER)):
    return cdc_monitor.pipeline_status(os.environ["PG_DSN"], ch_client)


@app.get("/api/cdc/activity")
def cdc_activity(minutes: int = 60, user=Depends(CDC_USER)):
    if minutes not in (60, 1440, 10080):
        raise HTTPException(status_code=400, detail="Invalid period")
    return query_events(cdc_monitor.activity, minutes, demo_only(user))


@app.get("/api/cdc/events")
def cdc_events(table: str = "", operation: str = "", search: str = "", offset: int = 0, user=Depends(CDC_USER)):
    if table and table not in cdc_monitor.TABLES:
        raise HTTPException(status_code=400, detail="Unknown table")
    if operation and operation not in ("c", "u", "d", "r", "tombstone"):
        raise HTTPException(status_code=400, detail="Unknown operation")
    return query_events(
        cdc_monitor.list_events,
        demo_only(user),
        table,
        operation,
        search.strip()[:100],
        offset=max(0, min(offset, 100000)),
    )


@app.get("/api/cdc/events/{table}/{partition}/{offset}")
def cdc_event(table: str, partition: int, offset: int, user=Depends(CDC_USER)):
    if table not in cdc_monitor.TABLES or partition < 0 or offset < 0:
        raise HTTPException(status_code=404, detail="Event not found")
    if demo_only(user) and table != cdc_monitor.DEMO_TABLE:
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    event = query_events(cdc_monitor.event_detail, table, partition, offset)
    if not event:
        raise HTTPException(status_code=404, detail="Event not found")
    return event


@app.post("/api/cdc/connector/restart", status_code=202)
def cdc_restart(user=Depends(require_roles("SUPERADMIN"))):
    try:
        cdc_monitor.restart_failed()
    except Exception:
        logger.exception("Connector restart failed")
        raise HTTPException(status_code=502, detail="Kafka Connect did not accept the restart") from None
    return {"message": "Restart requested"}


def demo_call(function, *args):
    try:
        return function(*args)
    except cdc_monitor.DemoError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception:
        logger.exception("CDC live demo request failed")
        raise HTTPException(status_code=503, detail="The live demo table is unavailable") from None


def demo_change(action, operation, demo_id=None, values=None):
    started = datetime.now(UTC)
    changed = demo_call(cdc_monitor.demo_write, action, demo_id, values)
    if changed is None:
        raise HTTPException(status_code=404, detail="Record not found")
    return {"demo_id": changed, "operation": operation, "at": started}


@app.get("/api/cdc/demo")
def cdc_demo_rows(user=Depends(CDC_USER)):
    return demo_call(cdc_monitor.demo_rows)


@app.post("/api/cdc/demo", status_code=201)
def cdc_demo_insert(payload: DemoRecord, user=Depends(CDC_USER)):
    return demo_change("insert", "c", values=payload.model_dump())


@app.put("/api/cdc/demo/{demo_id}")
def cdc_demo_update(demo_id: int, payload: DemoRecord, user=Depends(CDC_USER)):
    return demo_change("update", "u", demo_id, payload.model_dump())


@app.delete("/api/cdc/demo/{demo_id}")
def cdc_demo_delete(demo_id: int, user=Depends(CDC_USER)):
    return demo_change("delete", "d", demo_id)


@app.get("/api/cdc/demo/{demo_id}/trace")
def cdc_demo_trace(demo_id: int, since: datetime, operation: str, user=Depends(CDC_USER)):
    if operation not in ("c", "u", "d"):
        raise HTTPException(status_code=400, detail="Unknown operation")
    if since.tzinfo is None:
        since = since.replace(tzinfo=UTC)
    return query_events(cdc_monitor.trace, demo_id, since, operation) or {"landed_at": None}
