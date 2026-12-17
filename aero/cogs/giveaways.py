"""Persistent, restart-safe giveaways with optional level weighting."""
from __future__ import annotations

import json
import logging
import random
import time

import discord
from discord import app_commands
from discord.ext import commands, tasks

from cogs.leveling import level_from_xp
from utils import embeds
from utils.checks import admin_only
from utils.helpers import get_channel, get_member, parse_duration
from utils.ui import SafeView, UserError, respond

log = logging.getLogger("aero.giveaways")


def entry_weight(level: int) -> int:
    """1 entry, plus 1 per 5 levels, capped at 6."""
    return 1 + min(level // 5, 5)


def weighted_sample(weights: dict[int, int], count: int) -> list[int]:
    """Weighted sampling without replacement (Efraimidis-Spirakis)."""
    rng = random.SystemRandom()
    keyed = sorted(weights, key=lambda uid: rng.random() ** (1 / weights[uid]), reverse=True)
    return keyed[:count]


def giveaway_embed(row, entries: int) -> discord.Embed:
    ends = int(row["ends_at"])
    embed = embeds.green(f"🎁 {row['prize']}",
                         f"Ends <t:{ends}:R> (<t:{ends}:f>)\nWinners: **{row['winners']}** · Host: <@{row['host_id']}>"
                         + ("\nHigher levels get bonus entries." if row["weighted"] else ""))
    embed.add_field(name="Entrants", value=str(entries))
    return embed


class GiveawayView(SafeView):
    @discord.ui.button(label="Join Giveaway", emoji="🎉", style=discord.ButtonStyle.success,
                       custom_id="giveaway:join")
    async def join(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        db = interaction.client.db
        row = await db.one("SELECT * FROM giveaways WHERE message_id=?", interaction.message.id)
        if row is None or row["status"] != "active" or row["ends_at"] <= time.time():
            raise UserError("This giveaway has ended.")
        _, added = await db.execute("INSERT OR IGNORE INTO giveaway_entries VALUES (?,?)",
                                    row["id"], interaction.user.id)
        if not added:
            await db.execute("DELETE FROM giveaway_entries WHERE giveaway_id=? AND user_id=?",
                             row["id"], interaction.user.id)
        count = (await db.one("SELECT COUNT(*) AS n FROM giveaway_entries WHERE giveaway_id=?", row["id"]))["n"]
        await interaction.response.edit_message(embed=giveaway_embed(row, count))
        await respond(interaction, "You're in! Press again to leave." if added else "You left the giveaway.")


class Giveaways(commands.Cog):
    PERSISTENT_VIEWS = (GiveawayView,)

    def __init__(self, bot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        await self.bot.db.execute("UPDATE giveaways SET status='active' WHERE status='drawing'")
        self.draw_loop.start()

    async def cog_unload(self) -> None:
        self.draw_loop.cancel()

    @app_commands.command(description="Start a giveaway (admin)")
    @app_commands.describe(duration="e.g. 30m, 12h, 3d", weighted="Give higher levels bonus entries")
    @admin_only()
    async def giveaway(self, interaction: discord.Interaction, prize: app_commands.Range[str, 1, 200],
                       duration: str, winners: app_commands.Range[int, 1, 20] = 1, weighted: bool = False):
        length = parse_duration(duration)
        if length is None:
            raise UserError("Use a duration like 30m, 12h or 3d (max 60d).")
        await interaction.response.defer(ephemeral=True)
        db = self.bot.db
        giveaway_id, _ = await db.execute(
            "INSERT INTO giveaways (guild_id,channel_id,host_id,prize,winners,weighted,ends_at) VALUES (?,?,?,?,?,?,?)",
            interaction.guild_id, interaction.channel_id, interaction.user.id, prize, winners, int(weighted),
            time.time() + length.total_seconds())
        row = await db.one("SELECT * FROM giveaways WHERE id=?", giveaway_id)
        role_id = self.bot.config.giveaways_role_id
        try:
            message = await interaction.channel.send(
                content=f"<@&{role_id}>" if role_id else None, embed=giveaway_embed(row, 0), view=GiveawayView(),
                allowed_mentions=discord.AllowedMentions(roles=True))
        except discord.HTTPException:
            await db.execute("DELETE FROM giveaways WHERE id=?", giveaway_id)
            raise
        await db.execute("UPDATE giveaways SET message_id=? WHERE id=?", message.id, giveaway_id)
        await respond(interaction, f"Giveaway started: {message.jump_url}")

    async def pick(self, row, exclude=()) -> list[int]:
        db = self.bot.db
        guild = self.bot.get_guild(row["guild_id"])
        weights = {}
        for entry in await db.all("SELECT user_id FROM giveaway_entries WHERE giveaway_id=?", row["id"]):
            uid = entry["user_id"]
            if uid in exclude or guild is None or await get_member(guild, uid) is None:
                continue
            level = level_from_xp(await db.get_xp(row["guild_id"], uid))[0]
            weights[uid] = entry_weight(level) if row["weighted"] else 1
        return weighted_sample(weights, row["winners"])

    async def announce(self, channel, row, winners: list[int], title: str) -> None:
        text = (f"Congratulations {', '.join(f'<@{w}>' for w in winners)}! You won **{row['prize']}**."
                if winners else f"No eligible entrants for **{row['prize']}**.")
        await channel.send(content=" ".join(f"<@{w}>" for w in winners) or None, embed=embeds.green(title, text),
                           allowed_mentions=discord.AllowedMentions(users=True))

    async def finish(self, row) -> None:
        db = self.bot.db
        _, claimed = await db.execute("UPDATE giveaways SET status='drawing' WHERE id=? AND status='active'", row["id"])
        if not claimed:
            return
        channel = None
        try:
            winners = await self.pick(row)
            channel = await get_channel(self.bot, row["channel_id"])
            if channel is not None:
                await self.announce(channel, row, winners, "Giveaway ended")
        except (discord.Forbidden, discord.NotFound):
            winners = []
        except Exception:
            await db.execute("UPDATE giveaways SET status='active' WHERE id=?", row["id"])
            raise
        await db.execute("UPDATE giveaways SET status='ended', winner_ids=? WHERE id=?",
                         json.dumps(winners), row["id"])
        if channel is not None and row["message_id"]:
            view = SafeView()
            view.add_item(discord.ui.Button(label="Giveaway ended", disabled=True, custom_id="giveaway:ended"))
            try:
                await channel.get_partial_message(row["message_id"]).edit(view=view)
            except discord.HTTPException:
                pass

    @app_commands.command(name="giveawayreroll", description="Pick new winners for an ended giveaway (admin)")
    @app_commands.rename(message_id="message")
    @admin_only()
    async def giveaway_reroll(self, interaction: discord.Interaction, message_id: str):
        if not (message_id.isdigit() and len(message_id) < 20):
            raise UserError("Paste the giveaway's message ID.")
        row = await self.bot.db.one("SELECT * FROM giveaways WHERE message_id=? AND guild_id=?",
                                    int(message_id), interaction.guild_id)
        if row is None or row["status"] != "ended":
            raise UserError("No ended giveaway has that message ID.")
        await interaction.response.defer(ephemeral=True)
        previous = json.loads(row["winner_ids"])
        winners = await self.pick(row, exclude=previous)
        channel = await get_channel(self.bot, row["channel_id"])
        if channel is None:
            raise UserError("I can't access the giveaway channel.")
        await self.announce(channel, row, winners, "Giveaway rerolled")
        await self.bot.db.execute("UPDATE giveaways SET winner_ids=? WHERE id=?",
                                  json.dumps(previous + winners), row["id"])
        await respond(interaction, "Rerolled.")

    @tasks.loop(seconds=20)
    async def draw_loop(self) -> None:
        try:
            for row in await self.bot.db.all(
                    "SELECT * FROM giveaways WHERE status='active' AND ends_at<=?", time.time()):
                try:
                    await self.finish(row)
                except Exception:
                    log.exception("Giveaway %s draw failed", row["id"])
        except Exception:
            log.exception("Giveaway loop failed")

    @draw_loop.before_loop
    async def before_draw(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot) -> None:
    await bot.add_cog(Giveaways(bot))
