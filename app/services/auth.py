"""Authentication helpers: constant-time Admin API key and signed customer session tokens."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time

from fastapi import Header, HTTPException

from app.config import settings

# Process-local fallback secret if SESSION_SECRET is unset (sessions reset on restart).
_FALLBACK_SECRET = secrets.token_urlsafe(32)


def _secret() -> bytes:
    return (settings.session_secret or settings.admin_api_key or _FALLBACK_SECRET).encode('utf-8')


def require_admin(x_admin_key: str | None = Header(default=None, alias='X-Admin-Key')) -> bool:
    expected = (settings.admin_api_key or '').strip()
    if not expected:
        raise HTTPException(
            status_code=503,
            detail='ADMIN_API_KEY is not configured on the server.',
        )
    if not x_admin_key or not hmac.compare_digest(x_admin_key.strip(), expected):
        raise HTTPException(status_code=401, detail='Invalid or missing admin key.')
    return True


def create_customer_token(thread_id: str, email: str, order_id: str | None = None, ttl_seconds: int = 86400) -> str:
    payload = {
        'tid': thread_id,
        'email': email.strip().lower(),
        'oid': order_id or '',
        'exp': int(time.time()) + ttl_seconds,
    }
    raw = base64.urlsafe_b64encode(json.dumps(payload, separators=(',', ':')).encode('utf-8')).decode('ascii').rstrip('=')
    sig = hmac.new(_secret(), raw.encode('ascii'), hashlib.sha256).hexdigest()
    return f'{raw}.{sig}'


def verify_customer_token(token: str | None, expected_thread_id: str | None = None) -> dict | None:
    if not token or '.' not in token:
        return None
    raw, sig = token.rsplit('.', 1)
    expected_sig = hmac.new(_secret(), raw.encode('ascii'), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return None
    try:
        pad = '=' * (-len(raw) % 4)
        payload = json.loads(base64.urlsafe_b64decode(raw + pad).decode('utf-8'))
    except Exception:
        return None
    if int(payload.get('exp', 0)) < int(time.time()):
        return None
    if expected_thread_id and payload.get('tid') != expected_thread_id:
        return None
    return payload
