"""Starter role and welcome message."""
from __future__ import annotations

import logging

import discord
from discord.ext import commands

from utils import embeds
from utils.helpers import get_channel

log = logging.getLogger("aero.onboarding")


class Onboarding(commands.Cog):
    def __init__(self, bot) -> None:
        self.bot = bot

    async def give_starter(self, member: discord.Member) -> None:
        role = member.guild.get_role(self.bot.config.starter_role_id)
        if role:
            try:
                await member.add_roles(role, reason="Starter role")
            except discord.HTTPException:
                log.warning("Could not give the starter role to %s", member.id)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if member.guild.id != self.bot.config.guild_id or member.bot:
            return
        if not member.pending:  # respect Discord's rules screening
            await self.give_starter(member)
        channel = await get_channel(self.bot, self.bot.config.welcome_channel_id)
        if channel is None:
            return
        embed = embeds.blue(f"Welcome to {member.guild.name}!",
                            f"Glad you’re here! You’re member **#{member.guild.member_count:,}**.")
        embed.add_field(name="Getting started", value="Browse `/faq` or ask a question with `/ask`.\nCheck your progress with `/rank`.")
        embed.set_thumbnail(url=member.display_avatar.url)
        await channel.send(content=member.mention, embed=embed,
                           allowed_mentions=discord.AllowedMentions(users=[member]))

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        if after.guild.id == self.bot.config.guild_id and before.pending and not after.pending:
            await self.give_starter(after)


async def setup(bot) -> None:
    await bot.add_cog(Onboarding(bot))
