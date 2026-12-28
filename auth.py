import base64
import hashlib
import hmac
import json
import time
from typing import Any, Dict, Optional

from fastapi import HTTPException, Request

SESSION_COOKIE = "kingons_session"


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def encode_session(
    user: Dict[str, Any],
    secret: str,
    expires_in: int = 1800,
    now: Optional[int] = None,
) -> str:
    if len(secret) < 32:
        raise ValueError("SESSION_SECRET must contain at least 32 characters.")
    payload = {
        "id": str(user["id"]),
        "username": str(user.get("username") or "")[:64],
        "display_name": str(user.get("display_name") or "")[:64],
        "avatar": str(user.get("avatar") or "")[:128],
        "staff": bool(user.get("staff")),
        "exp": (int(time.time()) if now is None else now) + expires_in,
    }
    encoded = _b64encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signature = hmac.new(secret.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).digest()
    return f"{encoded}.{_b64encode(signature)}"


def decode_session(
    value: Optional[str],
    secret: str,
    now: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    if not value or len(value) > 8192 or len(secret) < 32:
        return None
    try:
        encoded, supplied_signature = value.split(".", 1)
        expected_signature = hmac.new(secret.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(expected_signature, _b64decode(supplied_signature)):
            return None
        payload = json.loads(_b64decode(encoded))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    expires_at = payload.get("exp")
    if not isinstance(expires_at, int) or expires_at <= (int(time.time()) if now is None else now):
        return None
    if not isinstance(payload.get("id"), str) or not payload["id"].isdigit():
        return None
    return payload


def require_session(request: Request, secret: str) -> Dict[str, Any]:
    user = decode_session(request.cookies.get(SESSION_COOKIE), secret)
    if not user:
        raise HTTPException(status_code=401, detail="Sign in with Discord to continue.")
    return user


def require_staff(request: Request, secret: str) -> Dict[str, Any]:
    user = require_session(request, secret)
    if not user.get("staff"):
        raise HTTPException(status_code=403, detail="Staff access is required.")
    return user
