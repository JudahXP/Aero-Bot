"""TikTok LIVE checks and creator-authorized public videos."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time

from discord.ext import commands, tasks

from utils import embeds
from utils.helpers import get_channel, role_ping, truncate

log = logging.getLogger("aero.tiktok")
API = "https://open.tiktokapis.com/v2"


class TikTok(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.cfg = bot.config
        self.name = self.cfg.tiktok_username
        self.key = f"tiktok:{self.name}"
        self.client = None
        self.access = self.cfg.tiktok_access_token
        self.expires = float("inf") if self.access else 0

    async def cog_load(self):
        if not self.cfg.tiktok_channel_id or not self.name:
            return
        if not re.fullmatch(r"[a-z0-9_.]{1,24}", self.name):
            log.warning("Set TIKTOK_USERNAME to a handle, not a URL")
            return
        if self.cfg.live_check_enabled:
            self.live.start()
        if self.access or self.cfg.tiktok_refresh_token:
            self.videos.start()

    async def cog_unload(self):
        self.live.cancel()
        self.videos.cancel()
        if self.client:
            await self.client.close()

    async def announce(self, *, video=None):
        channel = await get_channel(self.bot, self.cfg.tiktok_channel_id)
        if channel is None or channel.guild.id != self.cfg.guild_id:
            raise RuntimeError("TikTok channel unavailable")
        if video is None:
            url = f"https://www.tiktok.com/@{self.name}/live"
            card = embeds.red(f"🔴 @{self.name} is live on TikTok", f"[Join the stream]({url})")
        else:
            url = video["share_url"]
            card = embeds.blue(f"🎵 New TikTok from @{self.name}",
                               truncate(video.get("title") or "", 600) + f"\n\n[Watch on TikTok]({url})")
        card.url = url
        role = self.cfg.tiktok_role_id
        if not role:
            role = self.cfg.streams_role_id if video is None else self.cfg.uploads_role_id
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

    async def refresh(self):
        cfg = self.cfg
        if not (cfg.tiktok_client_key and cfg.tiktok_client_secret and cfg.tiktok_refresh_token):
            raise RuntimeError("TikTok OAuth refresh credentials missing")
        # A replacement environment token takes precedence over an older rotation.
        fingerprint = hashlib.sha256(cfg.tiktok_refresh_token.encode()).hexdigest()
        key = self.key + ":oauth:" + fingerprint
        refresh = await self.bot.db.get_state(key, cfg.tiktok_refresh_token)
        async with self.bot.session.post(f"{API}/oauth/token/", data={
            "client_key": cfg.tiktok_client_key, "client_secret": cfg.tiktok_client_secret,
            "grant_type": "refresh_token", "refresh_token": refresh,
        }) as response:
            response.raise_for_status()
            data = await response.json()
        self.access = data["access_token"]
        self.expires = time.time() + int(data["expires_in"]) - 300
        if data.get("refresh_token") and data["refresh_token"] != refresh:
            await self.bot.db.set_state(key, data["refresh_token"])

    async def fetch_videos(self):
        if time.time() >= self.expires:
            await self.refresh()
        async with self.bot.session.post(
            f"{API}/video/list/", params={"fields": "id,title,share_url,create_time"},
            headers={"Authorization": f"Bearer {self.access}"}, json={"max_count": 20},
        ) as response:
            if response.status == 401:
                self.expires = 0
            response.raise_for_status()
            data = await response.json()
        if data.get("error", {}).get("code") != "ok":
            raise RuntimeError("Video list unavailable")
        return data["data"]["videos"]

    async def check_videos(self):
        videos = await self.fetch_videos()
        key = self.key + ":videos"
        state = await self.bot.db.get_state(key)
        if state is None:
            await self.bot.db.set_state(key, {"ids": [v["id"] for v in videos],
                                             "since": max((v["create_time"] for v in videos), default=0)})
            return
        for video in sorted(videos, key=lambda item: item["create_time"]):
            if video["id"] in state["ids"] or video["create_time"] < state["since"]:
                continue
            if not video["share_url"].lower().startswith(f"https://www.tiktok.com/@{self.name}/"):
                log.warning("TikTok video account does not match TIKTOK_USERNAME")
                continue
            await self.announce(video=video)
            state["ids"] = (state["ids"] + [video["id"]])[-100:]
            state["since"] = video["create_time"]
            await self.bot.db.set_state(key, state)

    @tasks.loop(minutes=3)
    async def live(self):
        try:
            await self.check_live()
        except Exception as exc:
            log.warning("TikTok LIVE check failed (%s)", type(exc).__name__)

    @tasks.loop(minutes=10)
    async def videos(self):
        try:
            await self.check_videos()
        except Exception as exc:
            log.warning("TikTok video check failed (%s). Check video.list authorization.", type(exc).__name__)

    @live.before_loop
    @videos.before_loop
    async def ready(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(TikTok(bot))
