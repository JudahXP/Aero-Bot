"""TikTok LIVE checks."""
from __future__ import annotations

import asyncio
import logging
import re

from discord.ext import commands, tasks

from utils import embeds
from utils.helpers import get_channel, role_ping

log = logging.getLogger("aero.tiktok")


class TikTok(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.cfg = bot.config
        self.name = self.cfg.tiktok_username
        self.key = f"tiktok:{self.name}"
        self.client = None

    async def cog_load(self):
        if not self.cfg.tiktok_channel_id or not self.name:
            return
        if not re.fullmatch(r"[a-z0-9_.]{1,24}", self.name):
            log.warning("Set TIKTOK_USERNAME to a handle, not a URL")
            return
        if self.cfg.live_check_enabled:
            self.live.start()

    async def cog_unload(self):
        self.live.cancel()
        if self.client:
            await self.client.close()

    async def announce(self):
        channel = await get_channel(self.bot, self.cfg.tiktok_channel_id)
        if channel is None or channel.guild.id != self.cfg.guild_id:
            raise RuntimeError("TikTok channel unavailable")
        url = f"https://www.tiktok.com/@{self.name}/live"
        card = embeds.red(f"🔴 @{self.name} is live on TikTok", f"[Join the stream]({url})")
        card.url = url
        role = self.cfg.tiktok_role_id or self.cfg.streams_role_id
        await channel.send(embed=card, **role_ping(role))

    async def check_live(self):
        if self.client is None:
            from TikTokLive.client.web.web_client import TikTokWebClient
            self.client = TikTokWebClient()
        online = await asyncio.wait_for(self.client.fetch_is_live(unique_id=self.name), timeout=30)
        key = self.key + ":live"
        state = await self.bot.db.get_state(key, {"active": False, "misses": 0})
        if online:
            if not state["active"]:
                await self.announce()
            state.update(active=True, misses=0)
        elif state["active"]:
            state["misses"] += 1
            if state["misses"] >= 2:
                state["active"] = False
        else:
            return
        await self.bot.db.set_state(key, state)

    @tasks.loop(minutes=3)
    async def live(self):
        try:
            await self.check_live()
        except Exception as exc:
            log.warning("TikTok LIVE check failed (%s)", type(exc).__name__)

    @live.before_loop
    async def ready(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(TikTok(bot))
