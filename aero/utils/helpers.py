"""Small pure helpers."""
from __future__ import annotations

import logging
import re
import string
from datetime import timedelta

import discord

log = logging.getLogger("aero")

_DURATION = re.compile(r"(\d+)\s*([smhdw])")
_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def parse_duration(text: str, *, minimum: int = 10, maximum: int = 60 * 86400) -> timedelta | None:
    """'90m', '2h30m', '3d' -> timedelta. None if invalid or out of range."""
    cleaned = text.lower().replace(" ", "")
    if not re.fullmatch(r"(\d+[smhdw])+", cleaned):
        return None
    seconds = sum(int(n) * _UNITS[u] for n, u in _DURATION.findall(cleaned))
    return timedelta(seconds=seconds) if minimum <= seconds <= maximum else None


def normalize_question(text: str) -> str:
    table = str.maketrans("", "", string.punctuation)
    return " ".join(text.casefold().translate(table).split())


def is_http_url(url: str) -> bool:
    return bool(re.fullmatch(r"https?://[^\s<>]+\.[^\s<>]+", url))


def truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


async def get_channel(bot, channel_id: int):
    """Cached or fetched channel, or None."""
    if not channel_id:
        return None
    channel = bot.get_channel(channel_id)
    if channel is None:
        try:
            channel = await bot.fetch_channel(channel_id)
        except discord.HTTPException:
            log.warning("Channel %s is not accessible", channel_id)
    return channel


async def get_member(guild: discord.Guild, user_id: int) -> discord.Member | None:
    member = guild.get_member(user_id)
    if member is None:
        try:
            member = await guild.fetch_member(user_id)
        except discord.HTTPException:
            return None
    return member


async def safe_dm(user: discord.abc.User, **kwargs) -> bool:
    try:
        await user.send(**kwargs)
        return True
    except discord.HTTPException:
        return False


def role_ping(role_id: int) -> dict:
    if not role_id:
        return {"allowed_mentions": discord.AllowedMentions.none()}
    return {"content": f"<@&{role_id}>",
            "allowed_mentions": discord.AllowedMentions(
                everyone=False, users=False, roles=[discord.Object(id=role_id)], replied_user=False)}
