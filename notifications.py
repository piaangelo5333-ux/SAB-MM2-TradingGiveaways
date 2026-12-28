import base64
import binascii
import json
import re
from urllib.parse import urlsplit
from typing import Any, Dict

from pywebpush import WebPushException, webpush


_PUSH_HOSTS = (
    "fcm.googleapis.com",
    "push.services.mozilla.com",
    "push.apple.com",
    "wns.windows.com",
)


class PushSubscriptionError(ValueError):
    pass


def _decode_key(value: Any, expected_size: int, name: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise PushSubscriptionError(f"Invalid push {name} key.")
    try:
        decoded = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except (ValueError, binascii.Error) as exc:
        raise PushSubscriptionError(f"Invalid push {name} key.") from exc
    if len(decoded) != expected_size:
        raise PushSubscriptionError(f"Invalid push {name} key.")
    return value


def validate_subscription(value: Any) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise PushSubscriptionError("A browser push subscription is required.")
    endpoint = value.get("endpoint")
    if not isinstance(endpoint, str) or len(endpoint) > 2048:
        raise PushSubscriptionError("The browser push endpoint is invalid.")
    try:
        parsed = urlsplit(endpoint)
        hostname = (parsed.hostname or "").lower().rstrip(".")
        allowed_host = any(hostname == suffix or hostname.endswith("." + suffix) for suffix in _PUSH_HOSTS)
        port = parsed.port
    except ValueError as exc:
        raise PushSubscriptionError("The browser push endpoint is invalid.") from exc
    if parsed.scheme != "https" or not allowed_host or parsed.username or parsed.password or port not in (None, 443):
        raise PushSubscriptionError("The browser push service is not supported.")
    keys = value.get("keys")
    if not isinstance(keys, dict):
        raise PushSubscriptionError("The browser push keys are invalid.")
    return {
        "endpoint": endpoint,
        "keys": {
            "p256dh": _decode_key(keys.get("p256dh"), 65, "public"),
            "auth": _decode_key(keys.get("auth"), 16, "authentication"),
        },
    }


def send_push(
    subscription: Dict[str, Any],
    payload: Dict[str, Any],
    private_key: str,
    claims_email: str,
) -> int:
    response = webpush(
        subscription_info=subscription,
        data=json.dumps(payload, separators=(",", ":")),
        vapid_private_key=private_key,
        vapid_claims={"sub": claims_email},
        ttl=3600,
    )
    return int(response.status_code)


__all__ = ["PushSubscriptionError", "WebPushException", "send_push", "validate_subscription"]
