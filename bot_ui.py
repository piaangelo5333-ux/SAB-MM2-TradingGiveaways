import time
from typing import List, Optional

import db
import discord
from bot import CFG, COLOR_GOLD, COLOR_MM2, COLOR_MUTED, COLOR_OK, COLOR_SAB, COLOR_WARN, bot, handle_giveaway_entry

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
            db.execute("UPDATE trades SET last_bump=?, expires_at=?, updated_at=? WHERE id=?", (now, new_exp, now, rec["id"]))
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
            db.execute("UPDATE trades SET status='completed', updated_at=? WHERE id=?", (int(time.time()), rec["id"]))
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


