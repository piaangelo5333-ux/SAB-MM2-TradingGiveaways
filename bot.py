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
        return json.load(f)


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


def _has_v2() -> bool:
    return all(
        hasattr(discord.ui, attr)
        for attr in ("LayoutView", "Container", "Section", "TextDisplay", "Separator", "ActionRow", "MediaGallery")
    ) and hasattr(discord, "MediaGalleryItem")


def _sep() -> "discord.ui.Separator":
    spacing = getattr(discord, "SeparatorSpacing", None)
    small = getattr(spacing, "small", 1) if spacing else 1
    return discord.ui.Separator(visible=True, spacing=small)


def build_card_layout(
    header: str,
    body_lines: List[str],
    accent_color: int,
    footer: str,
    custom_prefix: str = "hub",
    mode: str = "none",
    entry_count: int = 0,
    image_url: Optional[str] = None,
) -> "discord.ui.LayoutView":
    view = discord.ui.LayoutView(timeout=None)
    children: List[discord.ui.Item] = [
        discord.ui.TextDisplay(f"### ◈  {header}\n" + "\n".join(body_lines)),
        _sep(),
        discord.ui.TextDisplay(f"-# KINGONS HUB  •  {footer}"),
    ]
    if image_url:
        children.insert(
            1,
            discord.ui.MediaGallery(
                discord.MediaGalleryItem(media=image_url, description=header[:250])
            ),
        )

    if mode == "verify":
        row = discord.ui.ActionRow()
        btn = discord.ui.Button(label="✓ Verify Access", style=discord.ButtonStyle.success, custom_id=f"{custom_prefix}_verify_btn")

        async def _verify_cb(interaction: discord.Interaction):
            role = discord.utils.get(interaction.guild.roles, name=CFG["roles"]["verified"])
            if not role:
                await bot.log_mod(
                    interaction.guild,
                    "VERIFICATION ROLE MISSING",
                    f"Create the configured `{CFG['roles']['verified']}` role and grant the bot permission to assign it.",
                    COLOR_WARN,
                )
                await interaction.response.send_message(
                    "Verification is temporarily unavailable. Staff have been notified.",
                    ephemeral=True,
                )
                return
            if role in interaction.user.roles:
                await interaction.response.send_message("You're already verified — you're all set!", ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True)
            try:
                await interaction.user.add_roles(role, reason="Kingons verification")
            except discord.Forbidden:
                await bot.log_mod(
                    interaction.guild,
                    "VERIFICATION PERMISSION MISSING",
                    f"The bot could not assign `{role.name}`. Check its role position and Manage Roles permission.",
                    COLOR_WARN,
                )
                await interaction.followup.send(
                    "The bot couldn't grant your role. Staff have been notified.",
                    ephemeral=True,
                )
                return
            await interaction.followup.send(
                "You're verified! You can now access the trading and giveaway channels.",
                ephemeral=True,
            )

        btn.callback = _verify_cb
        row.add_item(btn)
        children.append(row)

    elif mode == "roles":
        row = discord.ui.ActionRow()
        specs = [
            ("※ SAB Trader", "sab", discord.ButtonStyle.primary, "hub_role_sab"),
            ("† MM2 Trader", "mm2", discord.ButtonStyle.danger, "hub_role_mm2"),
            ("◈ Giveaway Ping", "gw_ping", discord.ButtonStyle.secondary, "hub_role_gw"),
        ]
        for label, key, style, cid in specs:
            b = discord.ui.Button(label=label, style=style, custom_id=cid)

            async def _toggle_cb(interaction: discord.Interaction, k=key):
                role_name = CFG["roles"][k]
                role = discord.utils.get(interaction.guild.roles, name=role_name)
                if not role:
                    await bot.log_mod(
                        interaction.guild,
                        "ROLE SELECTOR CONFIGURATION",
                        f"Create the configured `{role_name}` role for the self-service role panel.",
                        COLOR_WARN,
                    )
                    await interaction.response.send_message(f"× Role `{role_name}` missing.", ephemeral=True)
                    return
                if role in interaction.user.roles:
                    await interaction.user.remove_roles(role)
                    await interaction.response.send_message(f"− Removed **{role_name}**", ephemeral=True)
                else:
                    await interaction.user.add_roles(role)
                    await interaction.response.send_message(f"+ Equipped **{role_name}**", ephemeral=True)

            b.callback = _toggle_cb
            row.add_item(b)
        children.append(row)

    elif mode in ("giveaway", "scheduled"):
        row = discord.ui.ActionRow()
        is_scheduled = mode == "scheduled"
        btn = discord.ui.Button(
            label="◷ Opens later" if is_scheduled else f"✧ Enter ({entry_count})",
            style=discord.ButtonStyle.secondary if is_scheduled else discord.ButtonStyle.success,
            custom_id="hub_gw_enter_v2",
            disabled=is_scheduled,
        )
        btn.callback = handle_giveaway_entry
        row.add_item(btn)
        children.append(row)

    elif mode == "trade":
        row = discord.ui.ActionRow()

        def _get_trade(msg_id: str):
            return db.fetch_one("SELECT * FROM trades WHERE message_id=?", (msg_id,))

        b_dm = discord.ui.Button(label="⇄ DM Trader", style=discord.ButtonStyle.primary, custom_id="hub_trade_dm_v2")
        b_ps = discord.ui.Button(label="◆ Private Server", style=discord.ButtonStyle.secondary, custom_id="hub_trade_ps_v2")
        b_bump = discord.ui.Button(label="↑ Bump", style=discord.ButtonStyle.secondary, custom_id="hub_trade_bump_v2")
        b_done = discord.ui.Button(label="✓ Completed", style=discord.ButtonStyle.success, custom_id="hub_trade_done_v2")

        async def _dm_cb(interaction: discord.Interaction):
            rec = _get_trade(str(interaction.message.id))
            if not rec:
                await interaction.response.send_message("× Trade not found.", ephemeral=True)
                return
            await interaction.response.send_message(f"⇄ DM <@{rec['user_id']}> to trade.", ephemeral=True)

        async def _ps_cb(interaction: discord.Interaction):
            rec = _get_trade(str(interaction.message.id))
            if not rec or not rec.get("private_server_link"):
                await interaction.response.send_message("◈ No private server link attached.", ephemeral=True)
                return
            await interaction.response.send_message(f"◆ Private Server: {rec['private_server_link']}", ephemeral=True)

        async def _bump_cb(interaction: discord.Interaction):
            rec = _get_trade(str(interaction.message.id))
            if not rec or str(interaction.user.id) != rec["user_id"]:
                await interaction.response.send_message("× Only owner can bump.", ephemeral=True)
                return
            now = int(time.time())
            if now - int(rec["last_bump"]) < CFG["trade_cooldown_sec"]:
                rem = CFG["trade_cooldown_sec"] - (now - int(rec["last_bump"]))
                await interaction.response.send_message(f"◈ Cooldown: **{rem}s** left.", ephemeral=True)
                return
            new_exp = now + int(CFG["trade_expiry_hours"]) * 3600
            db.execute("UPDATE trades SET last_bump=?, expires_at=? WHERE id=?", (now, new_exp, rec["id"]))
            await interaction.response.send_message("↑ Bumped & timer refreshed.", ephemeral=True)
            await bot.sync_api("trade", {**rec, "last_bump": now, "expires_at": new_exp})

        async def _done_cb(interaction: discord.Interaction):
            rec = _get_trade(str(interaction.message.id))
            if not rec:
                return
            is_staff = interaction.user.guild_permissions.manage_messages
            if str(interaction.user.id) != rec["user_id"] and not is_staff:
                await interaction.response.send_message("× Only owner or staff can close.", ephemeral=True)
                return
            db.execute("UPDATE trades SET status='completed' WHERE id=?", (rec["id"],))
            closed = build_card_layout(
                f"{rec['game']} TRADE  •  COMPLETED",
                [
                    f"◆ **Trader** — <@{rec['user_id']}>",
                    f"⇄ **Offering** — `{rec['offering']}`",
                    f"✧ **Wanting** — `{rec['wanting']}`",
                ],
                accent_color=COLOR_MUTED,
                footer="Archived • Components V2",
                mode="none",
            )
            await interaction.message.edit(view=closed)
            await interaction.response.send_message("✓ Trade marked completed.", ephemeral=True)
            await bot.sync_api("trade", {**rec, "status": "completed"})

        b_dm.callback = _dm_cb
        b_ps.callback = _ps_cb
        b_bump.callback = _bump_cb
        b_done.callback = _done_cb
        for b in (b_dm, b_ps, b_bump, b_done):
            row.add_item(b)
        children.append(row)

    container = discord.ui.Container(*children, accent_color=accent_color)
    view.add_item(container)
    return view


def build_legacy_giveaway_view(entry_count: int = 0, scheduled: bool = False) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    button = discord.ui.Button(
        label="◷ Opens later" if scheduled else f"✧ Enter ({entry_count})",
        style=discord.ButtonStyle.secondary if scheduled else discord.ButtonStyle.success,
        custom_id="hub_gw_enter_v2",
        disabled=scheduled,
    )
    button.callback = handle_giveaway_entry
    view.add_item(button)
    return view


async def send_v2_or_embed(
    target: discord.abc.Messageable,
    header: str,
    lines: List[str],
    accent_color: int,
    footer: str,
    content: Optional[str] = None,
    mode: str = "none",
    entry_count: int = 0,
    image_url: Optional[str] = None,
):
    if _has_v2():
        layout = build_card_layout(
            header,
            lines,
            accent_color,
            footer,
            mode=mode,
            entry_count=entry_count,
            image_url=image_url,
        )
        if content:
            await target.send(content=content, allowed_mentions=discord.AllowedMentions(roles=True))
        return await target.send(view=layout)
    emb = discord.Embed(title=f"◈ {header}", description="\n".join(lines), color=accent_color)
    emb.set_footer(text=f"KINGONS HUB • {footer}")
    if image_url:
        emb.set_image(url=image_url)
    view = None
    if mode in ("giveaway", "scheduled"):
        view = build_legacy_giveaway_view(entry_count, scheduled=mode == "scheduled")
    if content:
        await target.send(content=content, allowed_mentions=discord.AllowedMentions(roles=True))
    return await target.send(embed=emb, view=view)


class HubBot(commands.Bot):
    def __init__(self):
        super().__init__(command_prefix=CFG.get("prefix", "!"), intents=intents)
        self.http_session: Optional[aiohttp.ClientSession] = None
        self.trade_cooldowns: Dict[int, float] = {}
        self.last_trade_hashes: Dict[int, tuple] = {}
        self.giveaway_cooldowns: Dict[int, float] = {}
        self.config_reported_guilds: set[int] = set()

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
        if not self.http_session or not API_URL or not BOT_SYNC_SECRET:
            return
        if "127.0.0.1" in API_URL or "localhost" in API_URL:
            return
        body = json.dumps({"kind": kind, "data": data}).encode()
        sig = hmac.new(BOT_SYNC_SECRET.encode(), body, hashlib.sha256).hexdigest()
        try:
            async with self.http_session.post(
                API_URL,
                data=body,
                headers={"Content-Type": "application/json", "X-Signature": sig},
                timeout=aiohttp.ClientTimeout(total=6),
            ) as resp:
                if resp.status >= 400:
                    print(f"[sync] HTTP {resp.status} for {kind}")
        except Exception:
            pass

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
            starts_at, ends_at, status, booster_mult, entries_json, winners_json, updated_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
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


@bot.event
async def on_ready():
    print(f"Online: {bot.user} ({bot.user.id}) | V2={_has_v2()} | Postgres={db.IS_POSTGRES} | Sync={bool(API_URL and BOT_SYNC_SECRET)}")
    channel_keys = ("welcome", "mod_logs", "sab_trading", "mm2_trading", "giveaways")
    role_keys = ("verified", "sab", "mm2", "gw_ping")
    for guild in bot.guilds:
        if guild.id in bot.config_reported_guilds:
            continue
        missing_channels = [
            CFG["channels"][key]
            for key in channel_keys
            if CFG["channels"].get(key)
            and not discord.utils.get(guild.text_channels, name=CFG["channels"][key])
        ]
        missing_roles = [
            CFG["roles"][key]
            for key in role_keys
            if CFG["roles"].get(key) and not discord.utils.get(guild.roles, name=CFG["roles"][key])
        ]
        if missing_channels or missing_roles:
            details = []
            if missing_channels:
                details.append("Missing channels: " + ", ".join(f"`{name}`" for name in missing_channels))
            if missing_roles:
                details.append("Missing roles: " + ", ".join(f"`{name}`" for name in missing_roles))
            await bot.log_mod(guild, "KINGONS SETUP NEEDS ATTENTION", "\n".join(details), COLOR_WARN)
        bot.config_reported_guilds.add(guild.id)


@bot.event
async def on_member_join(member: discord.Member):
    ch = discord.utils.get(member.guild.text_channels, name=CFG["channels"]["welcome"])
    if ch:
        sab_channel = discord.utils.get(member.guild.text_channels, name=CFG["channels"]["sab_trading"])
        mm2_channel = discord.utils.get(member.guild.text_channels, name=CFG["channels"]["mm2_trading"])
        giveaway_channel = discord.utils.get(
            member.guild.text_channels,
            name=CFG["channels"].get("giveaways", ""),
        )
        trading_channels = [channel.mention for channel in (sab_channel, mm2_channel) if channel]
        welcome_lines = [
            f"◈ {member.mention} joined **{member.guild.name}**",
            "⇄ Trading is direct: head to the right channel and message the other member.",
        ]
        if trading_channels:
            welcome_lines.append("※ Trading channels — " + "  •  ".join(trading_channels))
        if giveaway_channel:
            welcome_lines.append(f"✧ Giveaways — {giveaway_channel.mention}")
        else:
            welcome_lines.append("✧ Keep an eye on the server for the next giveaway.")
        welcome_lines.append(f"✧ **Roster** — `{member.guild.member_count}`")
        await send_v2_or_embed(
            ch,
            "WELCOME TO KINGONS",
            welcome_lines,
            COLOR_SAB,
            "Giveaways · Trading · Community",
        )
    watch = db.fetch_one("SELECT reason FROM watchlist WHERE user_id=?", (str(member.id),))
    if watch:
        await bot.log_mod(member.guild, "WATCHLIST JOIN", f"{member.mention}: `{watch['reason']}`", COLOR_WARN)


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        return
    lower = message.content.lower()
    if any(dom in lower for dom in CFG.get("blocked_domains", [])):
        try:
            await message.delete()
            await message.author.timeout(discord.utils.utcnow() + datetime.timedelta(hours=1), reason="Phishing link")
        except Exception:
            pass
        await bot.log_mod(message.guild, "PHISHING BLOCKED", f"From {message.author.mention} in <#{message.channel.id}>")
        await bot.sync_api("audit", {"actor_id": str(bot.user.id), "action": "phishing_block", "target": str(message.author.id)})
        return
    await bot.process_commands(message)


@bot.event
async def on_command_error(ctx: commands.Context, error: commands.CommandError):
    if isinstance(error, commands.CommandNotFound):
        return
    if isinstance(error, commands.MissingPermissions):
        await ctx.reply("You need the required staff permission to use that command.")
        return
    if isinstance(error, commands.MissingRequiredArgument):
        await ctx.reply(f"Missing `{error.param.name}`. Use `!help` for command formats.")
        return
    if isinstance(error, commands.BadArgument):
        await ctx.reply("That command argument doesn't look right. Use `!help` for examples.")
        return
    if isinstance(error, commands.CommandError):
        print(f"[command_error] {ctx.command}: {error}")
        await ctx.reply("The command couldn't be completed. Staff can review the bot logs.")


@bot.command(name="help")
async def help_command(ctx):
    help_lines = [
        "**Giveaways** — staff use `!giveaway 1h 2x Prize --image https://...` or `/giveaway`.",
        "**Schedule** — staff use `!schedule 2h 1d 2x Prize --image https://...` or `/schedule_giveaway`.",
        "**Entry** — click the giveaway button; click again to withdraw.",
        "**Trading** — use the SAB/MM2 channels and message members directly.",
        "**Roles** — use the role panel to opt in or out of giveaway pings.",
        "**Safety** — never share passwords or login codes to claim prizes.",
    ]
    try:
        await send_v2_or_embed(ctx.author, "KINGONS QUICK GUIDE", help_lines, COLOR_SAB, "Giveaways · Trading")
        await ctx.reply("I sent the Kingons guide to your DMs.", delete_after=8)
    except discord.Forbidden:
        await ctx.reply("I couldn't DM you. Check your server privacy settings and try `!help` again.")


@bot.command()
@commands.has_permissions(administrator=True)
async def post_verify(ctx):
    role = discord.utils.get(ctx.guild.roles, name=CFG["roles"]["verified"])
    if not role:
        await ctx.reply(
            f"Create the `{CFG['roles']['verified']}` role and give the bot permission to assign it, then retry."
        )
        return
    await send_v2_or_embed(
        ctx.channel,
        "WELCOME TO KINGONS",
        [
            f"Verification gives you the **{role.name}** role so you can access trading and giveaways.",
            "Click **Verify Access** once. You'll receive a private confirmation when you're ready.",
            "🔒 Verification never asks for your password, login code, or account details.",
        ],
        COLOR_SAB,
        "Safe · Simple · One click",
        mode="verify",
    )
    await ctx.message.delete()


@bot.command()
@commands.has_permissions(administrator=True)
async def post_roles(ctx):
    await send_v2_or_embed(
        ctx.channel,
        "CHOOSE YOUR COMMUNITY ROLES",
        [
            f"※ **{CFG['roles']['sab']}** — opt in to SAB community updates.",
            f"† **{CFG['roles']['mm2']}** — opt in to MM2 community updates.",
            f"◈ **{CFG['roles']['gw_ping']}** — opt in to giveaway announcements.",
            "Click a role again any time to remove it.",
        ],
        COLOR_SAB,
        "Components V2",
        mode="roles",
    )
    await ctx.message.delete()


@bot.command()
@commands.has_permissions(administrator=True)
async def post_rules(ctx):
    await send_v2_or_embed(
        ctx.channel,
        "HUB CHARTER",
        [
            "1. **Trading & Giveaways only** — use the right game channel and message members directly.",
            "2. **Join giveaways in Discord** — follow each event's rules and use its entry button.",
            "3. **Keep it safe** — never share passwords or login codes, even to claim a prize. Report suspicious links to staff.",
        ],
        COLOR_GOLD,
        "Components V2",
    )
    await ctx.message.delete()


@bot.command()
@commands.has_permissions(manage_messages=True)
async def giveaway(ctx, duration: str, winners_spec: str, *, prize_spec: str):
    sec = parse_duration(duration)
    m = re.fullmatch(r"(\d+)x", winners_spec.strip().lower())
    try:
        prize, image_url = split_giveaway_prize_and_image(prize_spec)
    except ValueError as exc:
        await ctx.send(f"× {exc}", delete_after=8)
        return
    if sec <= 0 or sec > 365 * 86400 or not m or not prize or len(prize) > 160:
        await ctx.send("× Usage: `!giveaway 1h 2x Prize Name --image https://example.com/prize.png`", delete_after=8)
        return
    winners_count = int(m.group(1))
    if not 1 <= winners_count <= 25:
        await ctx.send("× Winner count must be between 1 and 25.", delete_after=8)
        return
    missing_role = missing_giveaway_role(ctx.guild)
    if missing_role:
        await bot.log_mod(ctx.guild, "GIVEAWAY ROLE MISSING", f"Create configured role `{missing_role}` before starting giveaways.", COLOR_WARN)
        await ctx.send("× Giveaway requirements are misconfigured. Staff have been notified.", delete_after=8)
        return
    remaining = giveaway_cooldown_remaining(ctx.guild.id)
    if remaining:
        await ctx.send(f"◈ Please wait {remaining}s before announcing another giveaway.", delete_after=8)
        return

    msg = await publish_giveaway(
        ctx.channel,
        ctx.guild,
        ctx.author,
        sec,
        winners_count,
        prize,
        giveaway_game_for_channel(ctx.channel),
        image_url=image_url,
    )
    try:
        await ctx.message.delete()
    except discord.Forbidden:
        await bot.log_mod(ctx.guild, "GIVEAWAY COMMAND CLEANUP FAILED", "The bot needs Manage Messages to remove giveaway commands.", COLOR_WARN)
    await confirm_giveaway_privately(ctx.author, ctx.guild, msg, scheduled=False, starts_at=int(time.time()))


@bot.command()
@commands.has_permissions(manage_messages=True)
async def schedule(ctx, start_after: str, duration: str, winners_spec: str, *, prize_spec: str):
    start_delay = parse_duration(start_after)
    duration_seconds = parse_duration(duration)
    match = re.fullmatch(r"(\d+)x", winners_spec.strip().lower())
    try:
        prize, image_url = split_giveaway_prize_and_image(prize_spec)
    except ValueError as exc:
        await ctx.send(f"× {exc}", delete_after=10)
        return
    if (
        start_delay <= 0
        or start_delay > 90 * 86400
        or duration_seconds <= 0
        or duration_seconds > 365 * 86400
        or not match
        or not prize
        or len(prize) > 160
    ):
        await ctx.send(
            "× Usage: `!schedule 2h 1d 2x Prize Name --image https://example.com/prize.png` "
            "(start delay, run time, winners, prize).",
            delete_after=10,
        )
        return
    winners_count = int(match.group(1))
    if not 1 <= winners_count <= 25:
        await ctx.send("× Winner count must be between 1 and 25.", delete_after=8)
        return
    missing_role = missing_giveaway_role(ctx.guild)
    if missing_role:
        await bot.log_mod(ctx.guild, "GIVEAWAY ROLE MISSING", f"Create configured role `{missing_role}` before scheduling giveaways.", COLOR_WARN)
        await ctx.send("× Giveaway requirements are misconfigured. Staff have been notified.", delete_after=8)
        return
    remaining = giveaway_cooldown_remaining(ctx.guild.id)
    if remaining:
        await ctx.send(f"◈ Please wait {remaining}s before scheduling another giveaway.", delete_after=8)
        return

    msg = await publish_giveaway(
        ctx.channel,
        ctx.guild,
        ctx.author,
        duration_seconds,
        winners_count,
        prize,
        giveaway_game_for_channel(ctx.channel),
        start_delay=start_delay,
        image_url=image_url,
    )
    try:
        await ctx.message.delete()
    except discord.Forbidden:
        await bot.log_mod(ctx.guild, "GIVEAWAY COMMAND CLEANUP FAILED", "The bot needs Manage Messages to remove giveaway commands.", COLOR_WARN)
    await confirm_giveaway_privately(
        ctx.author,
        ctx.guild,
        msg,
        scheduled=True,
        starts_at=int(time.time()) + start_delay,
    )


@bot.command()
@commands.has_permissions(manage_messages=True)
async def reroll(ctx, message_id: str):
    row = db.fetch_one("SELECT * FROM giveaways WHERE message_id=?", (message_id,))
    if not row:
        await ctx.send("× Giveaway not found.")
        return
    if row["status"] == "open" or row["status"] == "upcoming":
        await ctx.send("× End the giveaway before rerolling its result.")
        return
    await finalize_giveaway(bot, row, reroll_only=True, actor_id=str(ctx.author.id))


@bot.command()
@commands.has_permissions(manage_messages=True)
async def end(ctx, message_id: str):
    row = db.fetch_one("SELECT * FROM giveaways WHERE message_id=?", (message_id,))
    if not row:
        await ctx.send("× Giveaway not found.")
        return
    await finalize_giveaway(bot, row, reroll_only=False, actor_id=str(ctx.author.id))


async def slash_publish_giveaway(
    interaction: discord.Interaction,
    prize: str,
    duration: str,
    winners_count: int,
    game: str,
    start_after: str = "",
    image_url: Optional[str] = None,
) -> None:
    guild = interaction.guild
    if not guild or not isinstance(interaction.user, discord.Member):
        await interaction.response.send_message("Giveaways can only be created inside a server.", ephemeral=True)
        return
    if not interaction.user.guild_permissions.manage_messages:
        await interaction.response.send_message("You need Manage Messages permission to create giveaways.", ephemeral=True)
        return
    if not prize.strip() or len(prize) > 160 or not 1 <= winners_count <= 25:
        await interaction.response.send_message("Enter a prize (up to 160 characters) and 1–25 winners.", ephemeral=True)
        return
    try:
        image_url = normalize_prize_image_url(image_url)
    except ValueError as exc:
        await interaction.response.send_message(str(exc), ephemeral=True)
        return
    game = game.upper().strip()
    if game not in ("SAB", "MM2", "MIXED"):
        await interaction.response.send_message("Game must be SAB, MM2, or MIXED.", ephemeral=True)
        return

    duration_seconds = parse_duration(duration)
    start_delay = parse_duration(start_after) if start_after else 0
    if duration_seconds <= 0 or duration_seconds > 365 * 86400:
        await interaction.response.send_message("Run time must be between 1 second and 365 days (examples: `1h`, `2d`).", ephemeral=True)
        return
    if start_after and (start_delay <= 0 or start_delay > 90 * 86400):
        await interaction.response.send_message("Start delay must be between 1 second and 90 days (examples: `30m`, `2h`).", ephemeral=True)
        return
    missing_role = missing_giveaway_role(guild)
    if missing_role:
        await bot.log_mod(guild, "GIVEAWAY ROLE MISSING", f"Create configured role `{missing_role}` before starting giveaways.", COLOR_WARN)
        await interaction.response.send_message("Giveaway requirements are misconfigured. Staff have been notified.", ephemeral=True)
        return
    remaining = giveaway_cooldown_remaining(guild.id)
    if remaining:
        await interaction.response.send_message(f"Please wait {remaining}s before creating another giveaway.", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)
    try:
        message = await publish_giveaway(
            interaction.channel,
            guild,
            interaction.user,
            duration_seconds,
            winners_count,
            prize.strip(),
            game,
            start_delay=start_delay,
            image_url=image_url,
        )
    except discord.HTTPException as exc:
        await bot.log_mod(guild, "GIVEAWAY POST FAILED", f"Could not post giveaway `{prize.strip()}`: {exc}", COLOR_WARN)
        await interaction.followup.send("Discord couldn't post the giveaway. Staff can check the bot logs.", ephemeral=True)
        return

    await interaction.followup.send(
        f"Giveaway {'scheduled' if start_delay else 'created'} in {interaction.channel.mention}.\n{message.jump_url}",
        ephemeral=True,
    )


@bot.tree.command(name="help", description="Show the Kingons giveaway and trading guide")
async def slash_help(interaction: discord.Interaction):
    embed = discord.Embed(
        title="KINGONS QUICK GUIDE",
        description=(
            "**Giveaways** — click the entry button; click again to withdraw.\n"
            "**Prize images** — staff can add a public HTTPS image link when creating a giveaway.\n"
            "**Commands** — use `/giveaway` or `/schedule_giveaway` for prize options.\n"
            "**Trading** — use the SAB/MM2 channels and message members directly.\n"
            "**Roles** — opt in or out of giveaway pings through the role panel.\n"
            "**Safety** — never share passwords or login codes to claim prizes."
        ),
        color=COLOR_SAB,
    )
    embed.set_footer(text="KINGONS HUB • Giveaways · Trading")
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="giveaway", description="Create an immediate giveaway")
@discord.app_commands.describe(
    prize="The prize name shown at the top of the giveaway",
    duration="How long entries stay open (for example 1h or 2d)",
    winners_count="Number of winners (1–25)",
    game="Which game the prize is for",
    image_url="Optional public HTTPS image link for the pet or item",
)
async def slash_giveaway(
    interaction: discord.Interaction,
    prize: str,
    duration: str,
    winners_count: int,
    game: str = "MIXED",
    image_url: Optional[str] = None,
):
    await slash_publish_giveaway(interaction, prize, duration, winners_count, game, image_url=image_url)


@bot.tree.command(name="schedule_giveaway", description="Schedule a giveaway to open later")
@discord.app_commands.describe(
    prize="The prize name shown at the top of the giveaway",
    start_after="Delay before entries open (for example 30m or 2h)",
    duration="How long entries stay open (for example 1h or 2d)",
    winners_count="Number of winners (1–25)",
    game="Which game the prize is for",
    image_url="Optional public HTTPS image link for the pet or item",
)
async def slash_schedule_giveaway(
    interaction: discord.Interaction,
    prize: str,
    start_after: str,
    duration: str,
    winners_count: int,
    game: str = "MIXED",
    image_url: Optional[str] = None,
):
    await slash_publish_giveaway(
        interaction,
        prize,
        duration,
        winners_count,
        game,
        start_after=start_after,
        image_url=image_url,
    )


@bot.command()
@commands.has_permissions(manage_messages=True)
async def drop(ctx, *, prize: str):
    view = discord.ui.View(timeout=300)
    claimed = {"done": False}

    async def claim_cb(interaction: discord.Interaction):
        if claimed["done"]:
            await interaction.response.send_message("× Already claimed.", ephemeral=True)
            return
        claimed["done"] = True
        for item in view.children:
            item.disabled = True
        await interaction.message.edit(view=view)
        await interaction.response.send_message(f"★ Claimed **{prize}**!", ephemeral=True)
        await ctx.send(f"✧ **Flash Drop** claimed by {interaction.user.mention} → `{prize}`")

    btn = discord.ui.Button(label="✧ Claim Drop", style=discord.ButtonStyle.success)
    btn.callback = claim_cb
    view.add_item(btn)
    await ctx.send(f"### ◈ FLASH DROP\n✧ **Prize** — `{prize}`\n-# First verified click wins.", view=view)
    await ctx.message.delete()


class TradeModal(discord.ui.Modal, title="⇄ Post Trade Ad"):
    game = discord.ui.TextInput(label="Game (SAB or MM2)", placeholder="SAB", max_length=8)
    offering = discord.ui.TextInput(label="Offering", placeholder="Strawberry Elephant", max_length=120)
    wanting = discord.ui.TextInput(label="Wanting", placeholder="Harvester / Offers", max_length=120)
    ps_link = discord.ui.TextInput(label="Private Server Link (optional)", required=False, max_length=200)

    async def on_submit(self, interaction: discord.Interaction):
        game_val = self.game.value.strip().upper()
        if game_val not in ("SAB", "MM2"):
            await interaction.response.send_message("× Game must be `SAB` or `MM2`.", ephemeral=True)
            return
        now = time.time()
        if now - bot.trade_cooldowns.get(interaction.user.id, 0) < CFG["trade_cooldown_sec"]:
            await interaction.response.send_message("◈ Trade cooldown active.", ephemeral=True)
            return
        sig_hash = hashlib.sha256(f"{game_val}:{self.offering.value}:{self.wanting.value}".encode()).hexdigest()
        prev_hash, prev_ts = bot.last_trade_hashes.get(interaction.user.id, ("", 0))
        if sig_hash == prev_hash and now - prev_ts < 600:
            await interaction.response.send_message("× Duplicate listing blocked.", ephemeral=True)
            return
        ch_name = CFG["channels"]["sab_trading"] if game_val == "SAB" else CFG["channels"]["mm2_trading"]
        ch = discord.utils.get(interaction.guild.text_channels, name=ch_name)
        if not ch:
            await interaction.response.send_message(f"× Channel `{ch_name}` missing.", ephemeral=True)
            return

        bot.trade_cooldowns[interaction.user.id] = now
        bot.last_trade_hashes[interaction.user.id] = (sig_hash, now)
        trusted_role = discord.utils.get(interaction.guild.roles, name=CFG["roles"]["trusted"])
        is_trusted = 1 if (trusted_role and trusted_role in interaction.user.roles) else 0
        trade_id = f"tr_{int(now)}_{interaction.user.id}"
        expires_at = int(now) + int(CFG["trade_expiry_hours"]) * 3600
        badge = "  `◆ TRUSTED`" if is_trusted else ""

        msg = await send_v2_or_embed(
            ch,
            f"{game_val} TRADE LISTING",
            [
                f"◈ **Trader** — {interaction.user.mention}{badge}",
                f"⇄ **Offering** — `{self.offering.value}`",
                f"✧ **Wanting** — `{self.wanting.value}`",
                f"◆ **Expires** — <t:{expires_at}:R>",
            ],
            COLOR_SAB if game_val == "SAB" else COLOR_MM2,
            f"{game_val} Board • Components V2",
            mode="trade",
        )

        payload = {
            "id": trade_id,
            "message_id": str(msg.id),
            "channel_id": str(ch.id),
            "user_id": str(interaction.user.id),
            "username": str(interaction.user),
            "trusted": is_trusted,
            "game": game_val,
            "offering": self.offering.value,
            "wanting": self.wanting.value,
            "private_server_link": self.ps_link.value or None,
            "status": "active",
            "last_bump": int(now),
            "created_at": int(now),
            "expires_at": expires_at,
        }
        db.execute(
            """
            INSERT INTO trades (id, message_id, channel_id, user_id, username, trusted, game, offering, wanting, private_server_link, status, last_bump, created_at, expires_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                payload["id"], payload["message_id"], payload["channel_id"], payload["user_id"],
                payload["username"], payload["trusted"], payload["game"], payload["offering"],
                payload["wanting"], payload["private_server_link"], payload["status"],
                payload["last_bump"], payload["created_at"], payload["expires_at"],
            ),
        )
        await interaction.response.send_message(f"✓ Posted in <#{ch.id}>.", ephemeral=True)
        await bot.sync_api("trade", payload)


@bot.tree.command(name="trade", description="Open the SAB/MM2 trade ad builder")
async def slash_trade(interaction: discord.Interaction):
    await interaction.response.send_modal(TradeModal())


@bot.tree.command(name="vouch", description="Log a completed trade proof")
async def slash_vouch(interaction: discord.Interaction, user: discord.Member, item: str, proof: discord.Attachment):
    if user.id == interaction.user.id:
        await interaction.response.send_message("× Cannot vouch for yourself.", ephemeral=True)
        return
    if not proof.content_type or not proof.content_type.startswith("image/"):
        await interaction.response.send_message("× Proof must be an image.", ephemeral=True)
        return

    now = int(time.time())
    db.execute(
        "INSERT INTO vouches (target_user_id, voucher_user_id, item, proof_url, status, created_at) VALUES (?,?,?,?,'valid',?)",
        (str(user.id), str(interaction.user.id), item, proof.url, now),
    )
    row = db.fetch_one("SELECT COUNT(*) AS c FROM vouches WHERE target_user_id=? AND status='valid'", (str(user.id),))
    total = int(row["c"]) if row else 0

    if total >= int(CFG.get("trusted_vouch_threshold", 10)):
        t_role = discord.utils.get(interaction.guild.roles, name=CFG["roles"]["trusted"])
        if t_role and t_role not in user.roles:
            await user.add_roles(t_role, reason="Trusted Trader vouch milestone")

    proof_ch = discord.utils.get(interaction.guild.text_channels, name=CFG["channels"]["trade_proofs"])
    if proof_ch:
        await send_v2_or_embed(
            proof_ch,
            "VERIFIED VOUCH",
            [
                f"◆ **Trader** — {user.mention}  •  `{total}` vouches",
                f"⇄ **From** — {interaction.user.mention}",
                f"✧ **Item** — `{item}`",
                f"◈ **Proof** — {proof.url}",
            ],
            COLOR_OK,
            "Proof Logged • Components V2",
        )

    await interaction.response.send_message(f"✓ Vouch logged (`{total}` total).", ephemeral=True)
    await bot.sync_api("vouch", {"target_user_id": str(user.id), "voucher_user_id": str(interaction.user.id), "item": item, "proof_url": proof.url})


@bot.tree.command(name="report", description="Report a scammer to staff")
async def slash_report(interaction: discord.Interaction, user: discord.Member, reason: str, proof_url: Optional[str] = None):
    now = int(time.time())
    if db.IS_POSTGRES:
        db.execute(
            "INSERT INTO watchlist (user_id, reason, added_at) VALUES (?,?,?) ON CONFLICT (user_id) DO UPDATE SET reason=EXCLUDED.reason",
            (str(user.id), reason, now),
        )
    else:
        db.execute("INSERT OR REPLACE INTO watchlist (user_id, reason, added_at) VALUES (?,?,?)", (str(user.id), reason, now))
    db.execute(
        "INSERT INTO reports (reporter_id, target_id, reason, proof_url, status, created_at) VALUES (?,?,?,?,'open',?)",
        (str(interaction.user.id), str(user.id), reason, proof_url, now),
    )
    await bot.log_mod(
        interaction.guild,
        "SCAM REPORT",
        f"× **Reporter** — {interaction.user.mention}\n◆ **Target** — {user.mention}\n◈ **Reason** — `{reason}`",
        COLOR_MM2,
    )
    await interaction.response.send_message("✓ Report filed.", ephemeral=True)
    await bot.sync_api("report", {"reporter_id": str(interaction.user.id), "target_id": str(user.id), "reason": reason, "proof_url": proof_url})


if __name__ == "__main__":
    if not TOKEN:
        raise RuntimeError("DISCORD_TOKEN is missing.")
    bot.run(TOKEN)
