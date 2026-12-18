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
PERIOD = timedelta(days=1)
KEY = "community_polls"
BACKUPS = {
    "Which biome would you build a starter base in?": ["Cherry grove", "Desert", "Taiga", "Jungle"],
    "What belongs on the movie night menu?": ["Popcorn", "Nachos", "Pizza", "Ice cream"],
    "Which power would you borrow for a day?": ["Flight", "Teleportation", "Time freeze", "Invisibility"],
    "What makes a video worth watching twice?": ["The jokes", "The editing", "The challenge", "The ending"],
    "Pick a soundtrack for your next gaming session.": ["Lo-fi", "Rock", "Electronic", "Game music"],
    "Which pet would you bring on a space mission?": ["Cat", "Dog", "Parrot", "Tiny dragon"],
    "How would you spend a bonus hour this weekend?": ["Play a game", "Go outside", "Create something", "Nap"],
    "You have one inventory slot left. What comes along?": ["Water bucket", "Golden apple", "Ender pearl", "Boat"],
    "Which Outlast twist would shake up a round most?": ["Secret ally", "Team swap", "No crafting", "Shared health"],
    "What would you build in a community world?": ["Spawn town", "Railway", "Theme park", "Secret base"],
    "Pick a stream theme for a rainy night.": ["Cozy building", "Horror maps", "Viewer games", "Hardcore survival"],
    "Which skill would you instantly master?": ["Editing", "Redstone", "Parkour", "Drawing"],
    "Pick your ideal co-op teammate.": ["Strategist", "Builder", "Explorer", "Comic relief"],
    "Which challenge would you watch first?": ["Speedrun", "Build battle", "Survival race", "Puzzle hunt"],
}


def valid_idea(idea: PollIdea, recent: list[str]) -> bool:
    q, options = idea.question, idea.choices
    keys = {normalize_question(x) for x in options}
    return (2 <= len(options) <= 5 and len(keys) == len(options) and "" not in keys
            and normalize_question(q) not in {normalize_question(x) for x in recent} | {""}
            and len(q) <= 200 and all(len(x) <= 55 for x in options)
            and not re.search(r"[@<>\n\r]|https?:|www\.|discord\.gg|\w+\.\w+", " ".join([q, *options]), re.I))


def choose(idea: PollIdea | None, recent: list[str]) -> PollIdea:
    if idea and valid_idea(idea, recent):
        return PollIdea(question=idea.question.strip(), choices=[x.strip() for x in idea.choices])
    seen = {normalize_question(q) for q in recent}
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
        # Older schedules stored the end of a 72-hour interval.
        state = await self.bot.db.get_state(KEY, {})
        if "next" in state and "daily" not in state:
            state["next"] -= 2 * 86400
            state["daily"] = True
            await self.bot.db.set_state(KEY, state)
        self.scheduler.start()

    async def cog_unload(self):
        self.scheduler.cancel()

    @poll.command(name="setup", description="Start or move the daily community poll")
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

    @poll.command(name="queue", description="Set the next daily poll with 2–5 choices separated by |")
    @admin_only()
    async def queue(self, interaction: discord.Interaction, question: app_commands.Range[str, 3, 200],
                    choices: app_commands.Range[str, 3, 300]):
        idea = PollIdea(question=question.strip(), choices=[x.strip() for x in choices.split("|")])
        if not valid_idea(idea, []):
            raise UserError("Use 2–5 distinct options up to 55 characters each. Avoid links, line breaks and mentions.")
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self.lock:
            await self.bot.db.set_state("next_poll", idea.model_dump())
        await respond(interaction, embed=embeds.blue("Next daily poll", idea.question + "\n\n" +
                      "\n".join(f"• {x}" for x in idea.choices)))

    @poll.command(name="unqueue", description="Return the next poll to automatic selection")
    @admin_only()
    async def unqueue(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self.lock:
            await self.bot.db.set_state("next_poll", None)
        await respond(interaction, "Automatic questions restored.")

    async def fetch_poll(self, member, link=None):
        state = await self.bot.db.get_state(KEY, {})
        url = link or state.get("link", "")
        match = re.fullmatch(r"https://(?:www\.)?discord.com/channels/(\d+)/(\d+)/(\d+)", url)
        if not match or int(match[1]) != self.bot.config.guild_id:
            raise UserError("Use a Discord message link to an Aero poll in this server.")
        channel = await get_channel(self.bot, int(match[2]))
        if not channel or channel.guild.id != self.bot.config.guild_id:
            raise UserError("I can't access that poll channel.")
        perms = channel.permissions_for(member)
        if not (perms.view_channel and perms.read_message_history):
            raise UserError("You need access to that poll channel.")
        try:
            message = await channel.fetch_message(int(match[3]))
        except discord.NotFound:
            raise UserError("That poll message was deleted.") from None
        if message.author.id != self.bot.user.id or not message.poll:
            raise UserError("Choose a poll posted by Aero.")
        return message

    @poll.command(description="Close the latest Aero poll early or specify its message link")
    @admin_only()
    async def end(self, interaction: discord.Interaction, link: str | None = None, pause: bool = False):
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self.lock:
            message = await self.fetch_poll(interaction.user, link)
            if not message.poll.is_finalised():
                await message.end_poll()
            if pause:
                state = await self.bot.db.get_state(KEY, {})
                state["enabled"] = False
                await self.bot.db.set_state(KEY, state)
        await respond(interaction, f"[Voting closed]({message.jump_url}). " +
                      ("Daily polls paused." if pause else "The daily schedule is unchanged."))

    @poll.command(description="See current vote totals for the latest Aero poll or a message link")
    @admin_only()
    async def results(self, interaction: discord.Interaction, link: str | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        message = await self.fetch_poll(interaction.user, link)
        poll = message.poll
        lines = [f"**{a.vote_count or 0}**  ·  {a.text}" for a in
                 sorted(poll.answers, key=lambda a: a.vote_count or 0, reverse=True)]
        card = embeds.blue(poll.question, "\n".join(lines))
        card.add_field(name="Final" if poll.is_finalised() else "Live totals · approximate", value=f"[View poll]({message.jump_url})")
        await respond(interaction, embed=card)

    @poll.command(name="pause", description="Stop future polls without closing the current vote")
    @admin_only()
    async def pause(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self.lock:
            state = await self.bot.db.get_state(KEY, {})
            state["enabled"] = False
            await self.bot.db.set_state(KEY, state)
        await respond(interaction, "Automatic polls paused. Use /poll setup to resume.")

    @poll.command(description="Resume daily polls in the saved channel")
    @admin_only()
    async def resume(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self.lock:
            state = await self.bot.db.get_state(KEY, {})
            if not state.get("channel"):
                raise UserError("Pick a channel with /poll setup first.")
            state["enabled"] = True
            await self.bot.db.set_state(KEY, state)
        await respond(interaction, embed=self.summary(state))

    @poll.command(name="status", description="Check the next poll time and last post")
    @admin_only()
    async def status(self, interaction: discord.Interaction):
        card = self.summary(await self.bot.db.get_state(KEY, {}))
        if queued := await self.bot.db.get_state("next_poll"):
            card.add_field(name="Queued question", value=queued["question"], inline=False)
        await respond(interaction, embed=card)

    def summary(self, state):
        if not state.get("enabled"):
            return embeds.blue("Community polls  ·  Off", "Choose a channel with `/poll setup`.")
        due = int(max(state.get("next", 0), state.get("retry", 0)))
        when = f"<t:{due}:R>" if due > time.time() else "Next minute"
        card = embeds.blue("Community polls  ·  Daily", f"<#{state['channel']}>  •  Next attempt {when}")
        role = self.bot.config.polls_role_id
        card.add_field(name="Notifications", value=f"<@&{role}>" if role else "Set POLLS_ROLE_ID to enable pings.")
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
            queued = await self.bot.db.get_state("next_poll")
            if queued:
                idea = PollIdea.model_validate(queued)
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
                await self.bot.db.set_state(KEY, dict(enabled=True, daily=True, channel=channel.id, link=message.jump_url,
                                                      recent=recent[-5:] + [idea.question],
                                                      next=time.time() + PERIOD.total_seconds()))
                if queued:
                    await self.bot.db.set_state("next_poll", None)
                return
        state["retry"] = time.time() + 900
        await self.bot.db.set_state(KEY, state)


async def setup(bot):
    await bot.add_cog(Polls(bot))
