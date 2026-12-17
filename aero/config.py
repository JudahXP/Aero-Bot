"""Environment-driven configuration with validation."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


class ConfigError(RuntimeError):
    pass


def _str(name: str, default: str = "") -> str:
    return os.getenv(name, "").strip() or default


def _int(name: str, default: int = 0) -> int:
    raw = _str(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be a whole number, got {raw!r}") from None


def _bool(name: str, default: bool) -> bool:
    raw = _str(name).lower()
    return default if not raw else raw in {"1", "true", "yes", "on"}


def _pairs(name: str, default: str) -> list[tuple[str, int]]:
    """Parse 'key:int,key:int'."""
    out = []
    for chunk in filter(None, (c.strip() for c in _str(name, default).split(","))):
        key, sep, value = chunk.rpartition(":")
        if not sep or not key.strip() or not value.strip().isdigit():
            raise ConfigError(f"{name}: bad entry {chunk!r}, expected name:number")
        out.append((key.strip(), int(value)))
    return out


@dataclass(frozen=True)
class Config:
    discord_token: str
    guild_id: int
    gemini_api_key: str
    gemini_model: str
    youtube_channel_id: str
    youtube_api_key: str
    live_check_enabled: bool

    uploads_channel_id: int
    streams_channel_id: int
    outlast_apps_channel_id: int
    outlast_channel_id: int
    qna_review_channel_id: int
    bot_commands_channel_id: int
    mod_logs_channel_id: int
    welcome_channel_id: int
    levelup_channel_id: int
    stats_members_channel_id: int
    stats_subs_channel_id: int

    admin_role_id: int
    mod_role_id: int
    uploads_role_id: int
    streams_role_id: int
    outlast_viewers_role_id: int
    giveaways_role_id: int
    contestant_role_id: int
    eliminated_role_id: int
    starter_role_id: int
    polls_role_id: int = 0
    tiktok_role_id: int = 0
    tiktok_channel_id: int = 0
    tiktok_username: str = ""
    tiktok_access_token: str = ""
    tiktok_client_key: str = ""
    tiktok_client_secret: str = ""
    tiktok_refresh_token: str = ""
    level_roles: dict[int, int] = field(default_factory=dict)

    server_name: str = "Aero"
    footer_icon_url: str = ""
    timezone: ZoneInfo = field(default_factory=lambda: ZoneInfo("UTC"))
    reminder_weekday: int = 4
    reminder_hour: int = 18
    vote_mode: str = "eliminate"
    max_contestants: int = 16
    advantages: list[tuple[str, int]] = field(default_factory=list)
    ai_cooldown: int = 30
    database_path: str = "aero.db"


def load_config() -> Config:
    missing = [n for n in ("DISCORD_TOKEN", "GUILD_ID") if not _str(n)]
    if missing:
        raise ConfigError(f"Missing required settings: {', '.join(missing)} (see .env.example)")

    try:
        tz = ZoneInfo(_str("TIMEZONE", "America/New_York"))
    except (ZoneInfoNotFoundError, ValueError):
        raise ConfigError("TIMEZONE is not a valid IANA name") from None

    vote_mode = _str("OUTLAST_VOTE_MODE", "eliminate").lower()
    if vote_mode not in {"eliminate", "save"}:
        raise ConfigError("OUTLAST_VOTE_MODE must be 'eliminate' or 'save'")

    weekday, hour = _int("REMINDER_WEEKDAY", 4), _int("REMINDER_HOUR", 18)
    if not (0 <= weekday <= 6 and 0 <= hour <= 23):
        raise ConfigError("REMINDER_WEEKDAY must be 0-6 and REMINDER_HOUR 0-23")

    advantages = _pairs("ADVANTAGES", "Immunity Idol:20,Double Vote:35,Challenge Skip:25,Sabotage Token:20")
    if sum(w for _, w in advantages) <= 0:
        raise ConfigError("ADVANTAGES needs at least one positive weight")

    ids = {
        f"{n}_channel_id": _int(f"{n.upper()}_CHANNEL_ID")
        for n in ("uploads", "streams", "tiktok", "outlast_apps", "outlast", "qna_review", "bot_commands",
                  "mod_logs", "welcome", "levelup", "stats_members", "stats_subs")
    }
    ids["streams_channel_id"] = ids["streams_channel_id"] or ids["uploads_channel_id"]
    roles = {
        f"{n}_role_id": _int(f"{n.upper()}_ROLE_ID")
        for n in ("admin", "mod", "polls", "tiktok", "uploads", "streams", "outlast_viewers", "giveaways",
                  "contestant", "eliminated", "starter")
    }

    db_path = Path(_str("DATABASE_PATH", "aero.db"))
    return Config(
        discord_token=_str("DISCORD_TOKEN"),
        guild_id=_int("GUILD_ID"),
        gemini_api_key=_str("GEMINI_API_KEY"),
        gemini_model=_str("GEMINI_MODEL", "gemini-3.5-flash-lite"),
        youtube_channel_id=_str("YOUTUBE_CHANNEL_ID"),
        tiktok_username=_str("TIKTOK_USERNAME").lstrip("@").lower(),
        tiktok_access_token=_str("TIKTOK_ACCESS_TOKEN"),
        tiktok_client_key=_str("TIKTOK_CLIENT_KEY"),
        tiktok_client_secret=_str("TIKTOK_CLIENT_SECRET"),
        tiktok_refresh_token=_str("TIKTOK_REFRESH_TOKEN"),
        youtube_api_key=_str("YOUTUBE_API_KEY"),
        live_check_enabled=_bool("LIVE_CHECK_ENABLED", True),
        level_roles={int(k): v for k, v in _pairs("LEVEL_ROLES", "") if k.isdigit()},
        server_name=_str("SERVER_NAME", "Aero"),
        footer_icon_url=_str("FOOTER_ICON_URL"),
        timezone=tz,
        reminder_weekday=weekday,
        reminder_hour=hour,
        vote_mode=vote_mode,
        max_contestants=max(2, _int("MAX_CONTESTANTS", 16)),
        advantages=advantages,
        ai_cooldown=max(1, _int("AI_COOLDOWN_SECONDS", 30)),
        database_path=str(db_path if db_path.is_absolute() else BASE_DIR / db_path),
        **ids,
        **roles,
    )
