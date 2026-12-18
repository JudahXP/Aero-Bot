"""Self-serve opt-in ping roles."""
from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from utils import embeds
from utils.checks import admin_only
from utils.ui import SafeView, UserError, respond

PING_ROLES = (  # key, label, emoji, config attribute
    ("uploads", "Uploads", "📺", "uploads_role_id"),
    ("streams", "YouTube LIVE", "🔴", "streams_role_id"),
    ("polls", "Polls", "📊", "polls_role_id"),
    ("tiktok", "TikTok LIVE", "🎵", "tiktok_role_id"),
    ("viewers", "Outlast Viewers", "✨", "outlast_viewers_role_id"),
    ("giveaways", "Giveaways", "🎁", "giveaways_role_id"),
)


class RoleButton(discord.ui.Button):
    def __init__(self, key: str, label: str, emoji: str, attribute: str) -> None:
        super().__init__(label=label, emoji=emoji, custom_id=f"roles:toggle:{key}",
                         style=discord.ButtonStyle.secondary)
        self.attribute = attribute

    async def callback(self, interaction: discord.Interaction) -> None:
        role = interaction.guild.get_role(getattr(interaction.client.config, self.attribute))
        cfg = interaction.client.config
        if interaction.guild_id != cfg.guild_id:
            raise UserError("This panel belongs to another server.")
        if role is None:
            raise UserError("That role isn't configured yet.")
        protected = {cfg.admin_role_id, cfg.mod_role_id, cfg.contestant_role_id, cfg.eliminated_role_id}
        privileged = ("administrator", "manage_guild", "manage_channels", "manage_roles", "manage_messages",
                      "manage_threads", "ban_members", "kick_members", "moderate_members", "manage_webhooks",
                      "mention_everyone", "view_audit_log", "manage_nicknames", "move_members", "mute_members",
                      "deafen_members")
        if (role.id in protected or not role.is_assignable()
                or any(getattr(role.permissions, permission) for permission in privileged)):
            raise UserError("That role isn't safe to toggle. Ask an admin to check the ping role.")
        member = interaction.user
        if role in member.roles:
            await member.remove_roles(role, reason="Self-role")
            await respond(interaction, f"Removed **{role.name}**.")
        else:
            await member.add_roles(role, reason="Self-role")
            await respond(interaction, f"Added **{role.name}**.")


class RoleView(SafeView):
    def __init__(self) -> None:
        super().__init__()
        for index, spec in enumerate(PING_ROLES):
            button = RoleButton(*spec)
            button.row = index // 3
            self.add_item(button)


class Roles(commands.Cog):
    PERSISTENT_VIEWS = (RoleView,)

    def __init__(self, bot) -> None:
        self.bot = bot

    @app_commands.command(description="Post the ping-role picker (admin)")
    @admin_only()
    @app_commands.describe(message="Existing role panel message ID to refresh in this channel")
    async def roles(self, interaction: discord.Interaction, message: str | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        card = embeds.blue("🔔 Choose your pings",
                           "Tap once to subscribe, again to unsubscribe.\n"
                           "Pick the videos, live streams and community updates you want.")
        if message:
            if not message.isdecimal() or not 15 <= len(message) <= 20:
                raise UserError("Use Copy Message ID on Aero’s role panel.")
            panel = await interaction.channel.fetch_message(int(message))
            if panel.author.id != self.bot.user.id or not any(
                    (getattr(child, "custom_id", "") or "").startswith("roles:toggle:")
                    for row in panel.components for child in getattr(row, "children", [])):
                raise UserError("That message isn't an Aero role panel.")
            await panel.edit(embed=card, view=RoleView())
            await respond(interaction, "Panel updated.")
            return
        await interaction.channel.send(embed=card, view=RoleView())
        await respond(interaction, "Panel posted.")


async def setup(bot) -> None:
    await bot.add_cog(Roles(bot))
