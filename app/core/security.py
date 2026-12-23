from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time


def constant_time_equal(left: str, right: str) -> bool:
    return secrets.compare_digest(left.encode(), right.encode())


def sign_value(value: str, secret_key: str) -> str:
    signature = hmac.new(secret_key.encode(), value.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(signature).decode().rstrip("=")


def create_session_cookie(subject: str, secret_key: str) -> str:
    issued_at = int(time.time())
    payload = f"{subject}:{issued_at}:{secrets.token_urlsafe(12)}"
    return f"{payload}.{sign_value(payload, secret_key)}"


def verify_session_cookie(cookie: str | None, secret_key: str, ttl_seconds: int) -> bool:
    if not cookie or "." not in cookie:
        return False
    payload, signature = cookie.rsplit(".", 1)
    expected = sign_value(payload, secret_key)
    if not constant_time_equal(signature, expected):
        return False
    parts = payload.split(":")
    if len(parts) < 3:
        return False
    try:
        issued_at = int(parts[1])
    except ValueError:
        return False
    return time.time() - issued_at <= ttl_seconds

