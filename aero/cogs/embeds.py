"""/embed: moderator-only custom embed builder."""
from __future__ import annotations

import re

import discord
from discord import app_commands
from discord.ext import commands

from utils import embeds
from utils.checks import mod_only, require_mod
from utils.helpers import is_http_url
from utils.ui import SafeModal, UserError, respond


class EmbedModal(SafeModal, title="Create an embed"):
    title_input = discord.ui.TextInput(label="Title", max_length=256, required=False)
    body = discord.ui.TextInput(label="Description", style=discord.TextStyle.paragraph, max_length=4000,
                                required=False)
    colour = discord.ui.TextInput(label="Color hex", placeholder="#3B82F6", max_length=7, required=False)
    image = discord.ui.TextInput(label="Image URL", placeholder="https://...", max_length=500, required=False)

    def __init__(self, channel) -> None:
        super().__init__()
        self.channel = channel

    async def on_submit(self, interaction: discord.Interaction) -> None:
        require_mod(interaction)
        title, body = self.title_input.value.strip(), self.body.value.strip()
        hex_value, image = self.colour.value.strip().lstrip("#"), self.image.value.strip()
        if not (title or body or image):
            raise UserError("Add a title, description or image.")
        if hex_value and not re.fullmatch(r"[0-9a-fA-F]{6}", hex_value):
            raise UserError("Color must be 6 hex digits, like #F5B700.")
        if image and not is_http_url(image):
            raise UserError("Image URL must start with http:// or https://.")
        embed = embeds.build(title or None, body or None,
                             colour=discord.Colour(int(hex_value, 16)) if hex_value else embeds.BLUE)
        if image:
            embed.set_image(url=image)
        await interaction.response.defer(ephemeral=True)
        message = await self.channel.send(embed=embed)
        await respond(interaction, f"Posted: {message.jump_url}")
        if moderation := interaction.client.get_cog("Moderation"):
            await moderation.log_action("Custom embed posted", moderator=interaction.user.mention,
                                        link=message.jump_url)


class Embeds(commands.Cog):
    def __init__(self, bot) -> None:
        self.bot = bot

    @app_commands.command(description="Post a custom embed (mods)")
    @app_commands.default_permissions(manage_messages=True)
    @mod_only()
    async def embed(self, interaction: discord.Interaction, channel: discord.TextChannel | None = None):
        target = channel or interaction.channel
        for who, label in ((interaction.user, "You"), (interaction.guild.me, "I")):
            perms = target.permissions_for(who)
            if not (perms.view_channel and perms.send_messages and perms.embed_links):
                raise UserError(f"{label} can't post embeds in {target.mention}.")
        await interaction.response.send_modal(EmbedModal(target))


async def setup(bot) -> None:
    await bot.add_cog(Embeds(bot))
