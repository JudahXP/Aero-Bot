"""Moderation commands, mod logs and the anti-scam listener."""
from __future__ import annotations

import logging
import re
import time
import unicodedata
from datetime import timedelta

import discord
from discord import app_commands
from discord.ext import commands

from config import BASE_DIR
from utils import embeds
from utils.checks import ensure_outranks, is_mod, perms_or_admin
from utils.helpers import get_channel, parse_duration, safe_dm, truncate
from utils.ui import UserError, respond

log = logging.getLogger("aero.moderation")

URL_HOST = re.compile(r"https?://([^\s/<>()\[\]|?#]+)", re.I)
SAFE_DOMAINS = ("discord.com", "discord.gg", "discord.gift", "discordapp.com", "discordapp.net",
                "discordstatus.com", "steampowered.com", "steamcommunity.com", "youtube.com", "youtu.be")
# Common typosquats of Discord and Steam.
LOOKALIKE = re.compile(r"(dlsc[o0]rd|d[i1]sc[o0]r[cl]d?-?(gift|nitro)|discrod|disc0rd|dicsord|"
                       r"discord-?(nitro|gift|app-)|steamcommun[l1]ty|steancommunity|steamcomunity)", re.I)
BAIT = re.compile(r"free\s+(discord\s+)?nitro|nitro\s+giveaway|claim\s+(your\s+)?(airdrop|crypto|nft)|"
                  r"crypto\s+airdrop|seed\s+phrase|connect\s+your\s+wallet|double\s+your\s+(btc|eth|crypto)", re.I)
MASS_MENTIONS = 5
NEW_ACCOUNT = timedelta(days=7)


def _matches(host: str, domains) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def load_blocklist() -> set[str]:
    path = BASE_DIR / "data" / "scam_domains.txt"
    if not path.exists():
        return set()
    return {line.strip().lower() for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")}


def scam_link_reason(content: str, blocklist: set[str]) -> str | None:
    content = unicodedata.normalize("NFKC", content).translate(dict.fromkeys(map(ord, "​‌‍﻿")))
    hosts = [h.split("@")[-1].split(":")[0].lower().rstrip(".") for h in URL_HOST.findall(content)]
    unknown = [h for h in hosts if not _matches(h, SAFE_DOMAINS)]
    if any(_matches(h, blocklist) for h in hosts):
        return "Blocklisted link"
    if any(LOOKALIKE.search(h) for h in unknown):
        return "Lookalike phishing domain"
    if unknown and BAIT.search(content):
        return "Nitro/crypto bait with a link"
    return None


def scan_message(bot, message: discord.Message) -> str | None:
    """Reason to remove this message, or None. Moderators are exempt."""
    if message.author.bot or is_mod(message.author, bot.config):
        return None
    cog = bot.get_cog("Moderation")
    if reason := scam_link_reason(message.content, cog.blocklist if cog else set()):
        return reason
    if discord.utils.utcnow() - message.author.created_at < NEW_ACCOUNT:
        mentions = len(set(message.raw_mentions)) + len(set(message.raw_role_mentions))
        if mentions >= MASS_MENTIONS or "@everyone" in message.content or "@here" in message.content:
            return "Mass mention from a new account"
    return None


class Moderation(commands.Cog):
    def __init__(self, bot) -> None:
        self.bot = bot
        self.blocklist = load_blocklist()

    async def log_action(self, title: str, **fields) -> None:
        channel = await get_channel(self.bot, self.bot.config.mod_logs_channel_id)
        if (not isinstance(channel, discord.TextChannel) or channel.guild.id != self.bot.config.guild_id
                or channel.permissions_for(channel.guild.default_role).view_channel):
            log.warning("Skipped mod log: configure a private MOD_LOGS_CHANNEL_ID")
            return
        embed = embeds.red(title)
        for name, value in fields.items():
            embed.add_field(name=name.replace("_", " ").title(), value=truncate(str(value), 1024), inline=False)
        try:
            await channel.send(embed=embed)
        except discord.HTTPException:
            log.warning("Could not write to mod-logs")

    async def _finish(self, interaction, title: str, **fields) -> None:
        await self.log_action(title, moderator=interaction.user.mention, **fields)
        await respond(interaction, embed=embeds.green("Done", title))

    @staticmethod
    async def _notify(member, text: str) -> None:
        await safe_dm(member, embed=embeds.red("Moderation notice", text))

    @app_commands.command(description="Time out a member")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.bot_has_permissions(moderate_members=True)
    @perms_or_admin(moderate_members=True)
    async def timeout(self, interaction: discord.Interaction, member: discord.Member, duration: str,
                      reason: app_commands.Range[str, 1, 400] = "No reason given"):
        ensure_outranks(interaction.user, member)
        length = parse_duration(duration, maximum=28 * 86400)
        if length is None:
            raise UserError("Use a duration like 10m, 2h or 7d (max 28d).")
        await interaction.response.defer(ephemeral=True)
        await member.timeout(length, reason=f"{interaction.user}: {reason}")
        await self._notify(member, f"You were timed out for {duration}. Reason: {reason}")
        await self._finish(interaction, "Member timed out", member=f"{member.mention} ({member.id})",
                           duration=duration, reason=reason)

    @app_commands.command(description="Kick a member")
    @app_commands.default_permissions(kick_members=True)
    @app_commands.checks.bot_has_permissions(kick_members=True)
    @perms_or_admin(kick_members=True)
    async def kick(self, interaction: discord.Interaction, member: discord.Member,
                   reason: app_commands.Range[str, 1, 400] = "No reason given"):
        ensure_outranks(interaction.user, member)
        await interaction.response.defer(ephemeral=True)
        await self._notify(member, f"You were kicked from {interaction.guild.name}. Reason: {reason}")
        await member.kick(reason=f"{interaction.user}: {reason}")
        await self._finish(interaction, "Member kicked", member=f"{member} ({member.id})", reason=reason)

    @app_commands.command(description="Ban a user")
    @app_commands.rename(delete_days="days")
    @app_commands.default_permissions(ban_members=True)
    @app_commands.checks.bot_has_permissions(ban_members=True)
    @perms_or_admin(ban_members=True)
    async def ban(self, interaction: discord.Interaction, user: discord.User,
                  reason: app_commands.Range[str, 1, 400] = "No reason given",
                  delete_days: app_commands.Range[int, 0, 7] = 0):
        member = interaction.guild.get_member(user.id)
        if member:
            ensure_outranks(interaction.user, member)
        elif user.id == interaction.user.id:
            raise UserError("You can't ban yourself.")
        await interaction.response.defer(ephemeral=True)
        if member:
            await self._notify(member, f"You were banned from {interaction.guild.name}. Reason: {reason}")
        await interaction.guild.ban(user, reason=f"{interaction.user}: {reason}",
                                    delete_message_seconds=delete_days * 86400)
        await self._finish(interaction, "User banned", user=f"{user} ({user.id})", reason=reason)

    @app_commands.command(description="Warn a member")
    @app_commands.default_permissions(moderate_members=True)
    @perms_or_admin(moderate_members=True)
    async def warn(self, interaction: discord.Interaction, member: discord.Member,
                   reason: app_commands.Range[str, 1, 400]):
        ensure_outranks(interaction.user, member)
        await interaction.response.defer(ephemeral=True)
        warning_id = await self.bot.db.add_warning(interaction.guild_id, member.id, interaction.user.id, reason)
        total = len(await self.bot.db.get_warnings(interaction.guild_id, member.id))
        await self._notify(member, f"You were warned in {interaction.guild.name}. Reason: {reason}")
        await self._finish(interaction, f"Member warned · #{warning_id}", member=f"{member.mention} ({member.id})",
                           reason=reason, total_warnings=total)

    @app_commands.command(description="List a member's warnings")
    @app_commands.default_permissions(moderate_members=True)
    @perms_or_admin(moderate_members=True)
    async def warnings(self, interaction: discord.Interaction, member: discord.User):
        rows = await self.bot.db.get_warnings(interaction.guild_id, member.id)
        lines = [f"`#{r['id']}` <t:{int(r['created_at'])}:d> by <@{r['moderator_id']}>: "
                 f"{truncate(r['reason'], 200)}" for r in rows[:15]]
        await respond(interaction, embed=embeds.red(f"{member}: {len(rows)} warning(s)",
                                                    "\n".join(lines) or "Clean record."))
        await self.log_action("Warnings viewed", moderator=interaction.user.mention, member=member.mention)

    @app_commands.command(description="Revoke one warning while preserving its audit history")
    @app_commands.default_permissions(moderate_members=True)
    @perms_or_admin(moderate_members=True)
    async def unwarn(self, interaction: discord.Interaction, member: discord.Member,
                     warning: app_commands.Range[int, 1, 2147483647], reason: app_commands.Range[str, 1, 400]):
        ensure_outranks(interaction.user, member)
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not await self.bot.db.revoke_warning(interaction.guild_id, member.id, warning, interaction.user.id, reason):
            raise UserError("No active warning with that ID for this member.")
        await safe_dm(member, embed=embeds.green(f"Warning #{warning} revoked", reason))
        await self._finish(interaction, f"Warning #{warning} revoked", member=member.mention, reason=reason)

    @app_commands.command(description="End a member's timeout early")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.checks.bot_has_permissions(moderate_members=True)
    @perms_or_admin(moderate_members=True)
    async def untimeout(self, interaction: discord.Interaction, member: discord.Member,
                        reason: app_commands.Range[str, 1, 400]):
        ensure_outranks(interaction.user, member)
        if not member.is_timed_out():
            raise UserError("This member has no active timeout.")
        await interaction.response.defer(ephemeral=True, thinking=True)
        await member.timeout(None, reason=f"{interaction.user}: {reason}")
        await safe_dm(member, embed=embeds.green("Timeout lifted", reason))
        await self._finish(interaction, "Timeout lifted", member=member.mention, reason=reason)

    @app_commands.command(description="Set the channel delay in seconds, or use zero to disable")
    @app_commands.default_permissions(manage_channels=True)
    @app_commands.checks.bot_has_permissions(manage_channels=True)
    @perms_or_admin(manage_channels=True)
    async def slowmode(self, interaction: discord.Interaction, seconds: app_commands.Range[int, 0, 21600]):
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            raise UserError("Use slowmode in a text channel.")
        await interaction.response.defer(ephemeral=True, thinking=True)
        before = channel.slowmode_delay
        await channel.edit(slowmode_delay=seconds, reason=f"Slowmode by {interaction.user}")
        await self._finish(interaction, f"Slowmode · {before}s → {seconds}s", channel=channel.mention)

    @app_commands.command(description="Save a staff-only note without warning the member")
    @app_commands.default_permissions(moderate_members=True)
    @perms_or_admin(moderate_members=True)
    async def modnote(self, interaction: discord.Interaction, member: discord.Member,
                      note: app_commands.Range[str, 1, 600]):
        ensure_outranks(interaction.user, member)
        if not note.strip():
            raise UserError("Add some context first.")
        await interaction.response.defer(ephemeral=True, thinking=True)
        note_id, _ = await self.bot.db.execute(
            "INSERT INTO mod_notes (guild_id,user_id,moderator_id,note,created_at) VALUES (?,?,?,?,?)",
            interaction.guild_id, member.id, interaction.user.id, note.strip(), time.time())
        await self._finish(interaction, f"Staff note #{note_id} saved", member=member.mention)

    @app_commands.command(description="Privately check a member's warnings, timeout and recent staff notes")
    @app_commands.default_permissions(moderate_members=True)
    @perms_or_admin(moderate_members=True)
    async def modhistory(self, interaction: discord.Interaction, member: discord.Member):
        db = self.bot.db
        warnings = await db.get_warnings(interaction.guild_id, member.id)
        notes = await db.all("SELECT * FROM mod_notes WHERE guild_id=? AND user_id=? ORDER BY id DESC LIMIT 5",
                             interaction.guild_id, member.id)
        revoked = await db.all(
            "SELECT r.* FROM warning_revocations r JOIN warnings w ON w.id=r.warning_id "
            "WHERE w.guild_id=? AND w.user_id=? ORDER BY r.created_at DESC LIMIT 3",
            interaction.guild_id, member.id)
        card = embeds.blue("Moderation history", f"{member.mention}  •  `{member.id}`")
        card.set_thumbnail(url=member.display_avatar.url)
        card.add_field(name="Account created", value=discord.utils.format_dt(member.created_at, "R"))
        card.add_field(name="Timeout", value=discord.utils.format_dt(member.timed_out_until, "R")
                       if member.is_timed_out() else "None")
        card.add_field(name="Active warnings", value=str(len(warnings)))
        for row in warnings[:3]:
            card.add_field(name=f"Warning #{row['id']}", value=truncate(row["reason"], 220), inline=False)
        for row in revoked:
            card.add_field(name=f"Revoked #{row['warning_id']}", value=f"<@{row['moderator_id']}> · {truncate(row['reason'], 220)}",
                           inline=False)
        for row in notes:
            card.add_field(name=f"Note #{row['id']}", inline=False,
                           value=f"<@{row['moderator_id']}> · <t:{int(row['created_at'])}:d>\n{row['note']}")
        await respond(interaction, embed=card)
        await self.log_action("History viewed", moderator=interaction.user.mention, member=member.mention)

    @app_commands.command(description="Delete recent messages")
    @app_commands.default_permissions(manage_messages=True)
    @app_commands.checks.bot_has_permissions(manage_messages=True, read_message_history=True)
    @perms_or_admin(manage_messages=True)
    async def purge(self, interaction: discord.Interaction, amount: app_commands.Range[int, 1, 100],
                    member: discord.User | None = None):
        await interaction.response.defer(ephemeral=True)
        check = (lambda m: m.author.id == member.id) if member else (lambda m: True)
        deleted = await interaction.channel.purge(limit=amount, check=lambda m: not m.pinned and check(m), reason=str(interaction.user))
        await self._finish(interaction, f"Purged {len(deleted)} message(s)",
                           channel=interaction.channel.mention, filter=member.mention if member else "None")

    @app_commands.command(description="Lock or unlock this channel")
    @app_commands.default_permissions(manage_channels=True)
    @app_commands.checks.bot_has_permissions(manage_channels=True, manage_roles=True)
    @perms_or_admin(manage_channels=True)
    async def lockdown(self, interaction: discord.Interaction,
                       reason: app_commands.Range[str, 1, 400] = "No reason given"):
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            raise UserError("Lockdown works in regular text channels.")
        await interaction.response.defer(ephemeral=True)
        everyone = interaction.guild.default_role
        overwrite = channel.overwrites_for(everyone)
        fields = ("send_messages", "send_messages_in_threads", "create_public_threads", "create_private_threads")
        key = f"lockdown:{channel.id}"
        saved = await self.bot.db.get_state(key)
        if saved is None:
            await self.bot.db.set_state(key, {f: getattr(overwrite, f) for f in fields})
            overwrite.update(**{f: False for f in fields})
            title = "Channel locked"
        else:
            overwrite.update(**saved)  # restore exactly what was there before
            title = "Channel unlocked"
        try:
            await channel.set_permissions(everyone, overwrite=None if overwrite.is_empty() else overwrite,
                                          reason=f"{interaction.user}: {reason}")
        except discord.HTTPException:
            if saved is None:
                await self.bot.db.execute("DELETE FROM bot_state WHERE key=?", key)
            raise
        if saved is not None:
            await self.bot.db.execute("DELETE FROM bot_state WHERE key=?", key)
        await self._finish(interaction, title, channel=channel.mention, reason=reason)

    # ── anti-scam ────────────────────────────────────────────
    async def _screen(self, message: discord.Message) -> None:
        if not message.guild or message.guild.id != self.bot.config.guild_id:
            return
        reason = scan_message(self.bot, message)
        if reason is None:
            return
        try:
            await message.delete()
            action = "Deleted"
        except discord.HTTPException:
            action = "Flagged (could not delete)"
        await self.log_action(f"Anti-scam: {reason}", user=f"{message.author.mention} ({message.author.id})",
                              channel=message.channel.mention, action=action,
                              content=f"```{truncate(message.content.replace('```', ''), 900)}```")

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        await self._screen(message)

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message) -> None:
        if before.content != after.content:
            await self._screen(after)


async def setup(bot) -> None:
    await bot.add_cog(Moderation(bot))
