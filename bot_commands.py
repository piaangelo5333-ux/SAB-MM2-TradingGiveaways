import hashlib
import re
import time
from typing import Optional

import db
import discord
from discord.ext import commands

from bot import (
    CFG,
    COLOR_GOLD,
    COLOR_MM2,
    COLOR_OK,
    COLOR_SAB,
    COLOR_WARN,
    bot,
    confirm_giveaway_privately,
    finalize_giveaway,
    giveaway_cooldown_remaining,
    giveaway_game_for_channel,
    missing_giveaway_role,
    normalize_prize_image_url,
    parse_duration,
    publish_giveaway,
    send_v2_or_embed,
    split_giveaway_prize_and_image,
)

_FAQ_ENTRIES = (
    (
        "How do I post a trade?",
        "Use `/trade` and fill in the game, what you offer, and what you want. Check the listing before confirming.",
        ("trade", "post", "listing", "offer"),
    ),
    (
        "How do I enter a giveaway?",
        "Open the giveaway in Discord and press its entry button. Press again to withdraw if you change your mind.",
        ("giveaway", "enter", "join", "entry"),
    ),
    (
        "Where can I see trades and giveaways?",
        "Browse the live community hub at https://sab-mm2-tradinggiveaways.onrender.com/ and use its Discord links to contact members.",
        ("website", "hub", "browse", "site"),
    ),
    (
        "Does Kingons provide a middleman?",
        "No. Kingons is a trading and giveaway community. Staff do not hold items, broker, guarantee, or reimburse trades.",
        ("middleman", "cross-trade", "cross trade", "broker"),
    ),
    (
        "How do I get help or report a concern?",
        "Use the private support ticket panel and choose the matching topic. Never include passwords or login codes.",
        ("help", "ticket", "report", "support", "scam"),
    ),
    (
        "How do I get trading or giveaway roles?",
        "Use the server role panel to opt in to SAB, MM2, or giveaway updates when those roles are available.",
        ("role", "roles", "ping", "notification"),
    ),
    (
        "How do I keep my account safe?",
        "Never share passwords, login/2FA codes, QR codes, or account access. Follow each game's rules and avoid suspicious links.",
        ("safety", "password", "login", "code", "secure"),
    ),
)
_POLL_EMOJIS = ("1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣")


def _search_faq(query: str, limit: int = 5) -> list[tuple[str, str]]:
    terms = set(re.findall(r"[a-z0-9]+", query.casefold()))
    if not terms:
        return [(question, answer) for question, answer, _ in _FAQ_ENTRIES[:limit]]

    matches = []
    for question, answer, keywords in _FAQ_ENTRIES:
        searchable = " ".join((question, answer, *keywords)).casefold()
        score = sum(term in searchable for term in terms)
        if score:
            matches.append((score, question, answer))
    matches.sort(key=lambda result: result[0], reverse=True)
    return [(question, answer) for _, question, answer in matches[:limit]]


def _parse_poll_choices(value: str) -> list[str]:
    choices = [choice.strip() for choice in value.split("|")]
    if not 2 <= len(choices) <= len(_POLL_EMOJIS):
        raise ValueError("Provide 2–5 choices separated by `|`.")
    if any(not choice for choice in choices):
        raise ValueError("Poll choices can't be empty.")
    if any(len(choice) > 80 for choice in choices):
        raise ValueError("Each poll choice must be 80 characters or fewer.")
    if len({choice.casefold() for choice in choices}) != len(choices):
        raise ValueError("Poll choices must be unique.")
    return choices


@bot.command(name="help")
async def help_command(ctx):
    help_lines = [
        "**Giveaways** — staff use `!giveaway 1h 2x Prize --image https://...` or `/giveaway`.",
        "**Schedule** — staff use `!schedule 2h 1d 2x Prize --image https://...` or `/schedule_giveaway`.",
        "**Entry** — click the giveaway button; click again to withdraw.",
        "**Trading** — use the SAB/MM2 channels and message members directly.",
        "**Roles** — use the role panel to opt in or out of giveaway pings.",
        "**Support** — open a private ticket from the server ticket panel.",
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
    await interaction.response.defer(ephemeral=True, thinking=True)
    missing_role = missing_giveaway_role(guild)
    if missing_role:
        await bot.log_mod(guild, "GIVEAWAY ROLE MISSING", f"Create configured role `{missing_role}` before starting giveaways.", COLOR_WARN)
        await interaction.followup.send("Giveaway requirements are misconfigured. Staff have been notified.", ephemeral=True)
        return
    remaining = giveaway_cooldown_remaining(guild.id)
    if remaining:
        await interaction.followup.send(f"Please wait {remaining}s before creating another giveaway.", ephemeral=True)
        return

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
            "**Support** — open a private ticket from the server ticket panel.\n"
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
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("Trade ads can only be posted inside a server.", ephemeral=True)
            return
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

        await interaction.response.defer(ephemeral=True, thinking=True)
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
        await interaction.followup.send(f"✓ Posted in <#{ch.id}>.", ephemeral=True)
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

    await interaction.response.defer(ephemeral=True, thinking=True)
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

    await interaction.followup.send(f"✓ Vouch logged (`{total}` total).", ephemeral=True)
    await bot.sync_api("vouch", {"target_user_id": str(user.id), "voucher_user_id": str(interaction.user.id), "item": item, "proof_url": proof.url})


@bot.tree.command(name="report", description="Report a scammer to staff")
async def slash_report(interaction: discord.Interaction, user: discord.Member, reason: str, proof_url: Optional[str] = None):
    await interaction.response.defer(ephemeral=True, thinking=True)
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
    await interaction.followup.send("✓ Report filed.", ephemeral=True)
    await bot.sync_api("report", {"reporter_id": str(interaction.user.id), "target_id": str(user.id), "reason": reason, "proof_url": proof_url})


@bot.tree.command(name="checklist", description="Show a quick checklist for new Kingons members")
async def slash_checklist(interaction: discord.Interaction):
    embed = discord.Embed(
        title="WELCOME CHECKLIST",
        description=(
            "1. Read the server rules and keep your account details private.\n"
            "2. Choose SAB/MM2 and giveaway roles from the role panel.\n"
            "3. Use the correct trading channel and make clear offers.\n"
            "4. Find live listings and giveaways on the Kingons website.\n"
            "5. Use the support panel if you need staff help.\n\n"
            "**Safety:** Kingons does not provide middlemen or guarantee trades."
        ),
        color=COLOR_SAB,
    )
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="faq", description="Search answers to common Kingons questions")
@discord.app_commands.describe(query="Search for trades, giveaways, roles, tickets, or safety")
async def slash_faq(interaction: discord.Interaction, query: Optional[str] = None):
    results = _search_faq(query or "")
    if not results:
        await interaction.response.send_message(
            "I couldn't find a matching FAQ. Try `trade`, `giveaway`, `role`, `ticket`, or `safety`.",
            ephemeral=True,
        )
        return
    description = "\n\n".join(f"**{question}**\n{answer}" for question, answer in results)
    embed = discord.Embed(title="KINGONS FAQ", description=description, color=COLOR_SAB)
    embed.set_footer(text="Need more help? Open a support ticket.")
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="safety", description="Show account and trading safety tips")
async def slash_safety(interaction: discord.Interaction):
    embed = discord.Embed(
        title="TRADE SAFELY",
        description=(
            "• Never share passwords, login/2FA codes, QR codes, or account access.\n"
            "• Avoid suspicious links, downloads, and urgent or pressured offers.\n"
            "• Check each game's current rules before arranging any cross-trade.\n"
            "• Kingons staff do not hold items, broker, guarantee, or reimburse trades.\n"
            "• Report concerns through the private support ticket panel."
        ),
        color=COLOR_GOLD,
    )
    embed.set_footer(text="Pause and ask staff if something feels wrong.")
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="suggest", description="Send a community suggestion to Kingons staff")
@discord.app_commands.describe(suggestion="Your idea (do not include passwords or private account details)")
async def slash_suggest(interaction: discord.Interaction, suggestion: str):
    if not interaction.guild:
        await interaction.response.send_message("Suggestions can only be sent inside a server.", ephemeral=True)
        return
    suggestion = suggestion.strip()
    if not suggestion or len(suggestion) > 1000:
        await interaction.response.send_message("Write a suggestion between 1 and 1,000 characters.", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True, thinking=True)
    logged = await bot.log_mod(
        interaction.guild,
        "COMMUNITY SUGGESTION",
        f"**From** — {interaction.user.mention}\n\n{suggestion}",
        COLOR_SAB,
    )
    if not logged:
        await interaction.followup.send(
            "Your suggestion couldn't be delivered because the staff log channel is unavailable. Please open a support ticket instead.",
            ephemeral=True,
        )
        return
    await interaction.followup.send("Your suggestion was sent to the staff team. Thanks for helping improve Kingons!", ephemeral=True)


@bot.tree.command(name="poll", description="Post a simple reaction poll")
@discord.app_commands.describe(
    question="What should the community vote on?",
    choices="Enter 2–5 choices separated by | (example: SAB | MM2)",
)
async def slash_poll(interaction: discord.Interaction, question: str, choices: str):
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        await interaction.response.send_message("Polls can only be posted inside a server.", ephemeral=True)
        return
    if not interaction.user.guild_permissions.manage_messages:
        await interaction.response.send_message("You need Manage Messages permission to post a poll.", ephemeral=True)
        return
    question = question.strip()
    if not question or len(question) > 200:
        await interaction.response.send_message("The poll question must be between 1 and 200 characters.", ephemeral=True)
        return
    try:
        poll_choices = _parse_poll_choices(choices)
    except ValueError as exc:
        await interaction.response.send_message(str(exc), ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True, thinking=True)
    description = "\n".join(f"{_POLL_EMOJIS[index]}  {choice}" for index, choice in enumerate(poll_choices))
    embed = discord.Embed(title=question, description=description, color=COLOR_SAB)
    embed.set_footer(text=f"Community poll · {len(poll_choices)} choices")
    try:
        message = await interaction.channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        for emoji in _POLL_EMOJIS[:len(poll_choices)]:
            await message.add_reaction(emoji)
    except discord.Forbidden:
        await interaction.followup.send("I couldn't post the poll or add reactions. Check channel permissions.", ephemeral=True)
        return
    except discord.HTTPException as exc:
        print(f"[poll] Could not publish poll in guild {interaction.guild.id}: {exc}")
        await interaction.followup.send("Discord couldn't finish posting the poll. Staff can check the bot logs.", ephemeral=True)
        return

    await interaction.followup.send(f"Poll posted: {message.jump_url}", ephemeral=True)


