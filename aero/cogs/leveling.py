"""Message XP, level-ups, milestone roles, /rank and /leaderboard."""
from __future__ import annotations

import logging
import random

import discord
from discord import app_commands
from discord.ext import commands

from cogs.moderation import scan_message
from utils import embeds
from utils.helpers import get_channel
from utils.ui import UserError

log = logging.getLogger("aero.leveling")


def xp_to_next(level: int) -> int:
    return 5 * level * level + 50 * level + 100


def level_from_xp(xp: int) -> tuple[int, int]:
    """(level, xp into that level)."""
    level = 0
    while xp >= xp_to_next(level):
        xp -= xp_to_next(level)
        level += 1
    return level, xp


class Leveling(commands.Cog):
    def __init__(self, bot) -> None:
        self.bot = bot

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or not message.guild or message.guild.id != self.bot.config.guild_id:
            return
        if scan_message(self.bot, message):
            return  # moderation will remove it; no XP
        result = await self.bot.db.add_xp(message.guild.id, message.author.id, random.randint(15, 25))
        if result is None:
            return
        old_level, level = level_from_xp(result[0])[0], level_from_xp(result[1])[0]
        if level == old_level or not isinstance(message.author, discord.Member):
            return
        roles = [role for need, role_id in self.bot.config.level_roles.items()
                 if need <= level and (role := message.guild.get_role(role_id))
                 and role not in message.author.roles]
        try:
            if roles:
                await message.author.add_roles(*roles, reason=f"Reached level {level}")
        except discord.HTTPException:
            log.warning("Could not assign level roles to %s", message.author.id)
        channel = await get_channel(self.bot, self.bot.config.levelup_channel_id) or message.channel
        try:
            await channel.send(f"🎉 {message.author.mention} reached **level {level}**!",
                               allowed_mentions=discord.AllowedMentions(users=[message.author]))
        except discord.HTTPException:
            pass

    @app_commands.command(description="Show your level and XP")
    async def rank(self, interaction: discord.Interaction, member: discord.Member | None = None):
        member = member or interaction.user
        xp = await self.bot.db.get_xp(interaction.guild_id, member.id)
        if not xp:
            raise UserError(f"{member.display_name} has no XP yet.")
        level, progress = level_from_xp(xp)
        needed = xp_to_next(level)
        filled = progress * 12 // needed
        rank = await self.bot.db.rank_of(interaction.guild_id, xp)
        embed = embeds.blue(f"{member.display_name}  ·  Level {level}",
                            f"`{'█' * filled}{'░' * (12 - filled)}`  **{progress / needed:.0%}**")
        embed.add_field(name="Server rank", value=f"#{rank:,}")
        embed.add_field(name="Total XP", value=f"{xp:,}")
        embed.add_field(name=f"To level {level + 1}", value=f"{needed - progress:,} XP")
        embed.set_thumbnail(url=member.display_avatar.url)
        await interaction.response.send_message(embed=embed)

    @app_commands.command(description="Top 10 members by XP")
    async def leaderboard(self, interaction: discord.Interaction):
        rows = await self.bot.db.top_xp(interaction.guild_id)
        if not rows:
            raise UserError("Nobody has XP yet.")
        places = ["🥇", "🥈", "🥉"]
        lines = []
        for i, row in enumerate(rows, 1):
            place = places[i - 1] if i <= 3 else f"**{i}.**"
            lines.append(f"{place} <@{row['user_id']}>  ·  Level {level_from_xp(row['xp'])[0]}  ·  {row['xp']:,} XP")
        await interaction.response.send_message(embed=embeds.gold("XP leaderboard", "\n".join(lines)))


async def setup(bot) -> None:
    await bot.add_cog(Leveling(bot))
