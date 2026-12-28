import asyncio
import hashlib
import hmac
import json
import os
import re
import time
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

import bot as hub_bot
import db

BOT_SYNC_SECRET = os.getenv("BOT_SYNC_SECRET", "").strip()
DISCORD_TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
EMBED_BOT = os.getenv("EMBED_BOT_IN_API", "1").strip().lower() not in ("0", "false", "no")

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
    return {
        "message_id": str(row["message_id"]),
        "username": row["username"],
        "game": row["game"],
        "offering": row["offering"],
        "wanting": row["wanting"],
        "status": row["status"],
        "created_at": row["created_at"],
        "expires_at": row["expires_at"],
        "last_bump": row["last_bump"],
        "discord_url": _discord_link(guild_id, str(row["channel_id"]), str(row["message_id"])),
    }


@app.get("/", response_class=HTMLResponse)
async def serve_ui() -> HTMLResponse:
    with open("index.html", "r", encoding="utf-8") as f:
        return HTMLResponse(f.read())


@app.get("/healthz")
async def healthz() -> Dict[str, Any]:
    database_ready = db.healthcheck()
    return {
        "ok": database_ready,
        "postgres": db.IS_POSTGRES,
        "database_ready": database_ready,
        "database_backend": "postgres" if db.IS_POSTGRES else "sqlite",
        "bot_embedded": EMBED_BOT and bool(DISCORD_TOKEN),
        "bot_ready": hub_bot.bot.is_ready(),
    }


@app.get("/api/overview")
async def overview() -> JSONResponse:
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

    trade_rows = db.fetch_all("SELECT * FROM trades ORDER BY last_bump DESC, created_at DESC LIMIT 100")
    trades = [_public_trade_row(row, resolved_guild_id) for row in trade_rows]
    audits = _public_activity_rows(
        db.fetch_all("SELECT action, created_at FROM audit_logs ORDER BY created_at DESC LIMIT 100")
    )

    now = int(time.time())
    last_sync_row = db.fetch_one("SELECT v FROM meta WHERE k='last_sync'")
    last_sync = int(last_sync_row["v"]) if last_sync_row and str(last_sync_row["v"]).isdigit() else 0
    sync_age = now - last_sync if last_sync else None
    fresh = sync_age is not None and 0 <= sync_age < 120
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
async def sync_from_bot(request: Request, x_signature: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    raw = await request.body()
    if not _verify_signature(raw, x_signature):
        raise HTTPException(status_code=401, detail="Invalid signature")

    payload = json.loads(raw.decode("utf-8"))
    kind = payload.get("kind")
    data = payload.get("data") or {}
    now = int(time.time())

    if kind == "giveaway":
        entries_json = json.dumps(data.get("entries", []))
        winners_json = json.dumps(data.get("winners", []))
        existing = db.fetch_one("SELECT message_id FROM giveaways WHERE message_id=?", (str(data["message_id"]),))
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
        if existing:
            db.execute(
                "UPDATE trades SET status=?, last_bump=?, expires_at=? WHERE id=?",
                (data.get("status", "active"), int(data.get("last_bump", now)), int(data.get("expires_at", now + 86400)), str(data["id"])),
            )
        else:
            db.execute(
                """
                INSERT INTO trades (id, message_id, channel_id, user_id, username, trusted, game, offering, wanting, private_server_link, status, last_bump, created_at, expires_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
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
