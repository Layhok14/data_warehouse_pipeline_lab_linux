"""Encryption of customer personal data in the database.

Values are encrypted with AES-256-GCM before they are written, so database files,
standbys, dumps, Kafka and the raw CDC events hold only ciphertext. A keyed hash
of the phone number allows exact lookups and keeps phone numbers unique.

Stored form: "enc:v1:" + base64url(12-byte nonce + ciphertext + 16-byte tag).
The field name is authenticated, so a value cannot be moved to another column.
Values without the prefix are read as plain text (rows written before encryption).
"""

import base64
import hashlib
import hmac
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

PREFIX = "enc:v1:"


def _key(name: str) -> bytes:
    raw = os.getenv(name, "").strip()
    try:
        key = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
    except ValueError:
        key = b""
    if len(key) != 32:
        raise RuntimeError(f"{name} must be 32 random bytes in base64url. Run security/init.ps1")
    return key


_cipher = AESGCM(_key("PII_ENCRYPTION_KEY"))
_mac_key = _key("PII_HMAC_KEY")


def encrypt(value, field: str):
    if value is None:
        return None
    value = str(value)
    if value.startswith(PREFIX):
        return value
    nonce = os.urandom(12)
    sealed = _cipher.encrypt(nonce, value.encode("utf-8"), field.encode())
    return PREFIX + base64.urlsafe_b64encode(nonce + sealed).decode().rstrip("=")


def decrypt(value, field: str):
    if value is None or not str(value).startswith(PREFIX):
        return value
    data = str(value)[len(PREFIX) :]
    raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    return _cipher.decrypt(raw[:12], raw[12:], field.encode()).decode("utf-8")


def is_encrypted(value) -> bool:
    return value is not None and str(value).startswith(PREFIX)


def phone_digest(phone: str) -> str:
    """Keyed hash for exact matching; the same number always gives the same digest."""
    return hmac.new(_mac_key, str(phone).strip().encode("utf-8"), hashlib.sha256).hexdigest()


# Customer fields that are encrypted, wherever they appear.
FIELDS = ("customer_name", "phone")


def reveal(row: dict) -> dict:
    """Decrypt the customer fields of a result row in place."""
    for field in FIELDS:
        if field in row:
            row[field] = decrypt(row[field], field)
    return row


def seal(values: dict) -> dict:
    """Encrypt the customer fields of a dictionary (for example a stored change request)."""
    return {k: (encrypt(v, k) if k in FIELDS else v) for k, v in values.items()}
