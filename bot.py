import asyncio
import datetime
import hashlib
import hmac
import json
import os
import random
import re
import time
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlsplit

import aiohttp
import discord
from dotenv import load_dotenv
from discord.ext import commands, tasks

load_dotenv()

import db

TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
API_URL = os.getenv("API_SYNC_URL", "").strip()
if not API_URL:
    render_url = os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
    if render_url.startswith(("http://", "https://")):
        API_URL = f"{render_url}/api/sync"
BOT_SYNC_SECRET = os.getenv("BOT_SYNC_SECRET", "").strip()


def normalize_prize_image_url(value: Optional[str]) -> Optional[str]:
    if value is None or not value.strip():
        return None
    image_url = value.strip()
    if len(image_url) > 2048 or any(char.isspace() for char in image_url):
        raise ValueError("Use a public HTTPS image link without spaces.")
    try:
        parsed = urlsplit(image_url)
        hostname = parsed.hostname
    except ValueError as exc:
        raise ValueError("That image link is invalid.") from exc
    if parsed.scheme != "https" or not hostname or parsed.username or parsed.password:
        raise ValueError("Use a public HTTPS image link.")
    return image_url


def split_giveaway_prize_and_image(value: str) -> Tuple[str, Optional[str]]:
    marker = re.search(r"\s+--image\s+", value, re.IGNORECASE)
    if not marker:
        return value.strip(), None
    prize = value[:marker.start()].strip()
    if not prize:
        raise ValueError("Add the prize name before `--image`.")
    image_url = normalize_prize_image_url(value[marker.end():])
    if not image_url:
        raise ValueError("Add a public HTTPS image link after `--image`.")
    return prize, image_url


def load_config() -> dict:
    with open("config.json", "r", encoding="utf-8") as f:
        config = json.load(f)
    validate_config(config)
    return config


def validate_config(config: dict) -> None:
    if not isinstance(config, dict):
        raise ValueError("config.json must contain a JSON object.")

    required_sections = {
        "channels": ("welcome", "mod_logs", "sab_trading", "mm2_trading", "giveaways", "trade_proofs"),
        "roles": ("verified", "sab", "mm2", "gw_ping", "booster", "trusted"),
    }
    for section, keys in required_sections.items():
        values = config.get(section)
        if not isinstance(values, dict):
            raise ValueError(f"config.json must contain a `{section}` object.")
        for key in keys:
            if not isinstance(values.get(key), str) or not values[key].strip():
                raise ValueError(f"config.json requires a non-empty `{section}.{key}` value.")

    integer_settings = {
        "trade_cooldown_sec": (0, 0),
        "trade_expiry_hours": (1, 24),
        "giveaway_reminder_minutes": (0, 60),
        "giveaway_create_cooldown_seconds": (0, 60),
        "giveaway_booster_multiplier": (1, 1),
        "min_account_age_days": (0, 0),
        "trusted_vouch_threshold": (1, 10),
    }
    for key, (minimum, default) in integer_settings.items():
        value = config.get(key, default)
        if type(value) is not int or value < minimum:
            raise ValueError(f"config.json `{key}` must be an integer greater than or equal to {minimum}.")

    blocked_domains = config.get("blocked_domains", [])
    if not isinstance(blocked_domains, list) or any(
        not isinstance(domain, str) or not domain.strip() for domain in blocked_domains
    ):
        raise ValueError("config.json `blocked_domains` must be a list of non-empty strings.")

    discord_config = config.get("discord", {})
    if not isinstance(discord_config, dict):
        raise ValueError("config.json `discord` must be an object.")
    if not isinstance(discord_config.get("channel_ids", {}), dict):
        raise ValueError("config.json `discord.channel_ids` must be an object.")
    if not isinstance(discord_config.get("category_ids", {}), dict):
        raise ValueError("config.json `discord.category_ids` must be an object.")

    snowflake_values = {
        "discord.guild_id": discord_config.get("guild_id", ""),
        **{
            f"discord.channel_ids.{key}": value
            for key, value in discord_config.get("channel_ids", {}).items()
        },
        **{
            f"discord.category_ids.{key}": value
            for key, value in discord_config.get("category_ids", {}).items()
        },
    }
    for key, value in snowflake_values.items():
        if value and not str(value).isdigit():
            raise ValueError(f"config.json `{key}` must be a numeric Discord ID.")

    for key in ("invite_url", "website_url", "welcome_banner_url"):
        value = str(discord_config.get(key, "")).strip()
        if value:
            try:
                parsed = urlsplit(value)
            except ValueError as exc:
                raise ValueError(f"config.json `discord.{key}` must be an HTTP(S) URL.") from exc
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise ValueError(f"config.json `discord.{key}` must be an HTTP(S) URL.")


CFG = load_config()

intents = discord.Intents.default()
intents.guilds = True
intents.members = True
intents.message_content = True

COLOR_SAB = 0xA795FF
COLOR_MM2 = 0xB49AFF
COLOR_GOLD = 0xE8BC78
COLOR_OK = 0x83D6AE
COLOR_WARN = 0xF97316
COLOR_MUTED = 0x475569


def giveaway_booster_multiplier(guild: Optional[discord.Guild]) -> int:
    multiplier = max(1, int(CFG.get("giveaway_booster_multiplier", 1)))
    booster_role = discord.utils.get(guild.roles, name=CFG["roles"]["booster"]) if guild else None
    return multiplier if multiplier > 1 and booster_role else 1


def giveaway_copy(
    guild: Optional[discord.Guild],
    game: str,
    winner_count: int,
    host_id: str,
    starts_at: int,
    ends_at: int,
    booster_mult: int,
    scheduled: bool = False,
) -> List[str]:
    lines = [
        f"🎮 **Game** — {game}",
        f"🏆 **Winners** — {winner_count}",
        f"👑 **Host** — <@{host_id}>",
        f"🗓 **Timing** — {'Opens' if scheduled else 'Closes'} <t:{starts_at if scheduled else ends_at}:R>",
        (
            "🎟 **How to enter** — Entries open at the scheduled time."
            if scheduled
            else "🎟 **How to enter** — Click **Enter** below. Click again to withdraw."
        ),
    ]
    requirements = ["One entry per member."]
    min_days = max(0, int(CFG.get("min_account_age_days", 0)))
    if min_days:
        requirements.append(f"Discord account must be at least {min_days} days old.")
    required_role = str(CFG.get("giveaway_required_role", "")).strip()
    if required_role:
        role = discord.utils.get(guild.roles, name=required_role) if guild else None
        requirements.append(role.mention if role else f"Requires the {required_role} role.")
    lines.append("📋 **Requirements** — " + " ".join(requirements))
    if booster_mult > 1:
        lines.append(f"✨ **Booster benefit** — Server boosters receive {booster_mult}× raffle weight.")
    lines.append("🔒 Never share your password or login codes to claim a prize.")
    return lines


async def handle_giveaway_entry(interaction: discord.Interaction) -> None:
    msg_id = str(interaction.message.id)
    giveaway = db.fetch_one("SELECT * FROM giveaways WHERE message_id=?", (msg_id,))
    if not giveaway:
        await interaction.response.send_message("This giveaway could not be found. Please let staff know.", ephemeral=True)
        return
    if giveaway["status"] == "upcoming":
        await interaction.response.send_message(
            f"Entries open <t:{giveaway['starts_at']}:R>. Check back then!",
            ephemeral=True,
        )
        return
    if giveaway["status"] != "open":
        await interaction.response.send_message("This giveaway has ended. Check the archive for its result.", ephemeral=True)
        return

    min_days = max(0, int(CFG.get("min_account_age_days", 0)))
    if min_days and (discord.utils.utcnow() - interaction.user.created_at).days < min_days:
        await interaction.response.send_message(
            f"Your Discord account must be at least {min_days} days old to enter.",
            ephemeral=True,
        )
        return

    required_role_name = str(CFG.get("giveaway_required_role", "")).strip()
    if required_role_name:
        required_role = discord.utils.get(interaction.guild.roles, name=required_role_name)
        if not required_role:
            await bot.log_mod(
                interaction.guild,
                "GIVEAWAY ROLE CONFIGURATION",
                f"Required role `{required_role_name}` is missing; entries are temporarily unavailable.",
                COLOR_WARN,
            )
            await interaction.response.send_message(
                "Giveaway entry is temporarily unavailable because a required role is missing. Staff have been notified.",
                ephemeral=True,
            )
            return
        if required_role not in interaction.user.roles:
            await interaction.response.send_message(
                f"This giveaway requires the {required_role.mention} role.",
                ephemeral=True,
            )
            return

    entries: List[str] = json.loads(giveaway.get("entries_json") or "[]")
    user_id = str(interaction.user.id)
    if user_id not in entries and giveaway.get("entry_cap") and len(entries) >= int(giveaway["entry_cap"]):
        await interaction.response.send_message("This giveaway has reached its entry limit.", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)
    if user_id in entries:
        entries.remove(user_id)
        response_text = "Your entry was withdrawn."
    else:
        entries.append(user_id)
        response_text = "You're entered! Good luck."

    now = int(time.time())
    db.execute(
        "UPDATE giveaways SET entries_json=?, updated_at=? WHERE message_id=?",
        (json.dumps(entries), now, msg_id),
    )
    copy_lines = giveaway_copy(
        interaction.guild,
        giveaway["game"],
        int(giveaway["winners_count"]),
        str(giveaway["host_id"]),
        int(giveaway["starts_at"]),
        int(giveaway["ends_at"]),
        int(giveaway.get("booster_mult") or 1),
    )
    updated_view = (
        build_card_layout(
            f"🎁 {giveaway['prize']}",
            copy_lines,
            accent_color=COLOR_GOLD,
            footer="Live Giveaway",
            mode="giveaway",
            entry_count=len(entries),
            image_url=giveaway.get("image_url"),
        )
        if _has_v2()
        else build_legacy_giveaway_view(entry_count=len(entries))
    )
    try:
        await interaction.message.edit(view=updated_view)
    except discord.HTTPException as exc:
        await bot.log_mod(
            interaction.guild,
            "GIVEAWAY CARD UPDATE FAILED",
            f"Could not refresh giveaway `{msg_id}` after an entry update: {exc}",
            COLOR_WARN,
        )
        await interaction.followup.send(
            f"{response_text} The entry was saved, but the public counter could not refresh.",
            ephemeral=True,
        )
    else:
        await interaction.followup.send(f"{response_text} Current entries: {len(entries)}.", ephemeral=True)

    await bot.sync_api(
        "giveaway",
        {
            "message_id": msg_id,
            "channel_id": str(interaction.channel.id),
            "game": giveaway["game"],
            "prize": giveaway["prize"],
            "image_url": giveaway.get("image_url"),
            "winners_count": giveaway["winners_count"],
            "host_id": giveaway["host_id"],
            "starts_at": giveaway["starts_at"],
            "ends_at": giveaway["ends_at"],
            "booster_mult": giveaway.get("booster_mult") or 1,
            "status": "open",
            "entries": entries,
            "winners": json.loads(giveaway.get("winners_json") or "[]"),
        },
    )


class HubBot(commands.Bot):
    def __init__(self):
        super().__init__(command_prefix=CFG.get("prefix", "!"), intents=intents)
        self.http_session: Optional[aiohttp.ClientSession] = None
        self.trade_cooldowns: Dict[int, float] = {}
        self.last_trade_hashes: Dict[int, tuple] = {}
        self.giveaway_cooldowns: Dict[int, float] = {}
        self.config_reported_guilds: set[int] = set()
        self.sync_config_warning_logged = False

    async def setup_hook(self) -> None:
        db.init_schema(force=True)
        self.http_session = aiohttp.ClientSession()
        if _has_v2():
            self.add_view(build_card_layout("VERIFICATION GATE", ["Ready"], COLOR_OK, "Init", mode="verify"))
            self.add_view(build_card_layout("ROLE SELECTOR", ["Ready"], COLOR_SAB, "Init", mode="roles"))
            self.add_view(build_card_layout("FEATURED GIVEAWAY", ["Ready"], COLOR_GOLD, "Init", mode="giveaway"))
            self.add_view(build_card_layout("TRADE LISTING", ["Ready"], COLOR_SAB, "Init", mode="trade"))
        else:
            self.add_view(build_legacy_giveaway_view())
        self.maintenance_loop.start()
        await self.tree.sync()

    async def close(self) -> None:
        if self.maintenance_loop.is_running():
            self.maintenance_loop.cancel()
        if self.http_session and not self.http_session.closed:
            await self.http_session.close()
        await super().close()

    async def sync_api(self, kind: str, data: dict) -> None:
        if not API_URL:
            return
        if "127.0.0.1" in API_URL or "localhost" in API_URL:
            return
        if not BOT_SYNC_SECRET:
            if not self.sync_config_warning_logged:
                print("[sync] BOT_SYNC_SECRET is unset; API sync is disabled.")
                self.sync_config_warning_logged = True
            return
        if not self.http_session or self.http_session.closed:
            print(f"[sync] HTTP session unavailable for {kind}.")
            return

        body = json.dumps({"kind": kind, "data": data}).encode()
        sig = hmac.new(BOT_SYNC_SECRET.encode(), body, hashlib.sha256).hexdigest()
        for attempt in range(3):
            try:
                async with self.http_session.post(
                    API_URL,
                    data=body,
                    headers={"Content-Type": "application/json", "X-Signature": sig},
                    timeout=aiohttp.ClientTimeout(total=6),
                ) as resp:
                    if resp.status < 400:
                        return
                    if resp.status < 500 and resp.status != 429:
                        print(f"[sync] HTTP {resp.status} for {kind}; not retrying.")
                        return
                    if attempt == 2:
                        print(f"[sync] HTTP {resp.status} for {kind} after 3 attempts.")
                        return
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                if attempt == 2:
                    print(f"[sync] {type(exc).__name__} for {kind} after 3 attempts.")
                    return

            await asyncio.sleep(0.5 * (2 ** attempt))

    async def log_mod(self, guild: discord.Guild, title: str, description: str, color: int = COLOR_MM2) -> None:
        ch = discord.utils.get(guild.text_channels, name=CFG["channels"]["mod_logs"])
        if ch:
            await send_v2_or_embed(ch, title, [description], color, "Moderation Log")
        else:
            print(f"[configuration] Missing moderation log channel `{CFG['channels']['mod_logs']}` in guild {guild.id}.")

    @tasks.loop(seconds=30)
    async def maintenance_loop(self) -> None:
        try:
            now = int(time.time())
            db.execute("UPDATE trades SET status='expired' WHERE status='active' AND expires_at <= ?", (now,))
            starting = db.fetch_all(
                "SELECT * FROM giveaways WHERE status='upcoming' AND starts_at <= ?",
                (now,),
            )
            for giveaway in starting:
                channel = self.get_channel(int(giveaway["channel_id"]))
                if not isinstance(channel, discord.TextChannel):
                    print(f"[scheduled_giveaway] Channel {giveaway['channel_id']} is unavailable; retrying next cycle.")
                    continue
                try:
                    message = await channel.fetch_message(int(giveaway["message_id"]))
                    lines = giveaway_copy(
                        channel.guild,
                        giveaway["game"],
                        int(giveaway["winners_count"]),
                        str(giveaway["host_id"]),
                        int(giveaway["starts_at"]),
                        int(giveaway["ends_at"]),
                        int(giveaway.get("booster_mult") or 1),
                    )
                    if _has_v2():
                        await message.edit(
                            view=build_card_layout(
                                f"🎁 {giveaway['prize']}",
                                lines,
                                COLOR_SAB,
                                "Live Giveaway",
                                mode="giveaway",
                                entry_count=0,
                                image_url=giveaway.get("image_url"),
                            )
                        )
                    else:
                        embed = discord.Embed(
                            title=f"🎁 {giveaway['prize']}",
                            description="\n".join(lines),
                            color=COLOR_SAB,
                        )
                        embed.set_footer(text="KINGONS HUB • Live Giveaway")
                        if giveaway.get("image_url"):
                            embed.set_image(url=giveaway["image_url"])
                        await message.edit(embed=embed, view=build_legacy_giveaway_view())
                except discord.NotFound:
                    await self.log_mod(
                        channel.guild,
                        "SCHEDULED GIVEAWAY MESSAGE MISSING",
                        f"Could not find scheduled giveaway `{giveaway['message_id']}` when it opened.",
                        COLOR_WARN,
                    )
                    continue
                except discord.HTTPException as exc:
                    await self.log_mod(
                        channel.guild,
                        "SCHEDULED GIVEAWAY UPDATE FAILED",
                        f"Could not activate giveaway `{giveaway['message_id']}`: {exc}",
                        COLOR_WARN,
                    )
                    continue

                db.execute(
                    "UPDATE giveaways SET status='open', updated_at=? WHERE message_id=? AND status='upcoming'",
                    (now, str(giveaway["message_id"])),
                )
                await self.sync_api(
                    "giveaway",
                    {
                        "message_id": str(giveaway["message_id"]),
                        "channel_id": str(giveaway["channel_id"]),
                        "game": giveaway["game"],
                        "prize": giveaway["prize"],
                        "winners_count": giveaway["winners_count"],
                        "host_id": giveaway["host_id"],
                        "starts_at": giveaway["starts_at"],
                        "ends_at": giveaway["ends_at"],
                        "booster_mult": giveaway.get("booster_mult") or 1,
                        "status": "open",
                        "entries": json.loads(giveaway.get("entries_json") or "[]"),
                        "winners": json.loads(giveaway.get("winners_json") or "[]"),
                    },
                )
                await record_audit(
                    str(bot.user.id if bot.user else "bot"),
                    "giveaway_started",
                    giveaway["prize"],
                    {"message_id": str(giveaway["message_id"])},
                )

            reminder_minutes = max(0, int(CFG.get("giveaway_reminder_minutes", 60)))
            if reminder_minutes:
                reminders = db.fetch_all(
                    "SELECT * FROM giveaways WHERE status='open' AND ends_at > ? AND ends_at <= ?",
                    (now, now + reminder_minutes * 60),
                )
                for giveaway in reminders:
                    reminder_key = f"giveaway_reminder:{giveaway['message_id']}"
                    if db.fetch_one("SELECT v FROM meta WHERE k=?", (reminder_key,)):
                        continue
                    channel = self.get_channel(int(giveaway["channel_id"]))
                    if not isinstance(channel, discord.TextChannel):
                        continue
                    try:
                        await send_v2_or_embed(
                            channel,
                            f"⏳ Ending soon · {giveaway['prize']}",
                            [
                                f"🎮 **Game** — {giveaway['game']}",
                                f"🗓 **Closes** — <t:{giveaway['ends_at']}:R>",
                                f"🎟 **Entries** — {len(json.loads(giveaway.get('entries_json') or '[]'))}",
                                "The giveaway is still open — use the entry button on its original post.",
                            ],
                            COLOR_GOLD,
                            "Giveaway Reminder",
                        )
                    except discord.HTTPException as exc:
                        print(f"[giveaway_reminder] Could not notify channel {channel.id}: {exc}")
                        continue
                    db.execute("INSERT INTO meta (k, v) VALUES (?, ?)", (reminder_key, str(now)))
                    await record_audit(
                        str(bot.user.id if bot.user else "bot"),
                        "giveaway_reminder",
                        giveaway["prize"],
                        {"message_id": str(giveaway["message_id"])},
                    )
            due = db.fetch_all("SELECT * FROM giveaways WHERE status='open' AND ends_at <= ?", (now,))
            for g in due:
                await finalize_giveaway(self, g, reroll_only=False)
        except Exception as exc:
            print(f"[maintenance_loop] Error: {exc}")

    @maintenance_loop.before_loop
    async def before_maintenance_loop(self) -> None:
        db.init_schema(force=True)
        await self.wait_until_ready()


bot = HubBot()
bot.remove_command("help")


async def record_audit(actor_id: str, action: str, target: str, metadata: Optional[dict] = None) -> None:
    event = {
        "actor_id": str(actor_id),
        "action": action,
        "target": target,
        "meta": metadata or {},
    }
    if API_URL and BOT_SYNC_SECRET and "127.0.0.1" not in API_URL and "localhost" not in API_URL:
        await bot.sync_api("audit", event)
        return
    db.execute(
        "INSERT INTO audit_logs (actor_id, action, target, meta_json, created_at) VALUES (?,?,?,?,?)",
        (event["actor_id"], action, target, json.dumps(event["meta"]), int(time.time())),
    )


def giveaway_game_for_channel(channel: discord.abc.GuildChannel) -> str:
    if channel.name == CFG["channels"].get("sab_trading"):
        return "SAB"
    if channel.name == CFG["channels"].get("mm2_trading"):
        return "MM2"
    return "MIXED"


def giveaway_cooldown_remaining(guild_id: int) -> int:
    cooldown = max(0, int(CFG.get("giveaway_create_cooldown_seconds", 60)))
    if not cooldown:
        return 0
    now = time.monotonic()
    previous = bot.giveaway_cooldowns.get(guild_id, 0)
    remaining = cooldown - (now - previous)
    if remaining > 0:
        return max(1, int(remaining))
    bot.giveaway_cooldowns[guild_id] = now
    return 0


def missing_giveaway_role(guild: discord.Guild) -> Optional[str]:
    role_name = str(CFG.get("giveaway_required_role", "")).strip()
    if role_name and not discord.utils.get(guild.roles, name=role_name):
        return role_name
    return None


async def publish_giveaway(
    channel: discord.abc.Messageable,
    guild: discord.Guild,
    host: discord.Member,
    duration_seconds: int,
    winners_count: int,
    prize: str,
    game: str,
    start_delay: int = 0,
    image_url: Optional[str] = None,
) -> discord.Message:
    now = int(time.time())
    starts_at = now + start_delay
    ends_at = starts_at + duration_seconds
    scheduled = start_delay > 0
    booster_mult = giveaway_booster_multiplier(guild)
    gw_ping = discord.utils.get(guild.roles, name=CFG["roles"]["gw_ping"])
    msg = await send_v2_or_embed(
        channel,
        f"🎁 {prize}",
        giveaway_copy(
            guild,
            game,
            winners_count,
            str(host.id),
            starts_at,
            ends_at,
            booster_mult,
            scheduled=scheduled,
        ),
        COLOR_GOLD if scheduled else COLOR_SAB,
        "Scheduled Giveaway" if scheduled else "Live Giveaway",
        content=gw_ping.mention if gw_ping else None,
        mode="scheduled" if scheduled else "giveaway",
        entry_count=0,
        image_url=image_url,
    )
    status = "upcoming" if scheduled else "open"
    db.execute(
        """
        INSERT INTO giveaways (
            message_id, channel_id, game, prize, image_url, winners_count, host_id,
            starts_at, ends_at, status, booster_mult, entries_json, winners_json, created_at, updated_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            str(msg.id),
            str(channel.id),
            game,
            prize,
            image_url,
            winners_count,
            str(host.id),
            starts_at,
            ends_at,
            status,
            booster_mult,
            "[]",
            "[]",
            now,
            now,
        ),
    )
    await bot.sync_api(
        "giveaway",
        {
            "message_id": str(msg.id),
            "channel_id": str(channel.id),
            "game": game,
            "prize": prize,
            "image_url": image_url,
            "winners_count": winners_count,
            "host_id": str(host.id),
            "created_at": now,
            "starts_at": starts_at,
            "ends_at": ends_at,
            "booster_mult": booster_mult,
            "status": status,
            "entries": [],
            "winners": [],
        },
    )
    await record_audit(
        str(host.id),
        "giveaway_scheduled" if scheduled else "giveaway_created",
        prize,
        {"message_id": str(msg.id), "game": game, "starts_at": starts_at, "ends_at": ends_at},
    )
    return msg


async def confirm_giveaway_privately(
    host: discord.Member,
    guild: discord.Guild,
    message: discord.Message,
    scheduled: bool,
    starts_at: int,
) -> None:
    timing = f"Starts <t:{starts_at}:R>." if scheduled else "Entries are open now."
    try:
        await host.send(f"✓ Your giveaway was posted. {timing}\n{message.jump_url}")
    except discord.Forbidden:
        await bot.log_mod(
            guild,
            "GIVEAWAY CONFIRMATION DM BLOCKED",
            f"Could not DM the host of giveaway `{message.id}`. Their privacy settings may block server DMs.",
            COLOR_WARN,
        )


def parse_duration(s: str) -> int:
    m = re.fullmatch(r"(\d+)([smhdSMHD])", s.strip())
    if not m:
        return 0
    val, unit = int(m.group(1)), m.group(2).lower()
    return val * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]


def weighted_draw(guild: Optional[discord.Guild], user_ids: List[str], count: int, booster_mult: int) -> List[str]:
    pool: List[str] = []
    booster_role = discord.utils.get(guild.roles, name=CFG["roles"]["booster"]) if guild else None
    for uid in user_ids:
        weight = 1
        if guild and booster_role:
            member = guild.get_member(int(uid))
            if member and booster_role in member.roles:
                weight = max(1, booster_mult)
        pool.extend([uid] * weight)
    winners: List[str] = []
    available = set(user_ids)
    while available and len(winners) < count:
        weighted = [u for u in pool if u in available]
        pick = random.choice(weighted)
        winners.append(pick)
        available.remove(pick)
    return winners


async def finalize_giveaway(
    client: HubBot,
    g: dict,
    reroll_only: bool = False,
    actor_id: Optional[str] = None,
) -> None:
    entries: List[str] = json.loads(g.get("entries_json") or "[]")
    count = int(g["winners_count"])
    channel = client.get_channel(int(g["channel_id"]))

    winners = (
        weighted_draw(
            channel.guild if isinstance(channel, discord.TextChannel) else None,
            entries,
            count,
            int(g.get("booster_mult", 2)),
        )
        if entries
        else []
    )
    status = "ended" if winners else "empty"
    db.execute(
        "UPDATE giveaways SET status=?, winners_json=?, updated_at=? WHERE message_id=?",
        (status, json.dumps(winners), int(time.time()), g["message_id"]),
    )

    original_message: Optional[discord.Message] = None
    if isinstance(channel, discord.TextChannel):
        try:
            original_message = await channel.fetch_message(int(g["message_id"]))
        except discord.NotFound:
            await client.log_mod(
                channel.guild,
                "GIVEAWAY MESSAGE MISSING",
                f"Could not find giveaway `{g['message_id']}` to post its result.",
                COLOR_WARN,
            )
        except discord.Forbidden:
            await client.log_mod(
                channel.guild,
                "GIVEAWAY MESSAGE ACCESS DENIED",
                f"The bot cannot read giveaway `{g['message_id']}` to post its result.",
                COLOR_WARN,
            )
        except discord.HTTPException as exc:
            await client.log_mod(
                channel.guild,
                "GIVEAWAY MESSAGE FETCH FAILED",
                f"Could not fetch giveaway `{g['message_id']}`: {exc}",
                COLOR_WARN,
            )

        if original_message:
            mentions = ", ".join(f"<@{winner}>" for winner in winners)
            result_lines = [
                f"🎮 **Game** — {g.get('game', 'MIXED')}",
                f"🏆 **Winners** — {mentions}" if winners else "🏆 **Winners** — No valid entries",
                f"🎟 **Entries** — {len(entries)}",
                f"👑 **Host** — <@{g['host_id']}>",
                "🔒 Never share your password or login codes to claim a prize.",
            ]
            footer = "Reroll result" if reroll_only else "Official result"
            if _has_v2():
                result_view = build_card_layout(
                    f"🎁 {g['prize']}",
                    result_lines,
                    accent_color=COLOR_GOLD if winners else COLOR_MUTED,
                    footer=footer,
                    image_url=g.get("image_url"),
                )
                try:
                    await original_message.edit(view=result_view)
                except discord.HTTPException as exc:
                    await client.log_mod(
                        channel.guild,
                        "GIVEAWAY RESULT UPDATE FAILED",
                        f"Could not update giveaway `{g['message_id']}`: {exc}",
                        COLOR_WARN,
                    )
            else:
                result_embed = discord.Embed(
                    title=f"🎁 {g['prize']}",
                    description="\n".join(result_lines),
                    color=COLOR_GOLD if winners else COLOR_MUTED,
                )
                result_embed.set_footer(text=f"KINGONS HUB • {footer}")
                if g.get("image_url"):
                    result_embed.set_image(url=g["image_url"])
                try:
                    await original_message.edit(embed=result_embed, view=None)
                except discord.HTTPException as exc:
                    await client.log_mod(
                        channel.guild,
                        "GIVEAWAY RESULT UPDATE FAILED",
                        f"Could not update giveaway `{g['message_id']}`: {exc}",
                        COLOR_WARN,
                    )

            if winners:
                try:
                    await channel.send(
                        f"🎉 **{g['prize']}** — congratulations {mentions}!",
                        reference=original_message,
                        allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
                    )
                except discord.HTTPException as exc:
                    await client.log_mod(
                        channel.guild,
                        "GIVEAWAY WINNER ANNOUNCEMENT FAILED",
                        f"Could not announce winners for `{g['message_id']}`: {exc}",
                        COLOR_WARN,
                    )

    for w in winners:
        try:
            user = await client.fetch_user(int(w))
            await user.send(
                f"🎉 You won **{g['prize']}** in the Kingons giveaway! "
                f"Contact <@{g['host_id']}> to claim. Never share your password or login codes."
            )
        except discord.Forbidden:
            print(f"[giveaway_result] Winner {w} has DMs disabled.")
        except discord.HTTPException as exc:
            print(f"[giveaway_result] Could not DM winner {w}: {exc}")

    await record_audit(
        actor_id or str(client.user.id if client.user else "bot"),
        "giveaway_rerolled" if reroll_only else "giveaway_ended",
        g["prize"],
        {"message_id": str(g["message_id"]), "entries": len(entries), "winners": winners},
    )

    await client.sync_api(
        "giveaway",
        {
            "message_id": g["message_id"],
            "channel_id": g["channel_id"],
            "prize": g["prize"],
            "image_url": g.get("image_url"),
            "winners_count": count,
            "host_id": g["host_id"],
            "starts_at": g.get("starts_at", 0),
            "ends_at": g["ends_at"],
            "game": g.get("game", "MIXED"),
            "booster_mult": g.get("booster_mult", 1),
            "status": status,
            "entries": entries,
            "winners": winners,
        },
    )


if __name__ == "__main__":
    import sys
    sys.modules.setdefault("bot", sys.modules[__name__])

from bot_ui import _has_v2, build_card_layout, build_legacy_giveaway_view, send_v2_or_embed
import bot_events
import bot_commands
import bot_tickets

if __name__ == "__main__":
    if not TOKEN:
        raise RuntimeError("DISCORD_TOKEN is missing.")
    bot.run(TOKEN)
