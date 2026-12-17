"""Hourly member and subscriber counters in locked voice channels."""
from __future__ import annotations

import logging

import discord
from discord.ext import commands, tasks

log = logging.getLogger("aero.stats")


class Stats(commands.Cog):
    def __init__(self, bot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.update.start()

    async def cog_unload(self) -> None:
        self.update.cancel()

    async def subscriber_count(self) -> int | None:
        cfg = self.bot.config
        if not (cfg.youtube_api_key and cfg.youtube_channel_id):
            return None
        async with self.bot.session.get(
                "https://www.googleapis.com/youtube/v3/channels",
                params={"part": "statistics", "id": cfg.youtube_channel_id},
                headers={"X-Goog-Api-Key": cfg.youtube_api_key}) as resp:
            resp.raise_for_status()
            items = (await resp.json()).get("items", [])
        if not items or items[0]["statistics"].get("hiddenSubscriberCount"):
            return None
        return int(items[0]["statistics"]["subscriberCount"])

    async def rename(self, channel_id: int, name: str) -> None:
        channel = self.bot.get_channel(channel_id)
        if channel and channel.name != name:
            try:
                await channel.edit(name=name, reason="Server stats")
            except discord.HTTPException:
                log.warning("Could not rename stats channel %s", channel_id)

    @tasks.loop(hours=1)
    async def update(self) -> None:
        cfg = self.bot.config
        try:
            guild = self.bot.get_guild(cfg.guild_id)
            if guild and guild.member_count:
                await self.rename(cfg.stats_members_channel_id, f"👥 Members: {guild.member_count:,}")
            if cfg.stats_subs_channel_id and (subs := await self.subscriber_count()) is not None:
                await self.rename(cfg.stats_subs_channel_id, f"▶️ Subscribers: {subs:,}")
        except Exception:
            log.exception("Stats update failed")

    @update.before_loop
    async def before_update(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot) -> None:
    await bot.add_cog(Stats(bot))
