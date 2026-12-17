"""Persistent, single-server community polls."""
from __future__ import annotations

import asyncio
import logging
import random
import re
import time
from datetime import timedelta

import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils import embeds
from utils.checks import admin_only
from utils.gemini import GeminiError, PollIdea
from utils.helpers import get_channel, normalize_question, role_ping
from utils.ui import UserError, respond

log = logging.getLogger("aero.polls")
PERIOD = timedelta(days=3)
KEY = "community_polls"
BACKUPS = {
    "Which biome would you build a starter base in?": ["Cherry grove", "Desert", "Taiga", "Jungle"],
    "What belongs on the movie night menu?": ["Popcorn", "Nachos", "Pizza", "Ice cream"],
    "Which power would you borrow for a day?": ["Flight", "Teleportation", "Time freeze", "Invisibility"],
    "What makes a video worth watching twice?": ["The jokes", "The editing", "The challenge", "The ending"],
    "Pick a soundtrack for your next gaming session.": ["Lo-fi", "Rock", "Electronic", "Game music"],
    "Which pet would you bring on a space mission?": ["Cat", "Dog", "Parrot", "Tiny dragon"],
    "How would you spend a bonus hour this weekend?": ["Play a game", "Go outside", "Create something", "Nap"],
    "Which challenge would you watch first?": ["Speedrun", "Build battle", "Survival race", "Puzzle hunt"],
}


def choose(idea: PollIdea | None, recent: list[str]) -> PollIdea:
    seen = {normalize_question(q) for q in recent}
    if idea:
        q = idea.question.strip()
        options = [x.strip() for x in idea.choices]
        keys = {normalize_question(x) for x in options}
        if (2 <= len(options) <= 5 and len(keys) == len(options) and "" not in keys
                and normalize_question(q) not in seen | {""} and len(q) <= 200
                and all(len(x) <= 55 for x in options)
                and not re.search(r"[@<>\n\r]|https?:|www\.|discord\.gg|\w+\.\w+", " ".join([q, *options]), re.I)):
            return PollIdea(question=q, choices=options)
    q = random.choice([q for q in BACKUPS if normalize_question(q) not in seen])
    return PollIdea(question=q, choices=BACKUPS[q])


def can_post(channel, guild_id):
    if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild_id:
        return False
    perms = channel.permissions_for(channel.guild.me)
    return perms.view_channel and perms.send_messages and perms.send_polls


class Polls(commands.Cog):
    poll = app_commands.Group(name="poll", description="Manage automatic community polls")

    def __init__(self, bot):
        self.bot = bot
        self.lock = asyncio.Lock()

    async def cog_load(self):
        self.scheduler.start()

    async def cog_unload(self):
        self.scheduler.cancel()

    @poll.command(name="setup", description="Start or move the three-day community poll")
    @admin_only()
    async def configure(self, interaction: discord.Interaction, channel: discord.TextChannel):
        if not can_post(channel, self.bot.config.guild_id):
            raise UserError("I need View Channel, Send Messages and Send Polls in that channel.")
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self.lock:
            state = await self.bot.db.get_state(KEY, {})
            state.update(channel=channel.id, enabled=True)
            state.pop("error", None)
            state.pop("retry", None)
            await self.bot.db.set_state(KEY, state)
        await respond(interaction, embed=self.summary(state))

    @poll.command(name="pause", description="Stop future polls without closing the current vote")
    @admin_only()
    async def pause(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self.lock:
            state = await self.bot.db.get_state(KEY, {})
            state["enabled"] = False
            await self.bot.db.set_state(KEY, state)
        await respond(interaction, "Automatic polls paused. Use /poll setup to resume.")

    @poll.command(name="status", description="Check the next poll time and last post")
    @admin_only()
    async def status(self, interaction: discord.Interaction):
        await respond(interaction, embed=self.summary(await self.bot.db.get_state(KEY, {})))

    def summary(self, state):
        if not state.get("enabled"):
            return embeds.blue("Community polls  ·  Off", "Choose a channel with `/poll setup`.")
        due = int(max(state.get("next", 0), state.get("retry", 0)))
        when = f"<t:{due}:R>" if due > time.time() else "Next minute"
        card = embeds.blue("Community polls  ·  Every 3 days", f"<#{state['channel']}>  •  Next attempt {when}")
        if state.get("link"):
            card.add_field(name="Latest poll", value=f"[{state['recent'][-1]}]({state['link']})", inline=False)
        if state.get("error"):
            card.add_field(name="Delivery issue", value=state["error"], inline=False)
        return card

    @tasks.loop(minutes=1)
    async def scheduler(self):
        try:
            async with self.lock:
                await self.tick()
        except Exception:
            log.exception("Community poll check failed")

    @scheduler.before_loop
    async def ready(self):
        await self.bot.wait_until_ready()

    async def tick(self):
        state = await self.bot.db.get_state(KEY, {})
        if not state.get("enabled") or max(state.get("next", 0), state.get("retry", 0)) > time.time():
            return
        channel = await get_channel(self.bot, state["channel"])
        recent = state.get("recent", [])
        if not can_post(channel, self.bot.config.guild_id):
            state["error"] = "Check the channel and Aero’s Send Polls permission."
        else:
            try:
                idea = await self.bot.gemini.poll(recent)
            except GeminiError:
                idea = None
            idea = choose(idea, recent)
            poll = discord.Poll(question=idea.question, duration=PERIOD)
            for option in idea.choices:
                poll.add_answer(text=option)
            try:
                message = await channel.send(poll=poll, **role_ping(self.bot.config.polls_role_id))
            except discord.HTTPException as exc:
                state["error"] = f"Discord rejected the poll (code {exc.code})."
            else:
                await self.bot.db.set_state(KEY, dict(enabled=True, channel=channel.id, link=message.jump_url,
                                                      recent=recent[-5:] + [idea.question],
                                                      next=time.time() + PERIOD.total_seconds()))
                return
        state["retry"] = time.time() + 900
        await self.bot.db.set_state(KEY, state)


async def setup(bot):
    await bot.add_cog(Polls(bot))
