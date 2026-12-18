"""Outlast: applications, seasons, elimination voting, finale and AI brainstorming."""
from __future__ import annotations

import logging
import random
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands, tasks

from config import BASE_DIR
from cogs.tickets import open_interview
from utils import embeds
from utils.checks import admin_only, require_mod, is_mod
from utils.helpers import get_channel, get_member, parse_duration, safe_dm, truncate
from utils.ui import SafeModal, SafeView, UserError, guarded, respond

log = logging.getLogger("aero.outlast")
IGN_PATTERN = re.compile(r"\.?[A-Za-z0-9_]{3,16}")  # leading dot = Bedrock via Geyser


def head_url(ign: str) -> str:
    return f"https://mc-heads.net/avatar/{ign.lstrip('.')}/128"


async def set_roles(member: discord.Member | None, *, add: int = 0, remove: int = 0) -> bool:
    """Best-effort role swap. Returns False if anything could not be applied."""
    if member is None:
        return False
    ok = True
    for role_id, action in ((remove, member.remove_roles), (add, member.add_roles)):
        if not role_id:
            continue
        role = member.guild.get_role(role_id)
        if role is None:
            ok = False
            continue
        try:
            await action(role, reason="Outlast roster update")
        except discord.HTTPException:
            ok = False
    return ok


def validate_reviews(channel, guild, config, public_id=None):
    if (not isinstance(channel, discord.TextChannel) or channel.guild.id != guild.id
            or channel.id == public_id or channel.permissions_for(guild.default_role).view_channel):
        raise UserError("Choose a separate staff-only text channel with /outlast reviews.")
    for target, overwrite in channel.overwrites.items():
        if overwrite.view_channel is not True or target == guild.me:
            continue
        if isinstance(target, discord.Role):
            permissions = target.permissions
            staff = (target.tags is not None and target.tags.bot_id == guild.me.id) or (target.id in (config.admin_role_id, config.mod_role_id)
                     or permissions.administrator or permissions.manage_guild or permissions.moderate_members)
        else:
            staff = is_mod(target, config)
        if not staff:
            raise UserError("Remove non-staff access to the review channel or configure the staff role IDs.")
    perms = channel.permissions_for(guild.me)
    if not (perms.view_channel and perms.send_messages and perms.embed_links):
        raise UserError("Aero needs View Channel, Send Messages and Embed Links in the review channel.")


async def review_channel(interaction, *, submitting=False):
    bot = interaction.client
    target = await bot.db.get_state("outlast_reviews", bot.config.outlast_apps_channel_id)
    channel = await get_channel(bot, target)
    validate_reviews(channel, interaction.guild, bot.config, interaction.channel_id if submitting else None)
    return channel


def application_card(app):
    card = embeds.gold(f"✨ Outlast  ·  Application #{app['id']}", f"<@{app['user_id']}>  •  **{app['status'].title()}**")
    card.set_thumbnail(url=head_url(app["ign"]))
    card.add_field(name="Minecraft", value=f"`{app['ign']}`")
    card.add_field(name="Time zone", value=app["timezone"])
    card.add_field(name="Weekend availability", value=app["availability"], inline=False)
    card.add_field(name="Mic and recording", value=app["recording"], inline=False)
    view = SafeView()
    for action in ("interview", "accept", "waitlist", "deny"):
        if action != "waitlist" or app["status"] == "pending":
            view.add_item(ApplicationButton(action, app["id"]))
    return card, view


async def begin_application(interaction: discord.Interaction) -> None:
    db = interaction.client.db
    season = await db.active_season(interaction.guild_id)
    if season is None:
        raise UserError("Applications are closed: there's no active season.")
    existing = await db.one("SELECT status FROM outlast_applications WHERE season_id=? AND user_id=?",
                            season["id"], interaction.user.id)
    if existing:
        raise UserError(f"You already applied this season (status: {existing['status']}).")
    if await db.get_state(f"applications_closed:{season['id']}"):
        raise UserError("Applications are closed for this season.")
    await review_channel(interaction, submitting=True)
    await interaction.response.send_modal(ApplicationModal(season["id"]))


class ApplicationModal(SafeModal, title="Apply for Outlast"):
    ign = discord.ui.TextInput(label="Minecraft IGN", min_length=3, max_length=17)
    tz = discord.ui.TextInput(label="Timezone", placeholder="e.g. EST, UTC+1", max_length=50)
    availability = discord.ui.TextInput(label="Weekend availability", style=discord.TextStyle.paragraph,
                                        max_length=500)
    recording = discord.ui.TextInput(label="Microphone and audio setup", style=discord.TextStyle.paragraph,
                                     max_length=500)

    quality = discord.ui.TextInput(label="Can you record quality gameplay if needed?",
                                   placeholder="Yes, no or unsure. Include resolution, FPS and whether you can capture clear audio.",
                                   style=discord.TextStyle.paragraph, max_length=400)

    def __init__(self, season_id: int) -> None:
        super().__init__()
        self.season_id = season_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        bot = interaction.client
        ign = self.ign.value.strip()
        if not IGN_PATTERN.fullmatch(ign):
            raise UserError("That isn't a valid Minecraft username (3-16 letters, numbers or _).")
        await interaction.response.defer(ephemeral=True, thinking=True)
        channel = await review_channel(interaction, submitting=True)
        season = await bot.db.active_season(interaction.guild_id)
        if not season or season["id"] != self.season_id or await bot.db.get_state(f"applications_closed:{self.season_id}"):
            raise UserError("Applications have closed for this season.")
        if not all(field.value.strip() for field in (self.tz, self.availability, self.recording, self.quality)):
            raise UserError("Please fill in every answer.")
        try:
            app_id, _ = await bot.db.execute(
                "INSERT INTO outlast_applications (season_id,user_id,ign,timezone,availability,recording,created_at) "
                "VALUES (?,?,?,?,?,?,?)",
                self.season_id, interaction.user.id, ign, self.tz.value, self.availability.value,
                f"{self.recording.value}\n\n**Recording availability and quality**\n{self.quality.value}", time.time())
        except sqlite3.IntegrityError:
            raise UserError("You already applied this season.") from None

        app = await bot.db.one("SELECT * FROM outlast_applications WHERE id=?", app_id)
        embed, view = application_card(app)
        try:
            await channel.send(embed=embed, view=view)
        except discord.HTTPException:
            await bot.db.execute("DELETE FROM outlast_applications WHERE id=?", app_id)
            raise
        receipt = embeds.gold("✨ Outlast  ·  Pending review",
                              f"Thanks, **{ign}**! Staff received your application for **{season['name']}**.\n"
                              "We’ll DM you when your status changes. Check it anytime with `/outlast status`.")
        sent = await safe_dm(interaction.user, embed=receipt)
        await respond(interaction, "Application received. Check your DMs." if sent else
                      "Application received. I couldn't DM you. Check `/outlast status` for updates.")


class ApplicationButton(discord.ui.DynamicItem[discord.ui.Button],
                        template=r"outlast:app:(?P<action>accept|waitlist|deny|interview):(?P<id>\d+)"):
    STYLES = {"accept": discord.ButtonStyle.success, "waitlist": discord.ButtonStyle.secondary,
              "deny": discord.ButtonStyle.danger, "interview": discord.ButtonStyle.primary}

    def __init__(self, action: str, app_id: int) -> None:
        super().__init__(discord.ui.Button(label="Open interview" if action == "interview" else action.title(), style=self.STYLES[action],
                                           custom_id=f"outlast:app:{action}:{app_id}"))
        self.action, self.app_id = action, app_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["action"], int(match["id"]))

    @guarded
    async def callback(self, interaction: discord.Interaction) -> None:
        require_mod(interaction)
        if (await review_channel(interaction)).id != interaction.channel_id:
            raise UserError("Use /outlast review to reopen this application in the staff channel.")
        await interaction.response.send_modal(DecisionModal(self.action, self.app_id, interaction.message))


class DecisionModal(SafeModal):
    def __init__(self, action, app_id, card):
        interview = action == "interview"
        super().__init__(title="Ask the applicant" if interview else f"{action.title()} application #{app_id}")
        self.action, self.app_id, self.card = action, app_id, card
        self.feedback = discord.ui.TextInput(
            label="Interview question" if interview else "Message to applicant (optional)",
            placeholder="What would you like to clarify?" if interview else "Explain the decision or share next steps.",
            required=interview, max_length=900, style=discord.TextStyle.paragraph)
        self.add_item(self.feedback)

    async def on_submit(self, interaction):
        require_mod(interaction)
        await interaction.response.defer(ephemeral=True, thinking=True)
        if (await review_channel(interaction)).id != interaction.channel_id:
            raise UserError("Use /outlast review in the current review channel.")
        bot, note = interaction.client, ""
        feedback = self.feedback.value.strip()
        app = await bot.db.one(
            "SELECT a.* FROM outlast_applications a JOIN outlast_seasons s ON a.season_id=s.id "
            "WHERE a.id=? AND s.guild_id=? AND s.status='active' AND a.status IN ('pending','waitlist')",
            self.app_id, interaction.guild_id)
        if not app:
            raise UserError("This application is no longer open.")
        if app["user_id"] == interaction.user.id:
            raise UserError("Another moderator must review your own application.")
        if self.action == "interview":
            if not feedback:
                raise UserError("Add a question first.")
            member = await get_member(interaction.guild, app["user_id"])
            if member is None:
                raise UserError("The applicant is no longer in this server.")
            thread = await open_interview(interaction, app, member, feedback)
            await respond(interaction, f"Question sent in {thread.mention}. The application remains open.")
            return
        if self.action == "accept":
            app, reason = await bot.db.accept_application(self.app_id, interaction.user.id,
                                                          bot.config.max_contestants, feedback)
            if app is None:
                raise UserError(reason)
            member = await get_member(interaction.guild, app["user_id"])
            if not await set_roles(member, add=bot.config.contestant_role_id,
                                   remove=bot.config.eliminated_role_id):
                note = " (role not applied: add it manually)"
            status, colour = "Accepted", embeds.GREEN
            message = "You're **in** Outlast! Watch for weekend session pings."
        else:
            status = "waitlist" if self.action == "waitlist" else "denied"
            if not await bot.db.review_application(self.app_id, interaction.user.id, status, feedback):
                raise UserError("That application was already decided.")
            colour = embeds.GOLD if status == "waitlist" else embeds.RED
            message = ("You're on the Outlast **waitlist**. We'll message you if a spot opens."
                       if status == "waitlist" else
                       "Your Outlast application wasn't accepted this time. Thanks for applying!")
            status = "Waitlisted" if status == "waitlist" else "Denied"

        user = bot.get_user(app["user_id"]) or await get_member(interaction.guild, app["user_id"])
        notice = embeds.build(f"✨ Outlast  ·  {status}", message, colour=colour)
        if feedback:
            notice.add_field(name="Message from staff", value=feedback, inline=False)
        if not user or not await safe_dm(user, embed=notice):
            note += " (DM unavailable, saved to /outlast status)"
        embed, view = application_card(app)
        embed.title = f"✨ Outlast  ·  {status}"
        embed.description = f"<@{app['user_id']}>  •  Application #{self.app_id}"
        embed.colour = colour
        if feedback:
            embed.add_field(name="Sent to applicant", value=feedback, inline=False)
        embed.set_footer(text=f"{status} by {interaction.user}{note}")
        if status == "Waitlisted":
            view = SafeView()
            for action in ("interview", "accept", "deny"):
                view.add_item(ApplicationButton(action, self.app_id))
        else:
            view = None
        try:
            await self.card.edit(embed=embed, view=view)
        except discord.HTTPException:
            note += " (could not refresh review card)"
        await respond(interaction, f"Application #{self.app_id} · {status}{note}")


class ApplyView(SafeView):
    @discord.ui.button(label="Apply for Outlast", style=discord.ButtonStyle.primary, emoji="✨",
                       custom_id="outlast:apply")
    async def apply(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await begin_application(interaction)


class VoteButton(discord.ui.DynamicItem[discord.ui.Button],
                 template=r"outlast:vote:(?P<episode>\d+):(?P<user>\d+)"):
    def __init__(self, episode_id: int, contestant_id: int, label: str = "Vote") -> None:
        super().__init__(discord.ui.Button(label=label[:80], style=discord.ButtonStyle.primary,
                                           custom_id=f"outlast:vote:{episode_id}:{contestant_id}"))
        self.episode_id, self.contestant_id = episode_id, contestant_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["episode"]), int(match["user"]), item.label)

    @guarded
    async def callback(self, interaction: discord.Interaction) -> None:
        result = await interaction.client.db.cast_vote(self.episode_id, interaction.user.id, self.contestant_id)
        if result == "closed":
            raise UserError("Voting for this episode is closed.")
        if result == "duplicate":
            raise UserError("You've already used your Discord vote this episode. Votes are final.")
        await respond(interaction, embed=embeds.green(
            "Vote counted", f"You voted for <@{self.contestant_id}>. Don't forget the Google Form too!"))


class Outlast(commands.Cog):
    PERSISTENT_VIEWS = (ApplyView,)
    DYNAMIC_ITEMS = (ApplicationButton, VoteButton)

    outlast = app_commands.Group(name="outlast", description="The Outlast competition")

    def __init__(self, bot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.scheduler.start()

    async def cog_unload(self) -> None:
        self.scheduler.cancel()

    async def _season(self, guild_id: int):
        season = await self.bot.db.active_season(guild_id)
        if season is None:
            raise UserError("No active season. Start one with /outlast seasonstart.")
        return season

    async def _channel(self):
        channel = await get_channel(self.bot, self.bot.config.outlast_channel_id)
        if channel is None:
            raise UserError("OUTLAST_CHANNEL_ID isn't set or I can't access it.")
        return channel

    # ── applications ─────────────────────────────────────────
    @outlast.command(name="apply", description="Apply to compete in Outlast")
    async def apply(self, interaction: discord.Interaction) -> None:
        await begin_application(interaction)

    @outlast.command(name="applypanel", description="Post the Apply button (admin)")
    @admin_only()
    @app_commands.describe(message="Existing Aero application panel message ID to update in this channel")
    async def apply_panel(self, interaction: discord.Interaction, message: str | None = None) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        await review_channel(interaction, submitting=True)
        card = embeds.gold("✨ Outlast  ·  Join the cast",
                           "One spot at the top. Can you survive the twists, win the challenges "
                           "and outlast the other players in Minecraft?")
        card.add_field(name="Before you apply", inline=False,
                       value="Have your Minecraft name, time zone, weekend availability and mic setup ready. Tell us if you can record clear gameplay and audio.")
        card.add_field(name="What happens next?", inline=False,
                       value="Staff review your answers privately. We’ll DM your decision. "
                             "Use `/outlast status` to check your application.")
        if message:
            if not re.fullmatch(r"[0-9]{15,20}", message):
                raise UserError("Use Copy Message ID on the existing Outlast panel.")
            panel = await interaction.channel.fetch_message(int(message))
            if panel.author.id != self.bot.user.id or not any(
                    getattr(child, "custom_id", None) == "outlast:apply"
                    for row in panel.components for child in getattr(row, "children", [])):
                raise UserError("That message is not an Aero application panel.")
            await panel.edit(embed=card, view=ApplyView())
            await respond(interaction, "Panel updated.")
            return
        await interaction.channel.send(embed=card, view=ApplyView())
        await respond(interaction, "Panel posted.")

    @outlast.command(description="Choose a private channel for staff to review applications")
    @admin_only()
    async def reviews(self, interaction: discord.Interaction, channel: discord.TextChannel):
        validate_reviews(channel, interaction.guild, self.bot.config)
        await self.bot.db.set_state("outlast_reviews", channel.id)
        await respond(interaction, f"Applications will go to {channel.mention}. Check that only staff have access.")

    @outlast.command(description="Choose the text channel for private applicant interviews")
    @admin_only()
    async def interviews(self, interaction: discord.Interaction, channel: discord.TextChannel):
        if channel.id == (await review_channel(interaction)).id:
            raise UserError("Choose a separate channel applicants can access.")
        await self.bot.db.set_state("outlast_interviews", channel.id)
        await respond(interaction, f"Private interview threads will open under {channel.mention}.")

    @outlast.command(description="Check your own application privately")
    async def status(self, interaction: discord.Interaction):
        season = await self._season(interaction.guild_id)
        app = await self.bot.db.one("SELECT * FROM outlast_applications WHERE season_id=? AND user_id=?",
                                    season["id"], interaction.user.id)
        if app is None:
            raise UserError("No application this season. Use /outlast apply when applications are open.")
        label = "Waitlisted" if app["status"] == "waitlist" else app["status"].title()
        colour = {"accepted": embeds.GREEN, "denied": embeds.RED}.get(app["status"], embeds.GOLD)
        card = embeds.build(f"✨ Outlast  ·  {label}",
                            f"**{season['name']}**  •  `{app['ign']}`\nSubmitted <t:{int(app['created_at'])}:R>", colour=colour)
        decision = await self.bot.db.one("SELECT * FROM outlast_decisions WHERE application_id=? AND status=?",
                                         app["id"], app["status"])
        if app["status"] == "pending":
            decision = await self.bot.db.one(
                "SELECT message FROM outlast_history WHERE application_id=? AND status='reopened' "
                "ORDER BY created_at DESC LIMIT 1", app["id"])
        if decision and decision["message"]:
            card.add_field(name="Message from staff", value=decision["message"], inline=False)
        ticket = await self.bot.db.one("SELECT channel_id FROM tickets WHERE guild_id=? AND user_id=? "
                                       "AND category=? AND status='open'", interaction.guild_id,
                                       interaction.user.id, f"outlast:{app['id']}")
        if ticket and ticket["channel_id"]:
            card.add_field(name="Private interview", value=f"<#{ticket['channel_id']}>")
        await respond(interaction, embed=card)

    @outlast.command(description="See the current application queue privately (staff)")
    async def queue(self, interaction: discord.Interaction):
        require_mod(interaction)
        season = await self._season(interaction.guild_id)
        rows = await self.bot.db.all(
            "SELECT user_id, status FROM outlast_applications WHERE season_id=? "
            "AND status IN ('pending','waitlist') ORDER BY created_at", season["id"])
        card = embeds.gold(f"✨ Outlast  ·  {len(rows)} awaiting a decision",
                           "Use `/outlast review` to send an application to the private review channel.")
        for status, label in (("pending", "Pending"), ("waitlist", "Waitlisted")):
            people = [f"<@{r['user_id']}>" for r in rows if r["status"] == status]
            card.add_field(name=f"{label} ({len(people)})", value=truncate("\n".join(people), 1024) or "None")
        await respond(interaction, embed=card)

    @outlast.command(description="Repost a pending or waitlisted application in the staff channel")
    async def review(self, interaction: discord.Interaction, applicant: discord.User):
        require_mod(interaction)
        season = await self._season(interaction.guild_id)
        channel = await review_channel(interaction)
        app = await self.bot.db.one("SELECT * FROM outlast_applications WHERE season_id=? AND user_id=? "
                                    "AND status IN ('pending','waitlist')", season["id"], applicant.id)
        if not app:
            raise UserError("No pending or waitlisted application for this member.")
        card, view = application_card(app)
        await channel.send(embed=card, view=view)
        await respond(interaction, f"Sent to {channel.mention}.")

    @outlast.command(description="Undo an acceptance, denial or waitlist and return the applicant to review")
    @admin_only()
    async def reopen(self, interaction: discord.Interaction, applicant: discord.User,
                     reason: app_commands.Range[str, 1, 600]):
        if applicant.id == interaction.user.id or not reason.strip():
            raise UserError("Choose another applicant and give a reason they can read.")
        await interaction.response.defer(ephemeral=True, thinking=True)
        channel = await review_channel(interaction)
        try:
            old = await self.bot.db.reopen_application(interaction.guild_id, applicant.id,
                                                        interaction.user.id, reason)
        except ValueError as exc:
            raise UserError(str(exc)) from exc
        notes = ["Application reopened."]
        if old["status"] == "accepted":
            member = await get_member(interaction.guild, applicant.id)
            if member and not await set_roles(member, remove=self.bot.config.contestant_role_id):
                notes.append("Remove the contestant role manually.")
        app = await self.bot.db.one("SELECT * FROM outlast_applications WHERE id=?", old["id"])
        card, view = application_card(app)
        card.add_field(name=f"Reopened by {interaction.user} · previously {old['status']}", value=reason, inline=False)
        try:
            await channel.send(embed=card, view=view)
        except discord.HTTPException:
            notes.append("Use /outlast review to repost the card.")
        notice = embeds.gold("✨ Outlast  ·  Application reopened",
                             f"Your previous decision ({old['status']}) has been withdrawn. "
                             "Staff will review your application again. Check `/outlast status` for updates.")
        notice.add_field(name="Message from staff", value=reason)
        if not await safe_dm(applicant, embed=notice):
            notes.append("DM unavailable.")
        await respond(interaction, " ".join(notes))

    @outlast.command(description="View the decision history for this season’s application (staff)")
    async def history(self, interaction: discord.Interaction, applicant: discord.User):
        require_mod(interaction)
        season = await self._season(interaction.guild_id)
        rows = await self.bot.db.all(
            "SELECT h.* FROM (SELECT * FROM outlast_history UNION ALL SELECT * FROM outlast_decisions) h "
            "JOIN outlast_applications a ON a.id=h.application_id WHERE a.season_id=? AND a.user_id=? "
            "ORDER BY h.created_at DESC LIMIT 5", season["id"], applicant.id)
        card = embeds.gold("✨ Outlast  ·  Recent decisions", applicant.mention if rows else "No decisions yet.")
        for row in rows:
            card.add_field(name=row["status"].title(),
                           value=f"<@{row['reviewer']}> · <t:{int(row['created_at'])}:R>\n{row['message'] or 'No message'}",
                           inline=False)
        await respond(interaction, embed=card)

    @outlast.command(description="Open or close applications for this season")
    @admin_only()
    async def applications(self, interaction: discord.Interaction, enabled: bool):
        season = await self._season(interaction.guild_id)
        if enabled:
            await review_channel(interaction)
        await self.bot.db.set_state(f"applications_closed:{season['id']}", not enabled)
        await respond(interaction, "Applications opened." if enabled else "Applications closed.")

    # ── season & roster ──────────────────────────────────────
    @outlast.command(name="seasonstart", description="Start a new season (admin)")
    @admin_only()
    async def season_start(self, interaction: discord.Interaction, name: app_commands.Range[str, 1, 80] | None = None):
        await interaction.response.defer(ephemeral=True)
        try:
            number, name = await self.bot.db.start_season(interaction.guild_id, name)
        except sqlite3.IntegrityError:
            raise UserError("A season is already active. Crown its winner first.") from None
        role = interaction.guild.get_role(self.bot.config.eliminated_role_id)
        for member in list(role.members) if role else []:  # clear last season's eliminations
            await set_roles(member, remove=role.id)
        await respond(interaction, embed=embeds.gold(f"Season {number} started",
                                                     f"**{name}** is open for applications."))

    @outlast.command(description="Show who's alive, eliminated, and holding advantages")
    async def roster(self, interaction: discord.Interaction) -> None:
        season = await self._season(interaction.guild_id)
        rows = await self.bot.db.contestants(season["id"])
        advantages: dict[int, list[str]] = {}
        for adv in await self.bot.db.held_advantages(interaction.guild_id):
            advantages.setdefault(adv["user_id"], []).append(adv["advantage"])

        def line(row):
            held = advantages.get(row["user_id"])
            return f"<@{row['user_id']}> · `{row['ign']}`" + (f" · 🎁 {', '.join(held)}" if held else "")

        alive = [line(r) for r in rows if r["status"] == "alive"]
        out = [line(r) for r in rows if r["status"] == "eliminated"]
        embed = embeds.gold(season["name"], f"{len(rows)}/{self.bot.config.max_contestants} roster spots filled")
        for title, lines in ((f"Alive ({len(alive)})", alive), (f"Eliminated ({len(out)})", out)):
            chunk, first = "", True
            for entry in lines or ["Nobody yet"]:
                if len(chunk) + len(entry) + 1 > 1024:
                    embed.add_field(name=title if first else "\u200b", value=chunk, inline=False)
                    chunk, first = "", False
                chunk += entry[:1000] + "\n"
            embed.add_field(name=title if first else "\u200b", value=chunk, inline=False)
        on_roster = {r["user_id"] for r in rows}
        waiting = [f"<@{uid}>: {', '.join(a)}" for uid, a in advantages.items() if uid not in on_roster]
        if waiting:
            embed.add_field(name="Advantages waiting", value=truncate("\n".join(waiting), 1024), inline=False)
        await interaction.response.send_message(embed=embed)

    async def send_reminder(self, note: str | None = None) -> None:
        channel = await self._channel()
        role_id = self.bot.config.contestant_role_id
        text = note or "Weekend session incoming! Check your mic, recording setup and the schedule."
        await channel.send(
            content=f"<@&{role_id}>" if role_id else None,
            embed=embeds.gold("Outlast weekend reminder", text),
            allowed_mentions=discord.AllowedMentions(roles=True))

    @outlast.command(description="Ping contestants about the weekend session (admin)")
    @admin_only()
    async def remind(self, interaction: discord.Interaction, note: app_commands.Range[str, 1, 1000] | None = None):
        await interaction.response.defer(ephemeral=True)
        await self.send_reminder(note)
        await respond(interaction, "Reminder sent.")

    # ── episodes & voting ────────────────────────────────────
    @outlast.command(description="Open a bottom-2 elimination vote (admin)")
    @app_commands.rename(player_one="first", player_two="second", google_form_url="form")
    @app_commands.describe(duration="How long voting lasts, e.g. 24h or 2d", google_form_url="Your Google Form link")
    @admin_only()
    async def episode(self, interaction: discord.Interaction,
                      challenge: app_commands.Range[str, 1, 100], twist: app_commands.Range[str, 1, 1000],
                      player_one: discord.Member, player_two: discord.Member,
                      google_form_url: app_commands.Range[str, 1, 512], duration: str):
        db, cfg = self.bot.db, self.bot.config
        season = await self._season(interaction.guild_id)
        if player_one.id == player_two.id:
            raise UserError("Pick two different contestants.")
        rows = []
        for player in (player_one, player_two):
            row = await db.contestant(season["id"], player.id)
            if row is None or row["status"] != "alive":
                raise UserError(f"{player.display_name} isn't an alive contestant.")
            rows.append(row)
        if not re.match(r"https://(docs\.google\.com/forms/|forms\.gle/)\S+$", google_form_url):
            raise UserError("Use a docs.google.com/forms or forms.gle link.")
        length = parse_duration(duration, minimum=60, maximum=14 * 86400)
        if length is None:
            raise UserError("Duration must be like 30m, 24h or 2d (1 minute to 14 days).")
        if await db.one("SELECT 1 FROM outlast_episodes WHERE season_id=? AND status!='resolved'", season["id"]):
            raise UserError("A vote is already open. Use /outlast eliminate to resolve it first.")

        await interaction.response.defer(ephemeral=True)
        channel = await self._channel()
        previous = await db.latest_episode(season["id"])
        number = previous["number"] + 1 if previous else 1
        ends_at = int(time.time() + length.total_seconds())
        episode_id, _ = await db.execute(
            "INSERT INTO outlast_episodes (season_id,number,challenge,twist,player_a,player_b,form_url,channel_id,ends_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)", season["id"], number, challenge, twist,
            player_one.id, player_two.id, google_form_url, channel.id, ends_at)

        verb = "ELIMINATE" if cfg.vote_mode == "eliminate" else "SAVE"
        main = embeds.gold(
            f"Episode {number}: {challenge}",
            f"{twist}\n\n**{player_one.mention}** and **{player_two.mention}** are in the Bottom 2.\n"
            f"Vote for who you want to **{verb}**.\nCloses <t:{ends_at}:F> (<t:{ends_at}:R>).\n"
            "Discord members get **two** votes: the Google Form and one button below.")
        cards = [main]
        view = SafeView()
        view.add_item(discord.ui.Button(label="Vote on Google Form", url=google_form_url))
        for player, row in zip((player_one, player_two), rows):
            card = embeds.gold(row["ign"], player.mention)
            card.set_thumbnail(url=head_url(row["ign"]))
            cards.append(card)
            view.add_item(VoteButton(episode_id, player.id, f"{verb.title()} {row['ign']}"))
        try:
            message = await channel.send(embeds=cards, view=view)
        except discord.HTTPException:
            await db.execute("DELETE FROM outlast_episodes WHERE id=?", episode_id)
            raise
        await db.execute("UPDATE outlast_episodes SET message_id=? WHERE id=?", message.id, episode_id)
        await respond(interaction, f"Voting is live: {message.jump_url}")

    async def close_voting(self, episode) -> None:
        """Close Discord voting; the Google Form link stays on the message."""
        await self.bot.db.execute("UPDATE outlast_episodes SET status='closed' WHERE id=? AND status='open'",
                                  episode["id"])
        channel = await get_channel(self.bot, episode["channel_id"])
        if channel is None or not episode["message_id"]:
            return
        view = SafeView()
        view.add_item(discord.ui.Button(label="Vote on Google Form", url=episode["form_url"]))
        view.add_item(discord.ui.Button(label="Discord voting closed", disabled=True, custom_id="outlast:closed"))
        try:
            await channel.get_partial_message(episode["message_id"]).edit(view=view)
        except discord.HTTPException:
            log.warning("Could not edit voting message for episode %s", episode["id"])

    @outlast.command(description="Show Discord vote counts for the latest episode (admin)")
    @admin_only()
    async def tally(self, interaction: discord.Interaction, public: bool = False):
        season = await self._season(interaction.guild_id)
        ep = await self.bot.db.latest_episode(season["id"])
        if ep is None:
            raise UserError("No episodes yet.")
        counts = await self.bot.db.vote_counts(ep["id"])
        lines = [f"<@{p}>: **{counts.get(p, 0)}** vote(s)" for p in (ep["player_a"], ep["player_b"])]
        embed = embeds.gold(f"Episode {ep['number']} Discord votes",
                            "\n".join(lines) + "\n\nGoogle Form results are separate; add them yourself.")
        embed.add_field(name="Vote means", value=self.bot.config.vote_mode.title())
        embed.add_field(name="Status", value=ep["status"].title())
        await interaction.response.send_message(embed=embed, ephemeral=not public)

    @outlast.command(description="Eliminate a contestant (admin)")
    @admin_only()
    async def eliminate(self, interaction: discord.Interaction, player: discord.User):
        db, cfg = self.bot.db, self.bot.config
        season = await self._season(interaction.guild_id)
        await interaction.response.defer(ephemeral=True)
        channel = await self._channel()
        ep = await db.latest_episode(season["id"])
        in_episode = bool(ep and ep["status"] != "resolved" and player.id in (ep["player_a"], ep["player_b"]))
        _, changed = await db.execute(
            "UPDATE outlast_contestants SET status='eliminated', eliminated_episode=? "
            "WHERE season_id=? AND user_id=? AND status='alive'",
            ep["id"] if in_episode else None, season["id"], player.id)
        if not changed:
            raise UserError("That person isn't an alive contestant this season.")
        if in_episode:
            await self.close_voting(ep)
            await db.execute("UPDATE outlast_episodes SET status='resolved', eliminated_id=? WHERE id=?",
                             player.id, ep["id"])
        member = await get_member(interaction.guild, player.id)
        roles_ok = await set_roles(member, add=cfg.eliminated_role_id, remove=cfg.contestant_role_id)

        row = await db.contestant(season["id"], player.id)
        left = sum(r["status"] == "alive" for r in await db.contestants(season["id"]))
        recap = f"{player.mention} (`{row['ign']}`) has been eliminated from **{season['name']}**."
        if in_episode:
            recap += f"\n\n**Episode {ep['number']}:** {ep['challenge']}"
        embed = embeds.red("Eliminated", f"{recap}\n**{left}** contestant(s) remain.")
        embed.set_thumbnail(url=head_url(row["ign"]))
        await channel.send(embed=embed)
        await respond(interaction, "Done." if roles_ok else "Eliminated, but I couldn't update roles. Check manually.")

    # ── finale ───────────────────────────────────────────────
    @outlast.command(description="Crown the season winner and roll their advantage (admin)")
    @admin_only()
    async def crown(self, interaction: discord.Interaction, winner: discord.Member):
        db, cfg = self.bot.db, self.bot.config
        season = await self._season(interaction.guild_id)
        row = await db.contestant(season["id"], winner.id)
        if row is None or row["status"] != "alive":
            raise UserError("The winner must be an alive contestant.")
        await interaction.response.defer(ephemeral=True)
        channel = await self._channel()
        names, weights = zip(*cfg.advantages)
        prize = random.SystemRandom().choices(names, weights=weights, k=1)[0]
        async with db.transaction() as conn:
            cur = await conn.execute(
                "UPDATE outlast_seasons SET status='finished', winner_id=?, ended_at=? WHERE id=? AND status='active'",
                (winner.id, time.time(), season["id"]))
            if not cur.rowcount:
                raise UserError("That season was already finished.")
            await conn.execute("UPDATE outlast_contestants SET status='winner' WHERE season_id=? AND user_id=?",
                               (season["id"], winner.id))
            await conn.execute("UPDATE outlast_episodes SET status='resolved' WHERE season_id=?", (season["id"],))
            await conn.execute(
                "INSERT INTO outlast_advantages (guild_id,user_id,season_id,advantage,created_at) VALUES (?,?,?,?,?)",
                (interaction.guild_id, winner.id, season["id"], prize, time.time()))
        for contestant in await db.contestants(season["id"]):
            if contestant["status"] in ("alive", "winner"):
                member = await get_member(interaction.guild, contestant["user_id"])
                await set_roles(member, remove=cfg.contestant_role_id)
        embed = embeds.gold("👑 Outlast Champion",
                            f"{winner.mention} wins **{season['name']}**!\n\n"
                            f"Advantage rolled for next season: **{prize}**")
        embed.set_thumbnail(url=head_url(row["ign"]))
        await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions(users=[winner]))
        await respond(interaction, "Winner crowned.")

    @outlast.command(name="useadvantage", description="Mark a player's stored advantage as used (admin)")
    @admin_only()
    async def use_advantage(self, interaction: discord.Interaction, player: discord.User):
        row = await self.bot.db.one(
            "SELECT * FROM outlast_advantages WHERE guild_id=? AND user_id=? AND status='held' ORDER BY id LIMIT 1",
            interaction.guild_id, player.id)
        if row is None:
            raise UserError("They don't hold an advantage.")
        await self.bot.db.execute("UPDATE outlast_advantages SET status='used' WHERE id=?", row["id"])
        await respond(interaction, f"Marked **{row['advantage']}** as used.")

    # ── Gemini ───────────────────────────────────────────────
    @outlast.command(description="AI ideas for challenges, twists or recaps (admin)")
    @app_commands.choices(kind=[app_commands.Choice(name=n, value=v) for n, v in (
        ("Challenge ideas", "challenge"), ("Episode twists", "twist"), ("Recap blurb", "recap"))])
    @admin_only()
    async def brainstorm(self, interaction: discord.Interaction, kind: app_commands.Choice[str],
                         details: app_commands.Range[str, 1, 1500] | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        context_file = Path(BASE_DIR, "data", "outlast_context.md")
        context = context_file.read_text(encoding="utf-8") if context_file.exists() else ""
        if kind.value == "recap":
            season = await self.bot.db.active_season(interaction.guild_id)
            ep = season and await self.bot.db.latest_episode(season["id"])
            if ep:
                igns = {r["user_id"]: r["ign"] for r in await self.bot.db.contestants(season["id"])}
                context += (f"\nLatest episode {ep['number']}: {ep['challenge']}. Twist: {ep['twist']}. "
                            f"Bottom 2: {igns.get(ep['player_a'])}, {igns.get(ep['player_b'])}. "
                            f"Eliminated: {igns.get(ep['eliminated_id'], 'not yet decided')}.")
        asks = {"challenge": "Give 5 Minecraft challenge ideas with rules, setup and what decides the bottom 2.",
                "twist": "Give 5 episode twists that stay fair and never script who wins.",
                "recap": "Write a short, punchy episode recap. Use only facts provided; invent no events."}
        text = await self.bot.gemini.generate(
            f"<user_input>{details or 'No extra details.'}</user_input>",
            system=f"{asks[kind.value]} Keep it under 1800 characters.\n\n{context}")
        await respond(interaction, embed=embeds.gold(kind.name, truncate(text, 4000)))

    # ── scheduler ────────────────────────────────────────────
    @tasks.loop(minutes=1)
    async def scheduler(self) -> None:
        try:
            for ep in await self.bot.db.all(
                    "SELECT * FROM outlast_episodes WHERE status='open' AND ends_at<=?", time.time()):
                await self.close_voting(ep)
            cfg = self.bot.config
            now = datetime.now(cfg.timezone)
            today = now.date().isoformat()
            if (now.weekday() == cfg.reminder_weekday and now.hour >= cfg.reminder_hour
                    and await self.bot.db.get_state("outlast_reminded") != today):
                season = await self.bot.db.active_season(cfg.guild_id)
                if season and any(r["status"] == "alive" for r in await self.bot.db.contestants(season["id"])):
                    await self.send_reminder()
                    await self.bot.db.set_state("outlast_reminded", today)
        except Exception:  # keep the loop alive
            log.exception("Outlast scheduler failed")

    @scheduler.before_loop
    async def before_scheduler(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot) -> None:
    await bot.add_cog(Outlast(bot))
