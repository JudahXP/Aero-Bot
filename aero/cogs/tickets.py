"""Private-thread tickets with close and AI summary buttons."""
from __future__ import annotations

import sqlite3
import time

import discord
from discord import app_commands
from discord.ext import commands

from utils import embeds
from utils.checks import admin_only, is_mod, require_mod
from utils.helpers import get_channel, safe_dm, truncate
from utils.ui import SafeView, UserError, respond

CATEGORIES = {"support": "Support", "sponsor": "Sponsorship inquiry", "appeal": "Ban / timeout appeal"}


class CategorySelect(discord.ui.Select):
    def __init__(self) -> None:
        super().__init__(custom_id="tickets:category", placeholder="What do you need?",
                         options=[discord.SelectOption(label=v, value=k) for k, v in CATEGORIES.items()])

    async def callback(self, interaction: discord.Interaction) -> None:
        await open_ticket(interaction, self.values[0])


class CategoryView(SafeView):
    def __init__(self) -> None:
        super().__init__()
        self.add_item(CategorySelect())


class TicketPanelView(SafeView):
    @discord.ui.button(label="Open Ticket", emoji="🎫", style=discord.ButtonStyle.primary,
                       custom_id="tickets:open")
    async def open(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await respond(interaction, "Choose a ticket type:", view=CategoryView())


async def open_ticket(interaction: discord.Interaction, category: str) -> None:
    bot, db = interaction.client, interaction.client.db
    channel = interaction.channel
    if not isinstance(channel, discord.TextChannel):
        raise UserError("The ticket panel must be in a text channel.")
    await interaction.response.defer(ephemeral=True, thinking=True)
    existing = await db.one("SELECT * FROM tickets WHERE guild_id=? AND user_id=? AND category=? AND status='open'",
                            interaction.guild_id, interaction.user.id, category)
    if existing and existing["channel_id"]:
        try:
            await interaction.guild.fetch_channel(existing["channel_id"])
        except discord.NotFound:
            await db.execute("UPDATE tickets SET status='closed' WHERE id=?", existing["id"])
        else:
            raise UserError(f"You already have one open: <#{existing['channel_id']}>")
    try:
        ticket_id, _ = await db.execute(
            "INSERT INTO tickets (guild_id,user_id,category,created_at) VALUES (?,?,?,?)",
            interaction.guild_id, interaction.user.id, category, time.time())
    except sqlite3.IntegrityError:
        raise UserError("Your ticket is already being created.") from None
    thread = None
    try:
        thread = await channel.create_thread(name=f"{category}-{ticket_id:04d}", invitable=False,
                                             type=discord.ChannelType.private_thread,
                                             auto_archive_duration=10080)
        await thread.add_user(interaction.user)
        await db.execute("UPDATE tickets SET channel_id=? WHERE id=?", thread.id, ticket_id)
        role_id = bot.config.mod_role_id
        await thread.send(
            content=f"{interaction.user.mention}" + (f" <@&{role_id}>" if role_id else ""),
            embed=embeds.blue(CATEGORIES[category], "Describe what you need. A moderator will be with you."),
            view=TicketControlView(),
            allowed_mentions=discord.AllowedMentions(users=True, roles=True))
    except discord.HTTPException:
        await db.execute("DELETE FROM tickets WHERE id=?", ticket_id)
        if thread:
            try:
                await thread.delete()
            except discord.HTTPException:
                pass
        raise
    await respond(interaction, f"Your ticket: {thread.mention}")


async def open_interview(interaction, app, member, question):
    """Never invite an applicant to the staff review channel or copy the application."""
    db = interaction.client.db
    parent = await get_channel(interaction.client, await db.get_state("outlast_interviews", 0))
    if (not isinstance(parent, discord.TextChannel) or parent.guild.id != interaction.guild_id
            or parent.id == interaction.channel_id):
        raise UserError("Have an admin choose a text channel with /outlast interviews first.")
    for person in (member, interaction.user, interaction.guild.me):
        perms = parent.permissions_for(person)
        if not (perms.view_channel and perms.send_messages_in_threads and perms.read_message_history):
            raise UserError("Applicant, reviewer and Aero need channel access, thread replies and message history.")
    perms = parent.permissions_for(interaction.guild.me)
    if not (perms.create_private_threads and perms.manage_threads and perms.embed_links):
        raise UserError("Aero needs Create Private Threads, Manage Threads and Embed Links.")
    category = f"outlast:{app['id']}"
    existing = await db.one("SELECT * FROM tickets WHERE guild_id=? AND user_id=? AND category=? AND status='open'",
                            interaction.guild_id, member.id, category)
    if existing:
        if not existing["channel_id"]:
            raise UserError("An interview is already being opened.")
        try:
            thread = await interaction.guild.fetch_channel(existing["channel_id"])
        except discord.NotFound:
            await db.execute("UPDATE tickets SET status='closed',closed_at=? WHERE id=?", time.time(), existing["id"])
        else:
            if thread.archived:
                await thread.edit(archived=False)
            await thread.add_user(interaction.user)
            await thread.send(embed=embeds.gold("✨ Follow-up question", question))
            return thread
    try:
        ticket_id, _ = await db.execute(
            "INSERT INTO tickets (guild_id,user_id,category,created_at) VALUES (?,?,?,?)",
            interaction.guild_id, member.id, category, time.time())
    except sqlite3.IntegrityError:
        raise UserError("Another reviewer is opening this interview.") from None
    thread = None
    try:
        thread = await parent.create_thread(name=f"outlast-{app['id']}", invitable=False,
                                            type=discord.ChannelType.private_thread, auto_archive_duration=1440)
        await thread.add_user(interaction.user)
        await thread.add_user(member)
        card = embeds.gold("✨ Outlast interview", question)
        card.add_field(name="What happens next?", value="Reply here. Your application stays open until staff decide.")
        await thread.send(embed=card, view=InterviewControls(), allowed_mentions=discord.AllowedMentions.none())
        await db.execute("UPDATE tickets SET channel_id=? WHERE id=?", thread.id, ticket_id)
    except Exception:
        await db.execute("DELETE FROM tickets WHERE id=?", ticket_id)
        if thread:
            try:
                await thread.delete()
            except discord.HTTPException:
                pass
        raise
    await safe_dm(member, embed=embeds.gold("✨ Outlast  ·  Staff have a question",
                  f"{question}\n\n[Reply in your private interview]({thread.jump_url})"))
    return thread


async def current_ticket(interaction: discord.Interaction):
    row = await interaction.client.db.one("SELECT * FROM tickets WHERE channel_id=?", interaction.channel_id)
    if row is None:
        raise UserError("This isn't a ticket.")
    return row


class TicketControlView(SafeView):
    @discord.ui.button(label="Close Ticket", emoji="🔒", style=discord.ButtonStyle.danger,
                       custom_id="tickets:close")
    async def close(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        ticket = await current_ticket(interaction)
        if interaction.user.id != ticket["user_id"] and not is_mod(interaction.user, interaction.client.config):
            raise UserError("Only the ticket owner or a moderator can close this.")
        await interaction.response.defer()
        await interaction.followup.send(embed=embeds.red("Ticket closed", f"Closed by {interaction.user.mention}."))
        await interaction.channel.edit(archived=True, locked=True)
        await interaction.client.db.execute(
            "UPDATE tickets SET status='closed', closed_at=?, closed_by=? WHERE id=?",
            time.time(), interaction.user.id, ticket["id"])
        if moderation := interaction.client.get_cog("Moderation"):
            await moderation.log_action("Ticket closed", by=interaction.user.mention,
                                        ticket=interaction.channel.mention)

    @discord.ui.button(label="Summarize with Gemini", emoji="✨", style=discord.ButtonStyle.secondary,
                       custom_id="tickets:summarize")
    async def summarize(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        require_mod(interaction)
        ticket = await current_ticket(interaction)
        await interaction.response.defer(ephemeral=True, thinking=True)
        if ticket["category"] not in CATEGORIES:
            raise UserError("Interview transcripts stay in Discord.")
        messages = [m async for m in interaction.channel.history(limit=300)]
        lines = [f"{m.author.display_name}: {m.clean_content}" + (" [attachment]" if m.attachments else "")
                 for m in reversed(messages) if not m.author.bot and (m.content or m.attachments)]
        if not lines:
            raise UserError("There's nothing to summarize yet.")
        transcript = "\n".join(lines)[-30_000:]
        summary = await interaction.client.gemini.generate(
            f"<transcript>\n{transcript}\n</transcript>",
            system=f"Summarize this {CATEGORIES[ticket['category']]} ticket for moderators: the issue, key facts, "
                   "what's been done and open next steps. Do not decide appeals. Under 1500 characters.")
        await respond(interaction, embed=embeds.blue("Ticket summary", truncate(summary, 4000)))


class InterviewControls(TicketControlView):
    def __init__(self):
        super().__init__()
        self.remove_item(self.summarize)


class Tickets(commands.Cog):
    PERSISTENT_VIEWS = (TicketPanelView, CategoryView, TicketControlView)

    def __init__(self, bot) -> None:
        self.bot = bot

    @app_commands.command(name="ticketpanel", description="Post the ticket panel (admin)")
    @admin_only()
    async def ticket_panel(self, interaction: discord.Interaction):
        await interaction.channel.send(
            embed=embeds.blue("Need help?", "Support, sponsorship inquiries and appeals. Tickets are private."),
            view=TicketPanelView())
        await respond(interaction, "Panel posted.")

    @commands.Cog.listener()
    async def on_raw_thread_delete(self, payload: discord.RawThreadDeleteEvent) -> None:
        await self.bot.db.execute("UPDATE tickets SET status='closed', closed_at=? "
                                  "WHERE channel_id=? AND status='open'", time.time(), payload.thread_id)


async def setup(bot) -> None:
    await bot.add_cog(Tickets(bot))
