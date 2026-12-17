"""YouTube upload and live stream announcements."""
from __future__ import annotations

import asyncio
import logging

import discord
import feedparser
from discord.ext import commands, tasks

from utils import embeds
from utils.helpers import get_channel, truncate

log = logging.getLogger("aero.youtube")
FEED = "https://www.youtube.com/feeds/videos.xml"
API = "https://www.googleapis.com/youtube/v3"


class YouTube(commands.Cog):
    def __init__(self, bot) -> None:
        self.bot = bot
        self._status_failures = 0

    async def cog_load(self) -> None:
        if self.bot.config.youtube_channel_id:
            self.poll.start()

    async def cog_unload(self) -> None:
        self.poll.cancel()

    async def _api(self, resource: str, **params) -> dict:
        headers = {"X-Goog-Api-Key": self.bot.config.youtube_api_key}  # keeps the key out of URLs/logs
        async with self.bot.session.get(f"{API}/{resource}", params=params, headers=headers) as resp:
            resp.raise_for_status()
            return await resp.json()

    async def fetch_videos(self) -> list[dict]:
        """Newest first. Falls back to the Data API if the RSS feed fails."""
        cfg = self.bot.config
        try:
            async with self.bot.session.get(FEED, params={"channel_id": cfg.youtube_channel_id}) as resp:
                resp.raise_for_status()
                body = await resp.read()
            feed = await asyncio.to_thread(feedparser.parse, body)
            videos = [{"id": e.yt_videoid, "title": e.title, "author": e.get("author", "")}
                      for e in feed.entries if e.get("yt_videoid")]
            if videos:
                return videos
            log.warning("RSS feed returned no videos")
        except Exception as exc:  # noqa: BLE001
            log.warning("RSS fetch failed: %s", exc)
        if not cfg.youtube_api_key:
            return []
        data = await self._api("playlistItems", part="snippet", maxResults=15,
                               playlistId="UU" + cfg.youtube_channel_id[2:])
        return [{"id": i["snippet"]["resourceId"]["videoId"], "title": i["snippet"]["title"],
                 "author": i["snippet"].get("channelTitle", "")} for i in data.get("items", [])]

    async def live_status(self, ids: list[str]) -> dict[str, str]:
        """video id -> 'live' | 'upcoming' | 'none'. Costs one quota unit."""
        cfg = self.bot.config
        if not (cfg.youtube_api_key and cfg.live_check_enabled and ids):
            return {}
        data = await self._api("videos", part="snippet", id=",".join(ids[:50]))
        return {i["id"]: i["snippet"].get("liveBroadcastContent", "none") for i in data.get("items", [])}

    async def announce(self, video: dict, *, live: bool) -> bool:
        cfg = self.bot.config
        channel = await get_channel(self.bot, cfg.streams_channel_id if live else cfg.uploads_channel_id)
        if channel is None:
            return False
        url = f"https://www.youtube.com/watch?v={video['id']}"
        heading = "🔴 Live now" if live else "New upload"
        embed = embeds.build(video["title"], f"{heading} from **{video['author']}**\n[Watch on YouTube]({url})",
                             colour=embeds.RED if live else embeds.BLUE)
        embed.url = url
        embed.set_image(url=f"https://i.ytimg.com/vi/{video['id']}/hqdefault.jpg")
        role_id = cfg.streams_role_id if live else cfg.uploads_role_id
        message = await channel.send(content=f"<@&{role_id}>" if role_id else None, embed=embed,
                                     allowed_mentions=discord.AllowedMentions(roles=True))
        try:
            await message.create_thread(name=truncate(video["title"], 100), auto_archive_duration=4320)
        except (discord.HTTPException, ValueError):
            log.warning("Could not create a discussion thread for %s", video["id"])
        return True

    async def check(self) -> None:
        db = self.bot.db
        videos = await self.fetch_videos()
        if not videos:
            return
        try:
            status = await self.live_status([v["id"] for v in videos])
            self._status_failures = 0
        except Exception as exc:  # noqa: BLE001
            # Wait out blips, but a bad key or spent quota must not silence uploads forever.
            self._status_failures += 1
            log.warning("Live status check failed (%d in a row): %s", self._status_failures, exc)
            if self._status_failures < 3:
                return
            status = {}
        key = f"yt:{self.bot.config.youtube_channel_id}"
        state = await db.get_state(key)
        if state is None:  # first run: remember what exists, post nothing
            await db.set_state(key, {"seen": [v["id"] for v in videos], "live": [
                i for i, s in status.items() if s == "live"]})
            await db.set_state("last_video_id", videos[0]["id"])
            return

        for video in reversed(videos):  # oldest first
            vid, kind = video["id"], status.get(video["id"], "none")
            if kind == "upcoming":
                continue  # announce once it goes live
            is_live = kind == "live"
            if vid in (state["live"] if is_live else state["seen"]):
                continue
            if not await self.announce(video, live=is_live):
                continue
            state["seen"] = (state["seen"] + [vid])[-200:]
            if is_live:
                state["live"] = (state["live"] + [vid])[-50:]
            await db.set_state(key, state)
            await db.set_state("last_video_id", vid)

    @tasks.loop(minutes=3)
    async def poll(self) -> None:
        try:
            await self.check()
        except Exception:
            log.exception("YouTube poll failed")

    @poll.before_loop
    async def before_poll(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot) -> None:
    await bot.add_cog(YouTube(bot))
