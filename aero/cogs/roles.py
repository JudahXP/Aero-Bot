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
    ("streams", "Streams", "🔴", "streams_role_id"),
    ("polls", "Polls", "📊", "polls_role_id"),
    ("tiktok", "TikTok", "🎵", "tiktok_role_id"),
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
        if role is None:
            raise UserError("That role isn't configured yet.")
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
        for spec in PING_ROLES:
            self.add_item(RoleButton(*spec))


class Roles(commands.Cog):
    PERSISTENT_VIEWS = (RoleView,)

    def __init__(self, bot) -> None:
        self.bot = bot

    @app_commands.command(description="Post the ping-role picker (admin)")
    @admin_only()
    async def roles(self, interaction: discord.Interaction):
        await interaction.channel.send(
            embed=embeds.blue("Choose your pings", "Press a button to add or remove a role."), view=RoleView())
        await respond(interaction, "Panel posted.")


async def setup(bot) -> None:
    await bot.add_cog(Roles(bot))
