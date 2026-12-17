"""Branded embed builder."""
from __future__ import annotations

import discord

GOLD = discord.Colour(0xF5B700)   # Outlast
RED = discord.Colour(0xE5484D)    # Eliminations, mod logs, errors
GREEN = discord.Colour(0x30A46C)  # Accepted, giveaways
BLUE = discord.Colour(0x3B82F6)   # Info, FAQ

_brand_name = "Aero"
_brand_icon: str | None = None


def set_brand(name: str, icon_url: str | None) -> None:
    global _brand_name, _brand_icon
    _brand_name, _brand_icon = name, icon_url or None


def build(title: str | None = None, description: str | None = None, *,
          colour: discord.Colour = BLUE) -> discord.Embed:
    embed = discord.Embed(
        title=title[:256] if title else None,
        description=description[:4096] if description else None,
        colour=colour,
        timestamp=discord.utils.utcnow(),
    )
    embed.set_footer(text=_brand_name, icon_url=_brand_icon)
    return embed


def gold(title=None, description=None):
    return build(title, description, colour=GOLD)


def red(title=None, description=None):
    return build(title, description, colour=RED)


def green(title=None, description=None):
    return build(title, description, colour=GREEN)


def blue(title=None, description=None):
    return build(title, description, colour=BLUE)
