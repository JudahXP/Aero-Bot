"""Local, read-only moderation searches. Message bodies never enter Gemini prompts."""
from __future__ import annotations

import asyncio
import re
import time
import unicodedata

import discord
from discord import app_commands
from discord.ext import commands

from cogs.moderation import scam_link_reason
from utils import embeds
from utils.checks import is_mod
from utils.ui import UserError, respond

PROFANITY = re.compile(r"\b(?:fuck(?:s|ed|ing|er|ers)?|shit(?:s|ty|ting)?|bullshit|bitch(?:es)?|"
                       r"asshole[s]?|bastards?|dick(?:s|head)?|cunt[s]?|motherfucker[s]?)\b", re.I)


def scan_intent(text):
    """Only recognize a small set of read-only requests, never execute model output."""
    if not re.search(r"\b(scan|search|check|look for|find|go through|review)\b", text, re.I):
        return None
    profanity = re.search(r"\b(swears?|swearing|profanity|cuss(?:ing)?|bad words?|curse words?)\b", text, re.I)
    scams = re.search(r"\b(scams?|phishing|suspicious links?)\b", text, re.I)
    return "both" if profanity and scams else "swears" if profanity else "scams" if scams else None


def readable(channel, member):
    perms = channel.permissions_for(member)
    return perms.view_channel and perms.read_message_history


class Scans(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.lock = asyncio.Lock()
        self.next_scan = 0

    async def report(self, member, kind, *, channel=None, limit=100):
        guild = member.guild
        if guild.id != self.bot.config.guild_id or not is_mod(member, self.bot.config):
            raise UserError("Only moderators can scan message history.")
        if self.lock.locked() or time.monotonic() < self.next_scan:
            raise UserError("A scan is running or just finished. Try again in a minute.")
        async with self.lock:
            self.next_scan = time.monotonic() + 60
            moderation = self.bot.get_cog("Moderation")
            channels = [channel] if channel else guild.text_channels
            checked = hits = visited = skipped = 0
            links = []
            deadline = time.monotonic() + 180
            for room in channels:
                if (room.guild.id != guild.id or not readable(room, member) or not readable(room, guild.me)
                        or visited >= 50 or time.monotonic() >= deadline):
                    skipped += 1
                    continue
                visited += 1
                try:
                    async for msg in room.history(limit=limit):
                        if msg.author.bot:
                            continue
                        checked += 1
                        text = unicodedata.normalize("NFKC", msg.content)
                        reason = None
                        if kind != "swears":
                            reason = scam_link_reason(text, moderation.blocklist)
                        if not reason and kind != "scams" and PROFANITY.search(text):
                            reason = "Possible profanity"
                        if reason:
                            hits += 1
                            if len(links) < 15:
                                links.append(f"[{reason}]({msg.jump_url}) · {room.mention}")
                except discord.HTTPException:
                    skipped += 1
            card = embeds.gold(f"Moderation scan  ·  {hits} possible matches",
                               f"Checked {checked} non-bot messages across {visited} text channels. "
                               f"Skipped or incomplete channels: {skipped}.\n"
                               f"Up to {limit} recent messages per channel. Threads excluded. "
                               "Review matches before acting. No messages were changed.")
            if links:
                card.description += "\n\n" + "\n".join(links)
            return card

    @app_commands.command(description="Privately check recent text messages for profanity or scam links")
    @app_commands.choices(kind=[app_commands.Choice(name=x.title(), value=x) for x in ("swears", "scams", "both")])
    async def scan(self, interaction: discord.Interaction, kind: str = "both",
                   channel: discord.TextChannel | None = None, limit: app_commands.Range[int, 1, 200] = 100):
        await interaction.response.defer(ephemeral=True, thinking=True)
        card = await self.report(interaction.user, kind, channel=channel, limit=limit)
        await respond(interaction, embed=card)


async def setup(bot):
    await bot.add_cog(Scans(bot))
