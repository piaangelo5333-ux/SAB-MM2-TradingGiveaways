import re

import discord

from bot import CFG, bot


_TICKET_TYPES = {
    "trade-help": ("Trade Help", "Questions about posting or finding trades."),
    "scam-report": ("Report a Scam", "Privately share a concern and relevant evidence."),
    "giveaway-help": ("Giveaway Help", "Questions about giveaway entry or results."),
    "server-roles": ("Server / Roles", "Help with verification, roles, or channel access."),
    "appeal": ("Moderation Appeal", "Ask staff to review a moderation action."),
    "other": ("Other / Suggestion", "Share a different question or suggestion."),
}
_TICKET_FORM_FIELDS = {
    "trade-help": {
        "summary": ("Game / trade topic", "SAB or MM2 and the item or trade"),
        "details": ("What trade help do you need?", "Describe the offer, issue, or question."),
        "evidence": ("Listing / message link (optional)", "Link the trade listing or relevant message."),
    },
    "scam-report": {
        "summary": ("Reported user or scam topic", "User ID, username, or short scam description"),
        "details": ("What happened?", "Describe the suspected scam and what occurred."),
        "evidence": ("Evidence link (optional)", "Link screenshots or relevant Discord messages."),
    },
    "giveaway-help": {
        "summary": ("Giveaway or prize", "Name the giveaway or prize"),
        "details": ("What is your giveaway question?", "Describe the entry, result, or prize issue."),
        "evidence": ("Giveaway / screenshot link (optional)", "Link the giveaway post or screenshot."),
    },
    "server-roles": {
        "summary": ("Channel or role affected", "Name the channel or role"),
        "details": ("What server help do you need?", "Describe the access or role issue."),
        "evidence": ("Screenshot / message link (optional)", "Link a relevant screenshot or message."),
    },
    "appeal": {
        "summary": ("Moderation action or date", "Name the action and when it happened"),
        "details": ("Why should staff review this?", "Explain your appeal and add relevant context."),
        "evidence": ("Relevant evidence link (optional)", "Link relevant screenshots or messages."),
    },
    "other": {
        "summary": ("Topic", "Briefly name your question or suggestion"),
        "details": ("What would you like to share?", "Describe your question or suggestion."),
        "evidence": ("Context link (optional)", "Add a helpful link or screenshot."),
    },
}
_TICKET_TOPIC_PREFIX = "kingons-ticket|"
_TICKET_CATEGORY_NAME = "Kingons Tickets"


def _ticket_category_for_guild(
    guild: discord.Guild,
    configured_id: object,
) -> discord.CategoryChannel | None:
    if configured_id is None or not str(configured_id).strip():
        return discord.utils.get(guild.categories, name=_TICKET_CATEGORY_NAME)

    try:
        category_id = int(configured_id)
    except (TypeError, ValueError) as exc:
        raise ValueError("discord.category_ids.tickets must be a numeric category ID.") from exc

    category = discord.utils.get(guild.categories, id=category_id)
    if category is None:
        raise ValueError("The configured ticket category ID was not found in this server.")
    return category


def _ticket_topic(owner_id: int, ticket_type: str, status: str = "open") -> str:
    return f"{_TICKET_TOPIC_PREFIX}owner={owner_id}|type={ticket_type}|status={status}"


def _topic_value(topic: str, key: str) -> str:
    match = re.search(rf"(?:^|\|){re.escape(key)}=([^|]+)", topic)
    return match.group(1) if match else ""


def _staff_roles(guild: discord.Guild) -> list[discord.Role]:
    return [
        role
        for role in guild.roles
        if not role.is_default()
        and (role.permissions.administrator or role.permissions.manage_messages or role.permissions.manage_channels)
    ]


def _ticket_overwrites(guild: discord.Guild, owner: discord.Member | None = None) -> dict:
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
    }
    if guild.me:
        overwrites[guild.me] = discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            manage_channels=True,
            manage_messages=True,
        )
    for role in _staff_roles(guild):
        overwrites[role] = discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
        )
    if owner:
        overwrites[owner] = discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            attach_files=True,
        )
    return overwrites


class TicketRequestModal(discord.ui.Modal):
    def __init__(self, ticket_type: str):
        label = _TICKET_TYPES[ticket_type][0]
        fields = _TICKET_FORM_FIELDS[ticket_type]
        super().__init__(title=f"{label} · Kingons", timeout=300)
        self.ticket_type = ticket_type
        self.summary_label, summary_placeholder = fields["summary"]
        self.details_label, details_placeholder = fields["details"]
        self.evidence_label, evidence_placeholder = fields["evidence"]
        self.summary = discord.ui.TextInput(
            label=self.summary_label,
            max_length=100,
            placeholder=summary_placeholder,
        )
        self.details = discord.ui.TextInput(
            label=self.details_label,
            style=discord.TextStyle.paragraph,
            max_length=1200,
            placeholder=details_placeholder,
        )
        self.evidence = discord.ui.TextInput(
            label=self.evidence_label,
            max_length=500,
            required=False,
            placeholder=evidence_placeholder,
        )
        self.add_item(self.summary)
        self.add_item(self.details)
        self.add_item(self.evidence)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if not guild:
            await interaction.response.send_message("Tickets can only be opened in the Kingons server.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        ticket_type = self.ticket_type
        existing = next(
            (
                channel
                for channel in guild.text_channels
                if channel.topic
                and channel.topic.startswith(_TICKET_TOPIC_PREFIX)
                and _topic_value(channel.topic, "owner") == str(interaction.user.id)
                and _topic_value(channel.topic, "type") == ticket_type
                and _topic_value(channel.topic, "status") == "open"
            ),
            None,
        )
        if existing:
            await interaction.followup.send(
                f"You already have an open ticket for this topic: {existing.mention}",
                ephemeral=True,
            )
            return

        if not guild.me or not guild.me.guild_permissions.manage_channels:
            await interaction.followup.send(
                "The bot needs Manage Channels permission to create private tickets. Please notify a server admin.",
                ephemeral=True,
            )
            return

        try:
            category = _ticket_category_for_guild(
                guild,
                CFG.get("discord", {}).get("category_ids", {}).get("tickets"),
            )
        except ValueError as exc:
            await interaction.followup.send(
                "The ticket category is misconfigured or unavailable. Please notify a server admin.",
                ephemeral=True,
            )
            print(f"[ticket] {exc} Guild {guild.id}.")
            return

        try:
            if not category:
                category = await guild.create_category(
                    _TICKET_CATEGORY_NAME,
                    overwrites=_ticket_overwrites(guild),
                    reason="Create private Kingons ticket category",
                )

            username = re.sub(r"[^a-z0-9-]", "-", interaction.user.name.lower()).strip("-")[:18] or "member"
            channel = await guild.create_text_channel(
                name=f"ticket-{username}-{str(interaction.user.id)[-4:]}",
                category=category,
                overwrites=_ticket_overwrites(guild, interaction.user),
                topic=_ticket_topic(interaction.user.id, ticket_type),
                reason=f"Kingons {ticket_type} ticket",
            )
        except discord.Forbidden:
            await interaction.followup.send(
                "Discord denied ticket creation. Please ask an admin to check the bot's channel permissions.",
                ephemeral=True,
            )
            print(f"[ticket] Missing Discord permissions while creating a ticket in guild {guild.id}.")
            return
        except discord.HTTPException as exc:
            await interaction.followup.send(
                "Discord couldn't create the ticket right now. Please try again later.",
                ephemeral=True,
            )
            print(f"[ticket] Could not create a ticket in guild {guild.id}: {exc}")
            return

        embed = discord.Embed(
            title=_TICKET_TYPES[ticket_type][0],
            description=self.details.value,
            color=0xA795FF,
        )
        embed.add_field(name="Opened by", value=interaction.user.mention, inline=True)
        embed.add_field(name=self.summary_label, value=self.summary.value, inline=True)
        if self.evidence.value:
            embed.add_field(name=self.evidence_label, value=self.evidence.value, inline=False)
        embed.set_footer(text="Keep replies in this private ticket. Never share passwords or login codes.")
        try:
            await channel.send(
                embed=embed,
                view=TicketControlView(),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.Forbidden:
            await interaction.followup.send(
                f"The private ticket channel was created ({channel.mention}), but the bot couldn't post its opening details. Please notify staff.",
                ephemeral=True,
            )
            print(f"[ticket] Missing Send Messages or Embed Links permission in channel {channel.id}.")
            return
        except discord.HTTPException as exc:
            await interaction.followup.send(
                f"The private ticket channel was created ({channel.mention}), but Discord couldn't post its opening details.",
                ephemeral=True,
            )
            print(f"[ticket] Could not post opening details in channel {channel.id}: {exc}")
            return

        await interaction.followup.send(f"Your private ticket is ready: {channel.mention}", ephemeral=True)


class TicketTypeSelect(discord.ui.Select):
    def __init__(self):
        super().__init__(
            placeholder="Choose what you need help with",
            min_values=1,
            max_values=1,
            custom_id="kingons_ticket_type",
            options=[
                discord.SelectOption(label=label, value=key, description=description)
                for key, (label, description) in _TICKET_TYPES.items()
            ],
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        ticket_type = self.values[0]
        if ticket_type not in _TICKET_TYPES:
            await interaction.response.send_message("That ticket option is no longer available.", ephemeral=True)
            return
        await interaction.response.send_modal(TicketRequestModal(ticket_type))


class TicketPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(TicketTypeSelect())


class TicketControlView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(
            discord.ui.Button(
                label="Close ticket",
                style=discord.ButtonStyle.danger,
                custom_id="kingons_ticket_close",
            )
        )
        self.children[0].callback = self.close_ticket

    async def close_ticket(self, interaction: discord.Interaction) -> None:
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel) or not (channel.topic or "").startswith(_TICKET_TOPIC_PREFIX):
            await interaction.response.send_message("This channel isn't a Kingons ticket.", ephemeral=True)
            return

        owner_id = _topic_value(channel.topic or "", "owner")
        status = _topic_value(channel.topic or "", "status")
        permissions = interaction.user.guild_permissions
        is_staff = permissions.manage_messages or permissions.manage_channels or permissions.administrator
        if str(interaction.user.id) != owner_id and not is_staff:
            await interaction.response.send_message("Only the ticket owner or staff can close this ticket.", ephemeral=True)
            return
        if status != "open":
            await interaction.response.send_message("This ticket is already closed.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        overwrites = dict(channel.overwrites)
        owner = channel.guild.get_member(int(owner_id))
        if owner:
            overwrites[owner] = discord.PermissionOverwrite(view_channel=False, send_messages=False)
        topic = (channel.topic or "").replace("|status=open", "|status=closed")
        try:
            await channel.edit(
                name=f"closed-{channel.name.removeprefix('ticket-')}"[:100],
                topic=topic,
                overwrites=overwrites,
                reason=f"Ticket closed by {interaction.user}",
            )
        except discord.Forbidden:
            await interaction.followup.send("The bot couldn't close this ticket; staff should check its channel permissions.", ephemeral=True)
            print(f"[ticket] Missing permission to close channel {channel.id}.")
            return
        except discord.HTTPException as exc:
            await interaction.followup.send("Discord couldn't close this ticket. Please try again.", ephemeral=True)
            print(f"[ticket] Could not close channel {channel.id}: {exc}")
            return

        await interaction.followup.send("Ticket closed. Staff can reopen it if needed.", ephemeral=True)


@bot.tree.command(name="post_ticket_panel", description="Post the private Kingons ticket panel")
async def post_ticket_panel(interaction: discord.Interaction) -> None:
    if not interaction.guild:
        await interaction.response.send_message("This command only works in the Kingons server.", ephemeral=True)
        return
    if not interaction.user.guild_permissions.administrator:
        await interaction.response.send_message("Only server administrators can post the ticket panel.", ephemeral=True)
        return
    if not interaction.channel:
        await interaction.response.send_message("Choose a server text channel for the ticket panel.", ephemeral=True)
        return

    embed = discord.Embed(
        title="KINGONS SUPPORT CENTER",
        description=(
            "Choose a topic below to open a private ticket. Staff will reply in the ticket channel.\n\n"
            "Never share passwords, login codes, or account details. Staff cannot guarantee or broker trades."
        ),
        color=0xA795FF,
    )
    embed.set_footer(text="Private · Safe · Staff reviewed")
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        await interaction.channel.send(embed=embed, view=TicketPanelView())
    except discord.Forbidden:
        await interaction.followup.send("The bot can't post in this channel. Check Send Messages and Embed Links permissions.", ephemeral=True)
        return
    except discord.HTTPException as exc:
        await interaction.followup.send("Discord couldn't post the ticket panel. Please try again.", ephemeral=True)
        print(f"[ticket] Could not post panel in guild {interaction.guild.id}: {exc}")
        return
    await interaction.followup.send("Ticket panel posted.", ephemeral=True)


bot.add_view(TicketPanelView())
bot.add_view(TicketControlView())
