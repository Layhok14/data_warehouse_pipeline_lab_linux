"""Test settings: random keys, so modules that read them at import can load."""

import base64
import os

for name in ("PII_ENCRYPTION_KEY", "PII_HMAC_KEY"):
    os.environ.setdefault(name, base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip("="))
