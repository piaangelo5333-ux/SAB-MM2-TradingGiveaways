import datetime

import db
import discord
from discord.ext import commands

from bot import API_URL, BOT_SYNC_SECRET, CFG, COLOR_SAB, COLOR_WARN, _has_v2, bot, send_v2_or_embed


def _configured_text_channel(guild: discord.Guild, key: str):
    channel_ids = CFG.get("discord", {}).get("channel_ids", {})
    configured_id = str(channel_ids.get(key, "")).strip()
    if configured_id:
        if not configured_id.isdigit():
            return None
        channel = guild.get_channel(int(configured_id))
        return channel if channel in guild.text_channels else None

    channel_name = CFG.get("channels", {}).get(key, "")
    return discord.utils.get(guild.text_channels, name=channel_name) if channel_name else None


@bot.event
async def on_ready():
    print(f"Online: {bot.user} ({bot.user.id}) | V2={_has_v2()} | Postgres={db.IS_POSTGRES} | Sync={bool(API_URL and BOT_SYNC_SECRET)}")
    channel_keys = ("welcome", "mod_logs", "sab_trading", "mm2_trading", "giveaways")
    role_keys = ("verified", "sab", "mm2", "gw_ping")
    for guild in bot.guilds:
        if guild.id in bot.config_reported_guilds:
            continue
        channel_ids = CFG.get("discord", {}).get("channel_ids", {})
        missing_channels = [
            f"{CFG['channels'].get(key, key)} (ID {channel_ids[key]})"
            if str(channel_ids.get(key, "")).strip()
            else CFG["channels"].get(key, key)
            for key in channel_keys
            if (CFG["channels"].get(key) or channel_ids.get(key))
            and not _configured_text_channel(guild, key)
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
    ch = _configured_text_channel(member.guild, "welcome")
    if ch:
        sab_channel = _configured_text_channel(member.guild, "sab_trading")
        mm2_channel = _configured_text_channel(member.guild, "mm2_trading")
        giveaway_channel = _configured_text_channel(member.guild, "giveaways")
        trading_channels = [channel.mention for channel in (sab_channel, mm2_channel) if channel]
        welcome_lines = [
            f"◈ Welcome to **{member.guild.name}**, {member.mention}!",
            "A community for SAB and MM2 trading, giveaways, and players.",
        ]
        if trading_channels:
            welcome_lines.append("※ Trading channels — " + "  •  ".join(trading_channels))
        if giveaway_channel:
            welcome_lines.append(f"✧ Giveaways — {giveaway_channel.mention}")
        else:
            welcome_lines.append("✧ Keep an eye on the server for the next giveaway.")
        website_url = str(CFG.get("discord", {}).get("website_url", "")).strip()
        if website_url:
            welcome_lines.append(f"🌐 [Explore the KINGONS website]({website_url})")
        welcome_lines.append("🔒 Trade safely. KINGONS staff do not broker or guarantee trades; follow both games' rules.")
        welcome_lines.append(f"✧ **Community size** — `{member.guild.member_count}`")
        await send_v2_or_embed(
            ch,
            "WELCOME TO KINGONS",
            welcome_lines,
            COLOR_SAB,
            "Giveaways · Trading · Community",
            image_url=CFG.get("discord", {}).get("welcome_banner_url"),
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


