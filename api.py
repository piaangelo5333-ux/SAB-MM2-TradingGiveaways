import asyncio
import base64
import html
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode, urlsplit

import aiohttp
from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps, UnidentifiedImageError
from requests.exceptions import RequestException

from auth import SESSION_COOKIE, decode_session, encode_session, require_session, require_staff
import bot as hub_bot
import db
from notifications import PushSubscriptionError, WebPushException, send_push, validate_subscription

BOT_SYNC_SECRET = os.getenv("BOT_SYNC_SECRET", "").strip()
DISCORD_TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
EMBED_BOT = os.getenv("EMBED_BOT_IN_API", "1").strip().lower() not in ("0", "false", "no")
DISCORD_OAUTH_CLIENT_ID = os.getenv("DISCORD_OAUTH_CLIENT_ID", "").strip()
DISCORD_OAUTH_CLIENT_SECRET = os.getenv("DISCORD_OAUTH_CLIENT_SECRET", "").strip()
DISCORD_OAUTH_REDIRECT_URI = os.getenv("DISCORD_OAUTH_REDIRECT_URI", "").strip()
DISCORD_GUILD_ID = os.getenv("DISCORD_GUILD_ID", str(hub_bot.CFG.get("discord", {}).get("guild_id", "")).strip())
DISCORD_STAFF_ROLE_ID = os.getenv("DISCORD_STAFF_ROLE_ID", "").strip()
SESSION_SECRET = os.getenv("SESSION_SECRET", "").strip()
VAPID_PUBLIC_KEY = os.getenv("VAPID_PUBLIC_KEY", "").strip()
VAPID_PRIVATE_KEY = os.getenv("VAPID_PRIVATE_KEY", "").strip()
VAPID_CLAIMS_EMAIL = os.getenv("VAPID_CLAIMS_EMAIL", "").strip()
SESSION_TTL_SECONDS = 1800
MAX_LISTING_BODY_BYTES = 8_500_000
MAX_LISTING_IMAGE_BYTES = 2_000_000

_bot_task: Optional[asyncio.Task] = None
_subscribers: List[asyncio.Queue] = []


async def _broadcast(payload: Dict[str, Any]) -> None:
    dead: List[asyncio.Queue] = []
    for q in _subscribers:
        try:
            q.put_nowait(payload)
        except Exception:
            dead.append(q)
    for q in dead:
        if q in _subscribers:
            _subscribers.remove(q)


async def _run_bot_safely() -> None:
    if not DISCORD_TOKEN:
        print("[api] DISCORD_TOKEN unset; running web dashboard only.")
        return
    try:
        await hub_bot.bot.start(DISCORD_TOKEN)
    except asyncio.CancelledError:
        pass
    except Exception as exc:
        print(f"[api] Discord bot stopped with error: {exc}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _bot_task
    db.init_schema(force=True)

    if EMBED_BOT and DISCORD_TOKEN:
        _bot_task = asyncio.create_task(_run_bot_safely())

    try:
        yield
    finally:
        if _bot_task and not _bot_task.done():
            _bot_task.cancel()
            try:
                await _bot_task
            except asyncio.CancelledError:
                pass
        if not hub_bot.bot.is_closed():
            try:
                await hub_bot.bot.close()
            except Exception:
                pass


app = FastAPI(title="Kingons Hub API", lifespan=lifespan)
app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/service-worker.js")
async def service_worker() -> FileResponse:
    return FileResponse(
        "static/service-worker.js",
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/"},
    )


@app.get("/api/features")
async def public_features() -> JSONResponse:
    return JSONResponse(
        {
            "discord_login_enabled": bool(
                DISCORD_OAUTH_CLIENT_ID
                and DISCORD_OAUTH_CLIENT_SECRET
                and DISCORD_OAUTH_REDIRECT_URI
                and len(SESSION_SECRET) >= 32
                and DISCORD_TOKEN
                and DISCORD_GUILD_ID.isdigit()
            ),
            "browser_push_enabled": bool(VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY and VAPID_CLAIMS_EMAIL),
            "vapid_public_key": VAPID_PUBLIC_KEY,
        },
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/notice")
async def public_site_notice() -> JSONResponse:
    notice = db.fetch_one("SELECT title, body, severity, updated_at FROM site_notices WHERE id=1 AND active=1")
    return JSONResponse({"notice": notice}, headers={"Cache-Control": "no-store"})


def _validate_suggestion_payload(data: Dict[str, Any]) -> Dict[str, str]:
    title = data.get("title")
    details = data.get("details")
    if not isinstance(title, str) or not isinstance(details, str):
        raise HTTPException(status_code=422, detail="Add a title and details for your idea.")
    title = title.strip()
    details = details.strip()
    if not title or len(title) > 100:
        raise HTTPException(status_code=422, detail="Idea titles must contain 1–100 characters.")
    if not details or len(details) > 800:
        raise HTTPException(status_code=422, detail="Idea details must contain 1–800 characters.")
    return {"title": title, "details": details}


@app.get("/api/community/suggestions")
async def community_suggestions(request: Request) -> JSONResponse:
    viewer = decode_session(request.cookies.get(SESSION_COOKIE), SESSION_SECRET)
    viewer_id = str(viewer["id"]) if viewer else ""
    rows = db.fetch_all(
        """
        SELECT s.id, s.title, s.details, s.created_at,
               COUNT(v.member_id) AS vote_count,
               SUM(CASE WHEN v.member_id=? THEN 1 ELSE 0 END) AS viewer_voted
        FROM community_suggestions s
        LEFT JOIN community_suggestion_votes v ON v.suggestion_id=s.id
        WHERE s.status='approved'
        GROUP BY s.id
        ORDER BY vote_count DESC, s.created_at DESC
        LIMIT 100
        """,
        (viewer_id,),
    )
    suggestions = [
        {**row, "vote_count": int(row.get("vote_count") or 0), "viewer_voted": bool(row.get("viewer_voted"))}
        for row in rows
    ]
    return JSONResponse({"suggestions": suggestions}, headers={"Cache-Control": "no-store"})


@app.post("/api/community/suggestions")
async def submit_community_suggestion(request: Request) -> JSONResponse:
    member = require_session(request, SESSION_SECRET)
    data = _validate_suggestion_payload(await _read_json_limited(request, 4096))
    now = int(time.time())
    recent = db.fetch_one(
        "SELECT COUNT(*) AS total FROM community_suggestions WHERE author_id=? AND created_at>=?",
        (member["id"], now - 86400),
    )
    if int((recent or {}).get("total") or 0) >= 5:
        raise HTTPException(status_code=429, detail="You can submit up to five ideas every 24 hours.")
    suggestion_id = uuid.uuid4().hex
    db.execute(
        """
        INSERT INTO community_suggestions
            (id, author_id, title, details, status, created_at, updated_at)
        VALUES (?, ?, ?, ?, 'pending', ?, ?)
        """,
        (suggestion_id, member["id"], data["title"], data["details"], now, now),
    )
    await _broadcast({"kind": "idea", "ts": now})
    return JSONResponse({"ok": True, "id": suggestion_id, "status": "pending"}, status_code=201)


@app.post("/api/community/suggestions/{suggestion_id}/vote")
async def vote_for_community_suggestion(suggestion_id: str, request: Request) -> JSONResponse:
    member = require_session(request, SESSION_SECRET)
    if not re.fullmatch(r"[a-f0-9]{32}", suggestion_id):
        raise HTTPException(status_code=404, detail="Idea was not found.")
    suggestion = db.fetch_one(
        "SELECT id FROM community_suggestions WHERE id=? AND status='approved'",
        (suggestion_id,),
    )
    if not suggestion:
        raise HTTPException(status_code=404, detail="Idea was not found.")
    now = int(time.time())
    db.execute(
        """
        INSERT INTO community_suggestion_votes (suggestion_id, member_id, created_at)
        VALUES (?, ?, ?)
        ON CONFLICT (suggestion_id, member_id) DO NOTHING
        """,
        (suggestion_id, member["id"], now),
    )
    result = db.fetch_one(
        "SELECT COUNT(*) AS total FROM community_suggestion_votes WHERE suggestion_id=?",
        (suggestion_id,),
    )
    await _broadcast({"kind": "idea", "ts": now})
    return JSONResponse({"ok": True, "vote_count": int((result or {}).get("total") or 0), "voted": True})


@app.get("/api/staff/suggestions")
async def staff_community_suggestions(request: Request) -> JSONResponse:
    require_staff(request, SESSION_SECRET)
    rows = db.fetch_all(
        """
        SELECT id, title, details, status, created_at
        FROM community_suggestions
        WHERE status='pending'
        ORDER BY created_at ASC
        LIMIT 100
        """
    )
    return JSONResponse({"suggestions": rows}, headers={"Cache-Control": "no-store"})


@app.patch("/api/staff/suggestions/{suggestion_id}")
async def moderate_community_suggestion(suggestion_id: str, request: Request) -> JSONResponse:
    staff = require_staff(request, SESSION_SECRET)
    if not re.fullmatch(r"[a-f0-9]{32}", suggestion_id):
        raise HTTPException(status_code=404, detail="Idea was not found.")
    data = await _read_json_limited(request, 1024)
    status = data.get("status")
    if status not in ("approved", "rejected"):
        raise HTTPException(status_code=422, detail="Choose approve or reject.")
    suggestion = db.fetch_one(
        "SELECT id, status FROM community_suggestions WHERE id=?",
        (suggestion_id,),
    )
    if not suggestion:
        raise HTTPException(status_code=404, detail="Idea was not found.")
    now = int(time.time())
    db.execute(
        "UPDATE community_suggestions SET status=?, updated_at=? WHERE id=?",
        (status, now, suggestion_id),
    )
    db.execute(
        "INSERT INTO audit_logs (actor_id, action, target, meta_json, created_at) VALUES (?, ?, ?, ?, ?)",
        (staff["id"], "community_suggestion_moderated", suggestion_id, json.dumps({"from": suggestion["status"], "to": status}), now),
    )
    await _broadcast({"kind": "idea", "ts": now})
    return JSONResponse({"ok": True, "status": status})


@app.get("/api/staff/notice")
async def staff_site_notice(request: Request) -> JSONResponse:
    require_staff(request, SESSION_SECRET)
    notice = db.fetch_one("SELECT title, body, severity, active, updated_at FROM site_notices WHERE id=1")
    return JSONResponse({"notice": notice}, headers={"Cache-Control": "no-store"})


@app.patch("/api/staff/notice")
async def update_site_notice(request: Request) -> JSONResponse:
    staff = require_staff(request, SESSION_SECRET)
    data = await _read_json_limited(request, 8192)
    title = str(data.get("title") or "").strip()
    body = str(data.get("body") or "").strip()
    severity = data.get("severity")
    active = data.get("active")
    if not isinstance(active, bool) or severity not in ("info", "warning", "maintenance"):
        raise HTTPException(status_code=422, detail="Choose a valid notice type and visibility.")
    if active and (not title or not body):
        raise HTTPException(status_code=422, detail="An active notice needs a title and message.")
    if len(title) > 100 or len(body) > 500:
        raise HTTPException(status_code=422, detail="Notice titles are limited to 100 and messages to 500 characters.")
    now = int(time.time())
    db.execute(
        """
        INSERT INTO site_notices (id, title, body, severity, active, updated_by, updated_at)
        VALUES (1, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (id) DO UPDATE SET
            title=excluded.title,
            body=excluded.body,
            severity=excluded.severity,
            active=excluded.active,
            updated_by=excluded.updated_by,
            updated_at=excluded.updated_at
        """,
        (title, body, severity, int(active), staff["id"], now),
    )
    db.execute(
        "INSERT INTO audit_logs (actor_id, action, target, meta_json, created_at) VALUES (?, ?, ?, ?, ?)",
        (staff["id"], "site_notice_updated", "public_notice", json.dumps({"active": active, "severity": severity}), now),
    )
    await _broadcast({"kind": "notice", "ts": now})
    return JSONResponse({"ok": True, "active": active, "severity": severity})


def _push_quiet_now(preferences: Dict[str, Any], timestamp: Optional[int] = None) -> bool:
    start = str(preferences.get("quiet_start") or "")
    end = str(preferences.get("quiet_end") or "")
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", start) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", end) or start == end:
        return False
    current_time = datetime.fromtimestamp(timestamp or time.time(), timezone.utc).strftime("%H:%M")
    if start < end:
        return start <= current_time < end
    return current_time >= start or current_time < end


async def _deliver_push(row: Dict[str, Any], title: str, body: str, target_url: str) -> bool:
    if not (VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY and VAPID_CLAIMS_EMAIL):
        return False
    discord_id = str(row["discord_id"])
    url = target_url if target_url.startswith("/") and not target_url.startswith("//") else "/"
    payload = {"title": title[:80], "body": body[:240], "url": url}
    try:
        subscription = json.loads(row["subscription_json"])
        status = await asyncio.to_thread(send_push, subscription, payload, VAPID_PRIVATE_KEY, VAPID_CLAIMS_EMAIL)
        if status >= 400:
            raise RuntimeError(f"Push service returned HTTP {status}.")
    except WebPushException as exc:
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None)
        print(f"[webpush] Delivery failed for member {discord_id} (HTTP {status or 'unknown'}).")
        if status in (404, 410):
            db.execute("DELETE FROM push_subscriptions WHERE endpoint=?", (row["endpoint"],))
        db.execute(
            "INSERT INTO notification_history (discord_id, title, body, target_url, created_at, status) VALUES (?, ?, ?, ?, ?, 'failed')",
            (discord_id, payload["title"], payload["body"], url, int(time.time())),
        )
        return False
    except (RequestException, RuntimeError, ValueError, json.JSONDecodeError) as exc:
        print(f"[webpush] Delivery failed for member {discord_id}: {exc}")
        db.execute(
            "INSERT INTO notification_history (discord_id, title, body, target_url, created_at, status) VALUES (?, ?, ?, ?, ?, 'failed')",
            (discord_id, payload["title"], payload["body"], url, int(time.time())),
        )
        return False
    db.execute(
        "INSERT INTO notification_history (discord_id, title, body, target_url, created_at, status) VALUES (?, ?, ?, ?, ?, 'sent')",
        (discord_id, payload["title"], payload["body"], url, int(time.time())),
    )
    return True


async def _notify_matching_members(
    title: str,
    body: str,
    target_url: str,
    game: str = "",
    category: str = "",
    exclude_user: str = "",
    event: bool = False,
) -> None:
    if not (VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY and VAPID_CLAIMS_EMAIL):
        return
    rows = db.fetch_all(
        """
        SELECT push_subscriptions.endpoint, push_subscriptions.discord_id, push_subscriptions.subscription_json,
               member_preferences.games_json, member_preferences.muted_categories_json,
               member_preferences.event_reminders, member_preferences.quiet_start, member_preferences.quiet_end
        FROM push_subscriptions
        JOIN member_preferences ON member_preferences.discord_id=push_subscriptions.discord_id
        WHERE member_preferences.push_enabled=1
        LIMIT 2000
        """
    )
    eligible = []
    for row in rows:
        if str(row["discord_id"]) == exclude_user or _push_quiet_now(row):
            continue
        if event and not row.get("event_reminders"):
            continue
        try:
            games = json.loads(row.get("games_json") or '["SAB","MM2"]')
            muted = json.loads(row.get("muted_categories_json") or "[]")
        except json.JSONDecodeError as exc:
            print(f"[webpush] Invalid preferences for member {row['discord_id']}: {exc}")
            continue
        if game and game.upper() not in games:
            continue
        if category and category in muted:
            continue
        eligible.append(row)

    semaphore = asyncio.Semaphore(8)

    async def deliver(row: Dict[str, Any]) -> None:
        async with semaphore:
            await _deliver_push(row, title, body, target_url)

    await asyncio.gather(*(deliver(row) for row in eligible))


@app.get("/api/me/notifications")
async def member_notifications(request: Request) -> JSONResponse:
    user = require_session(request, SESSION_SECRET)
    preferences = db.fetch_one("SELECT * FROM member_preferences WHERE discord_id=?", (user["id"],))
    history = db.fetch_all(
        "SELECT title, body, target_url, created_at, status FROM notification_history WHERE discord_id=? ORDER BY created_at DESC LIMIT 50",
        (user["id"],),
    )
    subscriptions = db.fetch_one(
        "SELECT COUNT(*) AS count FROM push_subscriptions WHERE discord_id=?",
        (user["id"],),
    )
    return JSONResponse(
        {
            "push_enabled": bool(preferences and preferences.get("push_enabled")),
            "games": json.loads(preferences.get("games_json") or '["SAB","MM2"]') if preferences else ["SAB", "MM2"],
            "muted_categories": json.loads(preferences.get("muted_categories_json") or "[]") if preferences else [],
            "event_reminders": bool(preferences and preferences.get("event_reminders")),
            "quiet_start": preferences.get("quiet_start", "") if preferences else "",
            "quiet_end": preferences.get("quiet_end", "") if preferences else "",
            "subscription_count": int(subscriptions.get("count") or 0) if subscriptions else 0,
            "history": history,
        },
        headers={"Cache-Control": "no-store"},
    )


@app.patch("/api/me/notifications")
async def update_member_notifications(request: Request) -> JSONResponse:
    user = require_session(request, SESSION_SECRET)
    data = await _read_json_limited(request, 16_384)
    push_enabled = data.get("push_enabled", False)
    event_reminders = data.get("event_reminders", True)
    games = data.get("games", ["SAB", "MM2"])
    muted = data.get("muted_categories", [])
    quiet_start = str(data.get("quiet_start") or "")
    quiet_end = str(data.get("quiet_end") or "")
    valid_categories = {"pets", "weapons", "collectibles", "currency", "other"}
    if not isinstance(push_enabled, bool) or not isinstance(event_reminders, bool):
        raise HTTPException(status_code=422, detail="Choose valid notification settings.")
    if not isinstance(games, list) or not games or any(game not in ("SAB", "MM2") for game in games):
        raise HTTPException(status_code=422, detail="Select at least one supported game.")
    if not isinstance(muted, list) or any(category not in valid_categories for category in muted):
        raise HTTPException(status_code=422, detail="Choose valid listing categories.")
    if any(value and not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value) for value in (quiet_start, quiet_end)):
        raise HTTPException(status_code=422, detail="Quiet hours must use UTC time in HH:MM format.")
    if push_enabled:
        subscription = db.fetch_one("SELECT endpoint FROM push_subscriptions WHERE discord_id=? LIMIT 1", (user["id"],))
        if not subscription:
            raise HTTPException(status_code=409, detail="Enable browser notifications on this device first.")
        if not (VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY and VAPID_CLAIMS_EMAIL):
            raise HTTPException(status_code=503, detail="Browser push is not configured on the server yet.")
    db.execute(
        """
        UPDATE member_preferences
        SET push_enabled=?, games_json=?, muted_categories_json=?, event_reminders=?,
            quiet_start=?, quiet_end=?, updated_at=?
        WHERE discord_id=?
        """,
        (int(push_enabled), json.dumps(sorted(set(games))), json.dumps(sorted(set(muted))), int(event_reminders), quiet_start, quiet_end, int(time.time()), user["id"]),
    )
    return JSONResponse({"ok": True})


@app.post("/api/push/subscribe")
async def create_push_subscription(request: Request) -> JSONResponse:
    user = require_session(request, SESSION_SECRET)
    if not (VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY and VAPID_CLAIMS_EMAIL):
        raise HTTPException(status_code=503, detail="Browser push is not configured on the server yet.")
    data = await _read_json_limited(request, 16_384)
    try:
        subscription = validate_subscription(data)
    except PushSubscriptionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    now = int(time.time())
    db.execute(
        """
        INSERT INTO push_subscriptions (endpoint, discord_id, subscription_json, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT (endpoint) DO UPDATE SET
            discord_id=excluded.discord_id,
            subscription_json=excluded.subscription_json,
            updated_at=excluded.updated_at
        """,
        (subscription["endpoint"], user["id"], json.dumps(subscription, separators=(",", ":")), now, now),
    )
    db.execute("UPDATE member_preferences SET updated_at=? WHERE discord_id=?", (now, user["id"]))
    return JSONResponse({"ok": True}, status_code=201)


@app.delete("/api/push/subscribe")
async def delete_push_subscription(request: Request) -> JSONResponse:
    user = require_session(request, SESSION_SECRET)
    data = await _read_json_limited(request, 4096)
    endpoint = data.get("endpoint")
    if not isinstance(endpoint, str) or len(endpoint) > 2048:
        raise HTTPException(status_code=422, detail="Choose a valid browser subscription.")
    db.execute("DELETE FROM push_subscriptions WHERE discord_id=? AND endpoint=?", (user["id"], endpoint))
    remaining = db.fetch_one("SELECT endpoint FROM push_subscriptions WHERE discord_id=? LIMIT 1", (user["id"],))
    if not remaining:
        db.execute(
            "UPDATE member_preferences SET push_enabled=0, updated_at=? WHERE discord_id=?",
            (int(time.time()), user["id"]),
        )
    return JSONResponse({"ok": True})


@app.post("/api/push/test")
async def send_test_push(request: Request) -> JSONResponse:
    user = require_session(request, SESSION_SECRET)
    if not (VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY and VAPID_CLAIMS_EMAIL):
        raise HTTPException(status_code=503, detail="Browser push is not configured on the server yet.")
    rows = db.fetch_all(
        "SELECT endpoint, discord_id, subscription_json FROM push_subscriptions WHERE discord_id=?",
        (user["id"],),
    )
    if not rows:
        raise HTTPException(status_code=409, detail="Enable notifications on this browser first.")
    delivered = 0
    for row in rows:
        delivered += int(await _deliver_push(row, "KINGONS test alert", "Browser notifications are connected.", "/?view=trades"))
    if not delivered:
        raise HTTPException(status_code=502, detail="The push service did not accept the test alert. Check server logs.")
    return JSONResponse({"ok": True, "delivered": delivered})


def _require_discord_oauth() -> None:
    if not all((DISCORD_OAUTH_CLIENT_ID, DISCORD_OAUTH_CLIENT_SECRET, DISCORD_OAUTH_REDIRECT_URI)):
        raise HTTPException(status_code=503, detail="Discord sign-in is not configured.")
    if len(SESSION_SECRET) < 32:
        raise HTTPException(status_code=503, detail="Secure website sessions are not configured.")
    if not DISCORD_TOKEN or not DISCORD_GUILD_ID.isdigit():
        raise HTTPException(status_code=503, detail="Automatic Discord server joining is not configured.")


async def _add_oauth_user_to_guild(session: aiohttp.ClientSession, access_token: str, discord_id: str) -> None:
    url = f"https://discord.com/api/v10/guilds/{DISCORD_GUILD_ID}/members/{discord_id}"
    async with session.put(
        url,
        headers={"Authorization": f"Bot {DISCORD_TOKEN}"},
        json={"access_token": access_token},
    ) as response:
        if response.status not in (201, 204):
            print(f"[oauth] Automatic guild join returned HTTP {response.status}.")
            raise HTTPException(
                status_code=502,
                detail="Discord couldn't add you to the KINGONS server. Please use the Join Discord link and try signing in again.",
            )


@app.get("/auth/discord", name="discord_oauth_start")
async def discord_oauth_start(request: Request) -> RedirectResponse:
    _require_discord_oauth()
    state = secrets.token_urlsafe(32)
    query = urlencode(
        {
            "client_id": DISCORD_OAUTH_CLIENT_ID,
            "redirect_uri": DISCORD_OAUTH_REDIRECT_URI,
            "response_type": "code",
            "scope": "identify guilds.members.read guilds.join",
            "state": state,
        }
    )
    response = RedirectResponse(f"https://discord.com/oauth2/authorize?{query}", status_code=302)
    response.set_cookie(
        "kingons_oauth_state",
        state,
        max_age=600,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="lax",
        path="/auth/discord/callback",
    )
    return response


@app.get("/auth/discord/callback", name="discord_oauth_callback")
async def discord_oauth_callback(request: Request) -> RedirectResponse:
    _require_discord_oauth()
    supplied_state = request.query_params.get("state", "")
    cookie_state = request.cookies.get("kingons_oauth_state", "")
    code = request.query_params.get("code", "")
    if not supplied_state or not cookie_state or not hmac.compare_digest(supplied_state, cookie_state):
        raise HTTPException(status_code=400, detail="Discord sign-in state did not match. Please try again.")
    if not code:
        raise HTTPException(status_code=400, detail="Discord did not return an authorization code.")

    timeout = aiohttp.ClientTimeout(total=10)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                "https://discord.com/api/v10/oauth2/token",
                data={
                    "client_id": DISCORD_OAUTH_CLIENT_ID,
                    "client_secret": DISCORD_OAUTH_CLIENT_SECRET,
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": DISCORD_OAUTH_REDIRECT_URI,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            ) as response:
                if response.status >= 400:
                    raise HTTPException(status_code=502, detail="Discord could not complete sign-in. Please retry.")
                token_data = await response.json()
            access_token = token_data.get("access_token")
            if not isinstance(access_token, str) or not access_token:
                raise HTTPException(status_code=502, detail="Discord returned an invalid sign-in response.")
            authorization = {"Authorization": f"Bearer {access_token}"}
            async with session.get("https://discord.com/api/v10/users/@me", headers=authorization) as response:
                if response.status >= 400:
                    raise HTTPException(status_code=502, detail="Discord could not verify your account.")
                discord_user = await response.json()

            discord_id = str(discord_user.get("id") or "")
            if not discord_id.isdigit():
                raise HTTPException(status_code=502, detail="Discord returned an invalid account identifier.")
            await _add_oauth_user_to_guild(session, access_token, discord_id)

            staff = False
            if DISCORD_GUILD_ID.isdigit() and DISCORD_STAFF_ROLE_ID.isdigit():
                member_url = f"https://discord.com/api/v10/users/@me/guilds/{DISCORD_GUILD_ID}/member"
                async with session.get(member_url, headers=authorization) as response:
                    if response.status == 200:
                        member = await response.json()
                        staff = DISCORD_STAFF_ROLE_ID in [str(role) for role in member.get("roles", [])]
                    elif response.status not in (403, 404):
                        print(f"[oauth] Guild membership check returned HTTP {response.status}.")
    except HTTPException:
        raise
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        raise HTTPException(status_code=502, detail="Discord sign-in is temporarily unavailable.") from exc

    username = str(discord_user.get("username") or "Member")[:64]
    display_name = str(discord_user.get("global_name") or username)[:64]
    avatar_hash = str(discord_user.get("avatar") or "")[:128]
    now = int(time.time())
    db.execute(
        """
        INSERT INTO member_profiles (discord_id, username, display_name, avatar_hash, public_profile, accent_color, created_at, updated_at)
        VALUES (?, ?, ?, ?, 0, 'violet', ?, ?)
        ON CONFLICT (discord_id) DO UPDATE SET
            username=excluded.username,
            display_name=excluded.display_name,
            avatar_hash=excluded.avatar_hash,
            updated_at=excluded.updated_at
        """,
        (discord_id, username, display_name, avatar_hash, now, now),
    )
    db.execute(
        """
        INSERT INTO member_preferences (discord_id, created_at, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT (discord_id) DO NOTHING
        """,
        (discord_id, now, now),
    )

    session_value = encode_session(
        {
            "id": discord_id,
            "username": username,
            "display_name": display_name,
            "avatar": avatar_hash,
            "staff": staff,
        },
        SESSION_SECRET,
        expires_in=SESSION_TTL_SECONDS,
        now=now,
    )
    response = RedirectResponse("/?signed-in=1", status_code=303)
    response.set_cookie(
        SESSION_COOKIE,
        session_value,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="lax",
        path="/",
    )
    response.delete_cookie("kingons_oauth_state", path="/auth/discord/callback")
    return response


@app.post("/auth/logout")
async def logout() -> JSONResponse:
    response = JSONResponse({"ok": True})
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, samesite="lax")
    return response


@app.get("/api/me")
async def current_member(request: Request) -> JSONResponse:
    user = require_session(request, SESSION_SECRET)
    profile = db.fetch_one("SELECT * FROM member_profiles WHERE discord_id=?", (user["id"],))
    preferences = db.fetch_one("SELECT * FROM member_preferences WHERE discord_id=?", (user["id"],))
    return JSONResponse(
        {
            "id": user["id"],
            "username": user["username"],
            "display_name": user["display_name"],
            "avatar_url": f"https://cdn.discordapp.com/avatars/{user['id']}/{user['avatar']}.png" if user.get("avatar") else "",
            "staff": bool(user.get("staff")),
            "public_profile": bool(profile and profile.get("public_profile")),
            "accent_color": profile.get("accent_color", "violet") if profile else "violet",
            "notifications": {
                "push_enabled": bool(preferences and preferences.get("push_enabled")),
                "games": json.loads(preferences.get("games_json") or '["SAB","MM2"]') if preferences else ["SAB", "MM2"],
                "event_reminders": bool(preferences.get("event_reminders")) if preferences else True,
            },
        }
    )


@app.patch("/api/me/profile")
async def update_member_profile(request: Request) -> JSONResponse:
    user = require_session(request, SESSION_SECRET)
    try:
        data = await request.json()
    except (ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail="Send valid JSON profile settings.") from exc
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Send valid JSON profile settings.")
    public_profile = data.get("public_profile")
    accent_color = data.get("accent_color")
    if not isinstance(public_profile, bool):
        raise HTTPException(status_code=422, detail="Choose whether your profile is public.")
    if accent_color not in ("violet", "mint", "gold", "rose"):
        raise HTTPException(status_code=422, detail="Choose a supported profile accent.")
    db.execute(
        "UPDATE member_profiles SET public_profile=?, accent_color=?, updated_at=? WHERE discord_id=?",
        (int(public_profile), accent_color, int(time.time()), user["id"]),
    )
    return JSONResponse({"ok": True, "public_profile": public_profile, "accent_color": accent_color})


@app.get("/api/members/{discord_id}")
async def public_member_profile(discord_id: str) -> JSONResponse:
    if not discord_id.isdigit():
        raise HTTPException(status_code=404, detail="Member profile was not found.")
    profile = db.fetch_one(
        "SELECT discord_id, username, display_name, avatar_hash, accent_color FROM member_profiles WHERE discord_id=? AND public_profile=1",
        (discord_id,),
    )
    if not profile:
        raise HTTPException(status_code=404, detail="Member profile was not found.")
    rows = db.fetch_all(
        """
        SELECT trades.*, 1 AS public_profile
        FROM trades
        WHERE user_id=? AND status='active'
        ORDER BY updated_at DESC, created_at DESC
        LIMIT 50
        """,
        (discord_id,),
    )
    guild_id = str(hub_bot.CFG.get("discord", {}).get("guild_id", ""))
    return JSONResponse(
        {
            "profile": {
                "id": profile["discord_id"],
                "username": profile["username"],
                "display_name": profile["display_name"],
                "avatar_url": f"https://cdn.discordapp.com/avatars/{profile['discord_id']}/{profile['avatar_hash']}.png" if profile["avatar_hash"] else "",
                "accent_color": profile["accent_color"],
            },
            "trades": [_public_trade_row(row, guild_id) for row in rows],
        }
    )


@app.get("/api/me/export")
async def export_member_data(request: Request) -> JSONResponse:
    user = require_session(request, SESSION_SECRET)
    profile = db.fetch_one("SELECT * FROM member_profiles WHERE discord_id=?", (user["id"],))
    preferences = db.fetch_one("SELECT * FROM member_preferences WHERE discord_id=?", (user["id"],))
    trades = db.fetch_all(
        "SELECT id, game, offering, wanting, category, notes, status, created_at, updated_at, expires_at FROM trades WHERE user_id=?",
        (user["id"],),
    )
    reports = db.fetch_all(
        "SELECT id, target_id, reason, status, created_at FROM reports WHERE reporter_id=?",
        (user["id"],),
    )
    suggestions = db.fetch_all(
        "SELECT id, title, details, status, created_at, updated_at FROM community_suggestions WHERE author_id=?",
        (user["id"],),
    )
    suggestion_votes = db.fetch_all(
        "SELECT suggestion_id, created_at FROM community_suggestion_votes WHERE member_id=?",
        (user["id"],),
    )
    response = JSONResponse(
        {
            "exported_at": int(time.time()),
            "account": {"id": user["id"], "username": user["username"], "display_name": user["display_name"]},
            "profile": profile,
            "preferences": preferences,
            "trades": trades,
            "reports": reports,
            "suggestions": suggestions,
            "suggestion_votes": suggestion_votes,
        },
        headers={"Cache-Control": "no-store", "Content-Disposition": 'attachment; filename="kingons-account-export.json"'},
    )
    return response


@app.delete("/api/me")
async def delete_member_data(request: Request) -> JSONResponse:
    user = require_session(request, SESSION_SECRET)
    discord_id = user["id"]
    db.execute(
        "DELETE FROM listing_images WHERE trade_id IN (SELECT id FROM trades WHERE user_id=? AND source='website')",
        (discord_id,),
    )
    db.execute("DELETE FROM trades WHERE user_id=? AND source='website'", (discord_id,))
    db.execute("DELETE FROM reports WHERE reporter_id=?", (discord_id,))
    db.execute(
        """
        DELETE FROM community_suggestion_votes
        WHERE member_id=? OR suggestion_id IN (
            SELECT id FROM community_suggestions WHERE author_id=?
        )
        """,
        (discord_id, discord_id),
    )
    db.execute("DELETE FROM community_suggestions WHERE author_id=?", (discord_id,))
    db.execute("DELETE FROM vouches WHERE target_user_id=? OR voucher_user_id=?", (discord_id, discord_id))
    db.execute("DELETE FROM watchlist WHERE user_id=?", (discord_id,))
    db.execute("DELETE FROM push_subscriptions WHERE discord_id=?", (discord_id,))
    db.execute("DELETE FROM notification_history WHERE discord_id=?", (discord_id,))
    db.execute("DELETE FROM member_preferences WHERE discord_id=?", (discord_id,))
    db.execute("DELETE FROM member_profiles WHERE discord_id=?", (discord_id,))
    response = JSONResponse({"ok": True, "discord_server_records_retained": True})
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, samesite="lax")
    return response


async def _notify_member(discord_id: str, title: str, body: str, target_url: str) -> None:
    if not (VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY and VAPID_CLAIMS_EMAIL):
        return
    rows = db.fetch_all(
        """
        SELECT push_subscriptions.endpoint, push_subscriptions.discord_id, push_subscriptions.subscription_json,
               member_preferences.quiet_start, member_preferences.quiet_end
        FROM push_subscriptions
        JOIN member_preferences ON member_preferences.discord_id=push_subscriptions.discord_id
        WHERE push_subscriptions.discord_id=? AND member_preferences.push_enabled=1
        """,
        (discord_id,),
    )
    for row in rows:
        if not _push_quiet_now(row):
            await _deliver_push(row, title, body, target_url)


@app.get("/api/me/reports")
async def member_reports(request: Request) -> JSONResponse:
    user = require_session(request, SESSION_SECRET)
    reports = db.fetch_all(
        "SELECT id, reason, status, created_at FROM reports WHERE reporter_id=? ORDER BY created_at DESC LIMIT 50",
        (user["id"],),
    )
    return JSONResponse({"reports": reports}, headers={"Cache-Control": "no-store"})


@app.get("/api/staff/reports")
async def staff_reports(request: Request) -> JSONResponse:
    require_staff(request, SESSION_SECRET)
    reports = db.fetch_all(
        "SELECT id, reporter_id, target_id, reason, proof_url, status, created_at FROM reports ORDER BY created_at DESC LIMIT 100"
    )
    return JSONResponse({"reports": reports}, headers={"Cache-Control": "no-store"})


@app.get("/api/staff/bot-activity")
async def staff_bot_activity(request: Request) -> JSONResponse:
    require_staff(request, SESSION_SECRET)
    try:
        saved = hub_bot.load_saved_bot_activity()
    except ValueError as exc:
        raise HTTPException(status_code=500, detail="Saved bot activity settings are invalid.") from exc
    settings = saved[0] if saved else {"type": "playing", "text": "", "url": ""}
    return JSONResponse({"activity": settings}, headers={"Cache-Control": "no-store"})


@app.patch("/api/staff/bot-activity")
async def update_staff_bot_activity(request: Request) -> JSONResponse:
    staff = require_staff(request, SESSION_SECRET)
    if not hub_bot.bot.is_ready():
        raise HTTPException(status_code=503, detail="The Discord bot is not connected yet.")
    data = await _read_json_limited(request, 4096)
    activity_type = str(data.get("type") or "").strip().lower()
    text = str(data.get("text") or "").strip()
    stream_url = str(data.get("url") or "").strip()
    try:
        settings = await hub_bot.save_bot_activity(activity_type, text, stream_url)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    now = int(time.time())
    db.execute(
        "INSERT INTO audit_logs (actor_id, action, target, meta_json, created_at) VALUES (?, ?, ?, ?, ?)",
        (staff["id"], "bot_activity_updated", "bot", json.dumps(settings), now),
    )
    return JSONResponse({"ok": True, "activity": settings})


@app.patch("/api/staff/reports/{report_id}")
async def update_report_status(report_id: int, request: Request, background_tasks: BackgroundTasks) -> JSONResponse:
    staff = require_staff(request, SESSION_SECRET)
    data = await _read_json_limited(request, 4096)
    status = data.get("status")
    if status not in ("open", "reviewing", "resolved", "dismissed"):
        raise HTTPException(status_code=422, detail="Choose a valid report status.")
    report = db.fetch_one("SELECT id, reporter_id, status FROM reports WHERE id=?", (report_id,))
    if not report:
        raise HTTPException(status_code=404, detail="Report was not found.")
    now = int(time.time())
    db.execute("UPDATE reports SET status=? WHERE id=?", (status, report_id))
    db.execute(
        "INSERT INTO audit_logs (actor_id, action, target, meta_json, created_at) VALUES (?, ?, ?, ?, ?)",
        (staff["id"], "report_status_updated", str(report_id), json.dumps({"from": report["status"], "to": status}), now),
    )
    background_tasks.add_task(
        _notify_member,
        str(report["reporter_id"]),
        "Your KINGONS report was updated",
        f"Status: {status}. Sign in to view your report status.",
        "/?account=1",
    )
    await _broadcast({"kind": "report", "ts": now})
    return JSONResponse({"ok": True, "status": status})


@app.get("/api/staff/trades")
async def staff_trades(request: Request) -> JSONResponse:
    require_staff(request, SESSION_SECRET)
    rows = db.fetch_all(
        """
        SELECT id, username, user_id, game, offering, wanting, status, created_at, updated_at, expires_at
        FROM trades WHERE source='website'
        ORDER BY created_at DESC LIMIT 100
        """
    )
    return JSONResponse({"trades": rows}, headers={"Cache-Control": "no-store"})


@app.patch("/api/staff/trades/{trade_id}")
async def moderate_website_trade(trade_id: str, request: Request) -> JSONResponse:
    staff = require_staff(request, SESSION_SECRET)
    data = await _read_json_limited(request, 4096)
    status = data.get("status")
    if status not in ("active", "completed", "hidden"):
        raise HTTPException(status_code=422, detail="Choose a valid listing moderation action.")
    trade = db.fetch_one("SELECT id, status FROM trades WHERE id=? AND source='website'", (trade_id,))
    if not trade:
        raise HTTPException(status_code=404, detail="Website listing was not found.")
    now = int(time.time())
    db.execute("UPDATE trades SET status=?, updated_at=? WHERE id=?", (status, now, trade_id))
    db.execute(
        "INSERT INTO audit_logs (actor_id, action, target, meta_json, created_at) VALUES (?, ?, ?, ?, ?)",
        (staff["id"], "website_listing_moderated", trade_id, json.dumps({"from": trade["status"], "to": status}), now),
    )
    await _broadcast({"kind": "trade", "ts": now})
    return JSONResponse({"ok": True, "status": status})


def _http_url(value: Any) -> str:
    url = str(value or "").strip()
    parsed = urlsplit(url)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return url
    return ""


def _discord_link(guild_id: str, channel_id: str, message_id: Optional[str] = None) -> str:
    if not re.fullmatch(r"\d+", guild_id) or not re.fullmatch(r"\d+", channel_id):
        return ""
    path = f"https://discord.com/channels/{guild_id}/{channel_id}"
    if message_id and re.fullmatch(r"\d+", str(message_id)):
        path += f"/{message_id}"
    return path


def _verify_signature(raw_body: bytes, sig_header: Optional[str]) -> bool:
    if not BOT_SYNC_SECRET:
        return True
    if not sig_header:
        return False
    expected = hmac.new(BOT_SYNC_SECRET.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig_header.strip())


async def _read_json_limited(request: Request, max_bytes: int) -> Dict[str, Any]:
    content_length = request.headers.get("content-length", "")
    if content_length.isdigit() and int(content_length) > max_bytes:
        raise HTTPException(status_code=413, detail="Request is too large.")
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > max_bytes:
            raise HTTPException(status_code=413, detail="Request is too large.")
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail="Send valid JSON listing data.") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Send valid JSON listing data.")
    return payload


def _process_listing_image(data_url: str) -> bytes:
    if not isinstance(data_url, str) or len(data_url) > MAX_LISTING_IMAGE_BYTES * 2:
        raise HTTPException(status_code=413, detail="Each screenshot must be at most 2 MB.")
    header, separator, encoded = data_url.partition(",")
    declared_type = header.removeprefix("data:").removesuffix(";base64")
    if not separator or declared_type not in ("image/png", "image/jpeg", "image/webp"):
        raise HTTPException(status_code=415, detail="Screenshots must be PNG, JPEG, or WebP images.")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="A screenshot could not be decoded.") from exc
    if not raw or len(raw) > MAX_LISTING_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="Each screenshot must be at most 2 MB.")
    try:
        with Image.open(io.BytesIO(raw)) as image:
            actual_type = Image.MIME.get(image.format or "")
            if actual_type != declared_type:
                raise HTTPException(status_code=415, detail="Screenshot file type does not match its contents.")
            if image.width < 1 or image.height < 1 or image.width * image.height > 24_000_000:
                raise HTTPException(status_code=413, detail="Screenshot dimensions are too large.")
            image.verify()
        with Image.open(io.BytesIO(raw)) as image:
            image = ImageOps.exif_transpose(image)
            image.thumbnail((1280, 1280))
            output = io.BytesIO()
            image.convert("RGBA" if "A" in image.getbands() else "RGB").save(
                output,
                format="WEBP",
                quality=82,
                method=6,
            )
            return output.getvalue()
    except HTTPException:
        raise
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise HTTPException(status_code=415, detail="The screenshot is not a supported image.") from exc


def _validate_listing_payload(data: Dict[str, Any]) -> Dict[str, Any]:
    game = str(data.get("game") or "").strip().upper()
    offering = str(data.get("offering") or "").strip()
    wanting = str(data.get("wanting") or "").strip()
    notes = str(data.get("notes") or "").strip()
    category = str(data.get("category") or "").strip().lower()
    expiry = data.get("expires_in_hours", 24)
    if game not in ("SAB", "MM2"):
        raise HTTPException(status_code=422, detail="Choose SAB or MM2.")
    if not offering or len(offering) > 120 or not wanting or len(wanting) > 120:
        raise HTTPException(status_code=422, detail="Offering and wanted items must each contain 1–120 characters.")
    if len(notes) > 1000:
        raise HTTPException(status_code=422, detail="Notes must be 1,000 characters or fewer.")
    if category not in ("pets", "weapons", "collectibles", "currency", "other"):
        raise HTTPException(status_code=422, detail="Choose a valid item category.")
    if isinstance(expiry, bool) or not isinstance(expiry, int) or expiry not in (6, 12, 24, 48, 72):
        raise HTTPException(status_code=422, detail="Choose a listing duration of 6, 12, 24, 48, or 72 hours.")
    images = data.get("images", [])
    if not isinstance(images, list) or len(images) > 3:
        raise HTTPException(status_code=422, detail="Add no more than three screenshots.")
    return {
        "game": game,
        "offering": offering,
        "wanting": wanting,
        "notes": notes,
        "category": category,
        "expires_in_hours": expiry,
        "images": [_process_listing_image(image) for image in images],
    }


_PUBLIC_AUDIT_LABELS = {
    "giveaway_created": "A new giveaway was posted",
    "giveaway_scheduled": "A giveaway was scheduled",
    "giveaway_started": "A scheduled giveaway is now live",
    "giveaway_ended": "A giveaway has ended",
    "giveaway_rerolled": "A giveaway result was updated",
}


def _public_activity_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [
        {"action": _PUBLIC_AUDIT_LABELS[row["action"]], "created_at": row["created_at"]}
        for row in rows
        if row.get("action") in _PUBLIC_AUDIT_LABELS
    ]


def _public_giveaway_row(row: Dict[str, Any], guild_id: str) -> Dict[str, Any]:
    channel_id = str(row.get("channel_id") or "")
    if not guild_id and channel_id.isdigit():
        channel = hub_bot.bot.get_channel(int(channel_id))
        if channel and getattr(channel, "guild", None):
            guild_id = str(channel.guild.id)
    entries = json.loads(row.get("entries_json") or "[]")
    winners = json.loads(row.get("winners_json") or "[]")
    return {
        "message_id": str(row["message_id"]),
        "game": row["game"],
        "prize": row["prize"],
        "image_url": row.get("image_url"),
        "winners_count": row["winners_count"],
        "winner_count_announced": len(winners),
        "starts_at": row["starts_at"],
        "ends_at": row["ends_at"],
        "status": row["status"],
        "booster_mult": row.get("booster_mult") or 1,
        "entries_count": len(entries),
        "created_at": row.get("created_at") or 0,
        "updated_at": row["updated_at"],
        "discord_url": _discord_link(guild_id, channel_id, str(row["message_id"])),
    }


def _public_trade_row(row: Dict[str, Any], guild_id: str) -> Dict[str, Any]:
    image_ids = json.loads(row.get("images_json") or "[]")
    images = [
        f"/media/listings/{image_id}"
        for image_id in image_ids
        if isinstance(image_id, str) and re.fullmatch(r"[a-f0-9]{32}", image_id)
    ] if isinstance(image_ids, list) else []
    is_public_profile = bool(row.get("public_profile"))
    user_id = str(row.get("user_id") or "")
    return {
        "id": str(row.get("id") or row["message_id"]),
        "message_id": str(row["message_id"]),
        "username": row["username"],
        "game": row["game"],
        "offering": row["offering"],
        "wanting": row["wanting"],
        "category": row.get("category") or "other",
        "notes": row.get("notes") or "",
        "images": images,
        "status": row["status"],
        "created_at": row["created_at"],
        "expires_at": row["expires_at"],
        "last_bump": row["last_bump"],
        "updated_at": row.get("updated_at") or row.get("last_bump") or row["created_at"],
        "source": row.get("source") or "discord",
        "profile_id": user_id if is_public_profile else "",
        "contact_url": f"https://discord.com/users/{user_id}" if row.get("source") == "website" and user_id.isdigit() else "",
        "discord_url": _discord_link(guild_id, str(row["channel_id"]), str(row["message_id"])),
    }


def _normalize_listing_text(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").casefold()).strip()


def _expire_due_trades(now: Optional[int] = None) -> int:
    timestamp = int(time.time()) if now is None else now
    due = db.fetch_all("SELECT id FROM trades WHERE status='active' AND expires_at<=?", (timestamp,))
    if not due:
        return 0
    db.execute(
        "UPDATE trades SET status='expired', updated_at=? WHERE status='active' AND expires_at<=?",
        (timestamp, timestamp),
    )
    return len(due)


def _find_duplicate_listing(user_id: str, values: Dict[str, Any], exclude_id: str = "") -> Optional[Dict[str, Any]]:
    rows = db.fetch_all(
        "SELECT id, offering, wanting FROM trades WHERE user_id=? AND game=? AND status='active'",
        (user_id, values["game"]),
    )
    offering = _normalize_listing_text(values["offering"])
    wanting = _normalize_listing_text(values["wanting"])
    for row in rows:
        if str(row["id"]) == exclude_id:
            continue
        if _normalize_listing_text(row["offering"]) == offering and _normalize_listing_text(row["wanting"]) == wanting:
            return row
    return None


def _save_listing_images(trade_id: str, images: List[bytes]) -> List[str]:
    image_ids = []
    now = int(time.time())
    for image_data in images:
        image_id = uuid.uuid4().hex
        db.execute(
            "INSERT INTO listing_images (id, trade_id, image_data, content_type, created_at) VALUES (?, ?, ?, 'image/webp', ?)",
            (image_id, trade_id, image_data, now),
        )
        image_ids.append(image_id)
    return image_ids


@app.get("/media/listings/{image_id}")
async def listing_image(image_id: str) -> Response:
    if not re.fullmatch(r"[a-f0-9]{32}", image_id):
        raise HTTPException(status_code=404, detail="Image was not found.")
    row = db.fetch_one(
        """
        SELECT listing_images.image_data
        FROM listing_images
        JOIN trades ON trades.id = listing_images.trade_id
        WHERE listing_images.id=? AND trades.status != 'hidden'
        """,
        (image_id,),
    )
    if not row:
        raise HTTPException(status_code=404, detail="Image was not found.")
    return Response(
        content=row["image_data"],
        media_type="image/webp",
        headers={"Cache-Control": "public, max-age=3600", "X-Content-Type-Options": "nosniff"},
    )


@app.get("/api/me/trades")
async def member_trades(request: Request) -> JSONResponse:
    user = require_session(request, SESSION_SECRET)
    _expire_due_trades()
    rows = db.fetch_all(
        "SELECT *, 0 AS public_profile FROM trades WHERE user_id=? ORDER BY created_at DESC LIMIT 100",
        (user["id"],),
    )
    guild_id = str(hub_bot.CFG.get("discord", {}).get("guild_id", ""))
    return JSONResponse({"trades": [_public_trade_row(row, guild_id) for row in rows]})


@app.post("/api/trades")
async def create_website_trade(request: Request, background_tasks: BackgroundTasks) -> JSONResponse:
    user = require_session(request, SESSION_SECRET)
    _expire_due_trades()
    data = await _read_json_limited(request, MAX_LISTING_BODY_BYTES)
    values = _validate_listing_payload(data)
    if duplicate := _find_duplicate_listing(user["id"], values):
        raise HTTPException(status_code=409, detail="A matching active listing is already posted. Review your listings before creating another.")

    now = int(time.time())
    trade_id = f"web_{uuid.uuid4().hex}"
    image_ids = _save_listing_images(trade_id, values["images"])
    expires_at = now + values["expires_in_hours"] * 3600
    db.execute(
        """
        INSERT INTO trades
        (id, message_id, channel_id, user_id, username, trusted, game, offering, wanting, private_server_link, status,
         last_bump, created_at, expires_at, category, notes, images_json, updated_at, source)
        VALUES (?, ?, '0', ?, ?, 0, ?, ?, ?, NULL, 'active', ?, ?, ?, ?, ?, ?, ?, 'website')
        """,
        (
            trade_id,
            trade_id,
            user["id"],
            str(user.get("display_name") or user["username"]),
            values["game"],
            values["offering"],
            values["wanting"],
            now,
            now,
            expires_at,
            values["category"],
            values["notes"],
            json.dumps(image_ids),
            now,
        ),
    )
    row = db.fetch_one(
        "SELECT trades.*, member_profiles.public_profile AS public_profile FROM trades LEFT JOIN member_profiles ON member_profiles.discord_id=trades.user_id WHERE trades.id=?",
        (trade_id,),
    )
    await _broadcast({"kind": "trade", "ts": now})
    background_tasks.add_task(
        _notify_matching_members,
        f"New {values['game']} trade listing",
        f"{values['offering']} · looking for {values['wanting']}",
        "/?view=trades",
        game=values["game"],
        category=values["category"],
        exclude_user=user["id"],
    )
    return JSONResponse({"trade": _public_trade_row(row, "")}, status_code=201)


@app.patch("/api/trades/{trade_id}")
async def update_website_trade(trade_id: str, request: Request) -> JSONResponse:
    user = require_session(request, SESSION_SECRET)
    current = db.fetch_one(
        "SELECT * FROM trades WHERE id=? AND user_id=? AND source='website'",
        (trade_id, user["id"]),
    )
    if not current:
        raise HTTPException(status_code=404, detail="Website listing was not found.")
    if current["status"] not in ("active", "expired"):
        raise HTTPException(status_code=409, detail="Only active or expired listings can be edited.")
    data = await _read_json_limited(request, MAX_LISTING_BODY_BYTES)
    values = _validate_listing_payload(data)
    if duplicate := _find_duplicate_listing(user["id"], values, exclude_id=trade_id):
        raise HTTPException(status_code=409, detail="A matching active listing is already posted.")

    now = int(time.time())
    image_ids = json.loads(current.get("images_json") or "[]")
    if values["images"]:
        db.execute("DELETE FROM listing_images WHERE trade_id=?", (trade_id,))
        image_ids = _save_listing_images(trade_id, values["images"])
    expires_at = now + values["expires_in_hours"] * 3600
    db.execute(
        """
        UPDATE trades
        SET game=?, offering=?, wanting=?, category=?, notes=?, images_json=?, status='active',
            last_bump=?, updated_at=?, expires_at=?
        WHERE id=? AND user_id=? AND source='website'
        """,
        (
            values["game"], values["offering"], values["wanting"], values["category"], values["notes"],
            json.dumps(image_ids), now, now, expires_at, trade_id, user["id"],
        ),
    )
    row = db.fetch_one(
        "SELECT trades.*, member_profiles.public_profile AS public_profile FROM trades LEFT JOIN member_profiles ON member_profiles.discord_id=trades.user_id WHERE trades.id=?",
        (trade_id,),
    )
    await _broadcast({"kind": "trade", "ts": now})
    return JSONResponse({"trade": _public_trade_row(row, "")})


@app.post("/api/trades/{trade_id}/renew")
async def renew_website_trade(trade_id: str, request: Request) -> JSONResponse:
    user = require_session(request, SESSION_SECRET)
    current = db.fetch_one(
        "SELECT status FROM trades WHERE id=? AND user_id=? AND source='website'",
        (trade_id, user["id"]),
    )
    if not current:
        raise HTTPException(status_code=404, detail="Website listing was not found.")
    if current["status"] not in ("active", "expired"):
        raise HTTPException(status_code=409, detail="This listing can no longer be renewed.")
    data = await _read_json_limited(request, 4096)
    expiry = data.get("expires_in_hours", 24)
    if isinstance(expiry, bool) or not isinstance(expiry, int) or expiry not in (6, 12, 24, 48, 72):
        raise HTTPException(status_code=422, detail="Choose a listing duration of 6, 12, 24, 48, or 72 hours.")
    now = int(time.time())
    db.execute(
        "UPDATE trades SET status='active', last_bump=?, updated_at=?, expires_at=? WHERE id=? AND user_id=?",
        (now, now, now + expiry * 3600, trade_id, user["id"]),
    )
    await _broadcast({"kind": "trade", "ts": now})
    return JSONResponse({"ok": True, "expires_at": now + expiry * 3600})


@app.delete("/api/trades/{trade_id}")
async def withdraw_website_trade(trade_id: str, request: Request) -> JSONResponse:
    user = require_session(request, SESSION_SECRET)
    current = db.fetch_one(
        "SELECT status FROM trades WHERE id=? AND user_id=? AND source='website'",
        (trade_id, user["id"]),
    )
    if not current:
        raise HTTPException(status_code=404, detail="Website listing was not found.")
    if current["status"] not in ("active", "expired"):
        raise HTTPException(status_code=409, detail="This listing is already closed.")
    now = int(time.time())
    db.execute(
        "UPDATE trades SET status='withdrawn', updated_at=? WHERE id=? AND user_id=?",
        (now, trade_id, user["id"]),
    )
    await _broadcast({"kind": "trade", "ts": now})
    return JSONResponse({"ok": True})


@app.get("/", response_class=HTMLResponse)
async def serve_ui() -> HTMLResponse:
    with open("index.html", "r", encoding="utf-8") as f:
        return HTMLResponse(f.read())


def _shared_page(request: Request, title: str, description: str, image_path: str = "") -> HTMLResponse:
    with open("index.html", "r", encoding="utf-8") as source:
        page = source.read()
    safe_title = html.escape(title[:120], quote=True)
    safe_description = html.escape(description[:240], quote=True)
    site_url = str(request.base_url).rstrip("/")
    page_url = html.escape(f"{site_url}{request.url.path}", quote=True)
    image_url = html.escape(f"{site_url}{image_path}" if image_path.startswith("/") else image_path, quote=True)
    page = re.sub(r"<title>.*?</title>", f"<title>{safe_title}</title>", page, count=1, flags=re.IGNORECASE)
    page = re.sub(
        r'<meta name="description" content="[^"]*"\s*/?>',
        f'<meta name="description" content="{safe_description}" />',
        page,
        count=1,
        flags=re.IGNORECASE,
    )
    page = re.sub(
        r'<meta property="og:title" content="[^"]*"\s*/?>',
        f'<meta property="og:title" content="{safe_title}" />',
        page,
        count=1,
        flags=re.IGNORECASE,
    )
    page = re.sub(
        r'<meta property="og:description" content="[^"]*"\s*/?>',
        f'<meta property="og:description" content="{safe_description}" />',
        page,
        count=1,
        flags=re.IGNORECASE,
    )
    page = re.sub(
        r'<meta property="og:url" content="[^"]*"\s*/?>',
        f'<meta property="og:url" content="{page_url}" />',
        page,
        count=1,
        flags=re.IGNORECASE,
    )
    if image_url:
        page = re.sub(
            r'<meta property="og:image" content="[^"]*"\s*/?>',
            f'<meta property="og:image" content="{image_url}" />',
            page,
            count=1,
            flags=re.IGNORECASE,
        )
    return HTMLResponse(page, headers={"Cache-Control": "public, max-age=60"})


@app.get("/members/{discord_id}", response_class=HTMLResponse)
async def serve_public_member_page(discord_id: str, request: Request) -> HTMLResponse:
    if not discord_id.isdigit():
        raise HTTPException(status_code=404, detail="Member profile was not found.")
    profile = db.fetch_one(
        "SELECT display_name FROM member_profiles WHERE discord_id=? AND public_profile=1",
        (discord_id,),
    )
    if not profile:
        raise HTTPException(status_code=404, detail="Member profile was not found.")
    display_name = str(profile.get("display_name") or "KINGONS member")
    return _shared_page(
        request,
        f"{display_name} · KINGONS member profile",
        f"Public KINGONS member profile for {display_name}, with active SAB and MM2 trade listings.",
    )


@app.get("/trades/{trade_id}", response_class=HTMLResponse)
async def serve_shared_trade_page(trade_id: str, request: Request) -> HTMLResponse:
    row = db.fetch_one(
        """
        SELECT trades.*, member_profiles.public_profile AS public_profile
        FROM trades
        LEFT JOIN member_profiles ON member_profiles.discord_id=trades.user_id
        WHERE trades.id=? AND trades.status NOT IN ('hidden', 'withdrawn')
        """,
        (trade_id,),
    )
    if not row:
        raise HTTPException(status_code=404, detail="Trade listing was not found.")
    title = f"{row['game']} trade · {row['offering']} for {row['wanting']}"
    description = f"Member-provided {row['game']} listing: offering {row['offering']}; looking for {row['wanting']}. Item values are not verified by KINGONS."
    image_ids = json.loads(row.get("images_json") or "[]")
    image_path = f"/media/listings/{image_ids[0]}" if image_ids and re.fullmatch(r"[a-f0-9]{32}", str(image_ids[0])) else ""
    return _shared_page(request, title, description, image_path)


@app.get("/healthz")
async def healthz() -> Dict[str, Any]:
    return {
        "ok": True,
        "postgres": db.IS_POSTGRES,
        "bot_embedded": EMBED_BOT and bool(DISCORD_TOKEN),
        "bot_ready": hub_bot.bot.is_ready(),
    }


@app.get("/api/overview")
async def overview() -> JSONResponse:
    if _expire_due_trades():
        await _broadcast({"kind": "trade", "ts": int(time.time())})
    giveaway_rows = db.fetch_all("SELECT * FROM giveaways ORDER BY updated_at DESC LIMIT 50")
    discord_config = hub_bot.CFG.get("discord", {})
    configured_guild_id = str(discord_config.get("guild_id", "")).strip()
    resolved_guild_id = configured_guild_id
    if not resolved_guild_id and len(hub_bot.bot.guilds) == 1:
        resolved_guild_id = str(hub_bot.bot.guilds[0].id)
    giveaways = []
    for row in giveaway_rows:
        guild_id = resolved_guild_id
        channel_id = str(row.get("channel_id") or "")
        if not guild_id and channel_id.isdigit():
            channel = hub_bot.bot.get_channel(int(channel_id))
            if channel and getattr(channel, "guild", None):
                guild_id = str(channel.guild.id)
                resolved_guild_id = guild_id
        giveaways.append(_public_giveaway_row(row, guild_id))

    trade_rows = db.fetch_all(
        """
        SELECT trades.*, member_profiles.public_profile AS public_profile
        FROM trades
        LEFT JOIN member_profiles ON member_profiles.discord_id = trades.user_id
        WHERE trades.status NOT IN ('hidden', 'withdrawn')
        ORDER BY trades.last_bump DESC, trades.created_at DESC
        LIMIT 100
        """
    )
    trades = [_public_trade_row(row, resolved_guild_id) for row in trade_rows]
    audits = _public_activity_rows(
        db.fetch_all("SELECT action, created_at FROM audit_logs ORDER BY created_at DESC LIMIT 100")
    )

    now = int(time.time())
    last_sync_row = db.fetch_one("SELECT v FROM meta WHERE k='last_sync'")
    last_sync = int(last_sync_row["v"]) if last_sync_row and str(last_sync_row["v"]).isdigit() else 0
    fresh = (now - last_sync) < 120 if last_sync else hub_bot.bot.is_ready()
    channel_ids = dict(discord_config.get("channel_ids", {}))
    guild_id = resolved_guild_id
    if not guild_id and len(hub_bot.bot.guilds) == 1:
        guild_id = str(hub_bot.bot.guilds[0].id)
    if guild_id.isdigit():
        guild = hub_bot.bot.get_guild(int(guild_id))
        if guild:
            for key, setting in (("sab_trading", "sab_trading"), ("mm2_trading", "mm2_trading")):
                if not str(channel_ids.get(key, "")).isdigit():
                    channel = hub_bot.discord.utils.get(
                        guild.text_channels,
                        name=hub_bot.CFG["channels"].get(setting, ""),
                    )
                    if channel:
                        channel_ids[key] = str(channel.id)
    community = {
        "invite_url": _http_url(discord_config.get("invite_url")),
        "sab_channel_url": _discord_link(guild_id, str(channel_ids.get("sab_trading", ""))),
        "mm2_channel_url": _discord_link(guild_id, str(channel_ids.get("mm2_trading", ""))),
    }

    return JSONResponse(
        {
            "giveaways": giveaways,
            "trades": trades,
            "audits": audits,
            "sync": {"fresh": fresh, "last_sync": last_sync, "bot_ready": hub_bot.bot.is_ready()},
            "community": community,
        }
    )


@app.post("/api/sync")
async def sync_from_bot(
    request: Request,
    background_tasks: BackgroundTasks,
    x_signature: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    raw = await request.body()
    if not _verify_signature(raw, x_signature):
        raise HTTPException(status_code=401, detail="Invalid signature")

    payload = json.loads(raw.decode("utf-8"))
    kind = payload.get("kind")
    data = payload.get("data") or {}
    now = int(time.time())
    new_giveaway = False
    new_trade = False

    if kind == "giveaway":
        entries_json = json.dumps(data.get("entries", []))
        winners_json = json.dumps(data.get("winners", []))
        existing = db.fetch_one("SELECT message_id FROM giveaways WHERE message_id=?", (str(data["message_id"]),))
        new_giveaway = not bool(existing)
        if existing:
            db.execute(
                "UPDATE giveaways SET status=?, entries_json=?, winners_json=?, updated_at=?, starts_at=?, booster_mult=?, image_url=COALESCE(?, image_url) WHERE message_id=?",
                (
                    data.get("status", "open"),
                    entries_json,
                    winners_json,
                    now,
                    int(data.get("starts_at", 0)),
                    max(1, int(data.get("booster_mult", 1))),
                    data.get("image_url"),
                    str(data["message_id"]),
                ),
            )
        else:
            db.execute(
                """
                INSERT INTO giveaways (message_id, channel_id, game, prize, image_url, winners_count, host_id, starts_at, ends_at, status, booster_mult, entries_json, winners_json, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    str(data["message_id"]),
                    str(data.get("channel_id", "")),
                    data.get("game", "MIXED"),
                    data.get("prize", ""),
                    data.get("image_url"),
                    int(data.get("winners_count", 1)),
                    str(data.get("host_id", "")),
                    int(data.get("starts_at", 0)),
                    int(data.get("ends_at", now)),
                    data.get("status", "open"),
                    int(data.get("booster_mult", 1)),
                    entries_json,
                    winners_json,
                    int(data.get("created_at", now)),
                    now,
                ),
            )
    elif kind == "trade":
        existing = db.fetch_one("SELECT id FROM trades WHERE id=?", (str(data["id"]),))
        new_trade = not bool(existing)
        if existing:
            db.execute(
                "UPDATE trades SET status=?, last_bump=?, expires_at=?, updated_at=? WHERE id=?",
                (data.get("status", "active"), int(data.get("last_bump", now)), int(data.get("expires_at", now + 86400)), now, str(data["id"])),
            )
        else:
            db.execute(
                """
                INSERT INTO trades (id, message_id, channel_id, user_id, username, trusted, game, offering, wanting, private_server_link, status, last_bump, created_at, expires_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    str(data["id"]),
                    str(data.get("message_id", "")),
                    str(data.get("channel_id", "")),
                    str(data.get("user_id", "")),
                    str(data.get("username", "")),
                    int(data.get("trusted", 0)),
                    str(data.get("game", "SAB")),
                    str(data.get("offering", "")),
                    str(data.get("wanting", "")),
                    data.get("private_server_link"),
                    str(data.get("status", "active")),
                    int(data.get("last_bump", now)),
                    int(data.get("created_at", now)),
                    int(data.get("expires_at", now + 86400)),
                    now,
                ),
            )
    elif kind == "vouch":
        db.execute(
            "INSERT INTO vouches (target_user_id, voucher_user_id, item, proof_url, status, created_at) VALUES (?,?,?,?,'valid',?)",
            (str(data["target_user_id"]), str(data["voucher_user_id"]), str(data["item"]), data.get("proof_url"), now),
        )
    elif kind == "report":
        db.execute(
            "INSERT INTO reports (reporter_id, target_id, reason, proof_url, status, created_at) VALUES (?,?,?,?,'open',?)",
            (str(data["reporter_id"]), str(data["target_id"]), str(data["reason"]), data.get("proof_url"), now),
        )
    elif kind == "audit":
        db.execute(
            "INSERT INTO audit_logs (actor_id, action, target, meta_json, created_at) VALUES (?,?,?,?,?)",
            (
                str(data.get("actor_id", "bot")),
                str(data.get("action", "")),
                str(data.get("target", "")),
                json.dumps(data.get("meta") or {}),
                now,
            ),
        )

    if db.IS_POSTGRES:
        db.execute(
            "INSERT INTO meta (k, v) VALUES ('last_sync', ?) ON CONFLICT (k) DO UPDATE SET v=EXCLUDED.v",
            (str(now),),
        )
    else:
        db.execute("INSERT OR REPLACE INTO meta (k, v) VALUES ('last_sync', ?)", (str(now),))

    if new_giveaway:
        background_tasks.add_task(
            _notify_matching_members,
            f"New {str(data.get('game') or 'community').upper()} giveaway",
            str(data.get("prize") or "A new giveaway is available."),
            "/?filter=upcoming" if data.get("status") == "upcoming" else "/",
            game=str(data.get("game") or "").upper(),
            event=True,
        )
    if new_trade:
        background_tasks.add_task(
            _notify_matching_members,
            f"New {str(data.get('game') or 'community').upper()} trade listing",
            f"{str(data.get('offering') or 'New offer')} · looking for {str(data.get('wanting') or 'offers')}",
            "/?view=trades",
            game=str(data.get("game") or "").upper(),
            category=str(data.get("category") or ""),
            exclude_user=str(data.get("user_id") or ""),
        )
    await _broadcast({"kind": kind, "ts": now})
    return {"ok": True}


@app.get("/api/stream")
async def stream() -> StreamingResponse:
    queue: asyncio.Queue = asyncio.Queue(maxsize=16)
    _subscribers.append(queue)

    async def event_generator():
        try:
            yield 'data: {"kind":"init"}\n\n'
            while True:
                msg = await queue.get()
                yield f"data: {json.dumps(msg)}\n\n"
        except asyncio.CancelledError:
            pass
        finally:
            if queue in _subscribers:
                _subscribers.remove(queue)

    return StreamingResponse(event_generator(), media_type="text/event-stream")
