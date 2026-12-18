"""Offline tests for staff tools and state changes across restarts."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import discord

from cogs.faq_ai import FAQAndAI
from cogs.leveling import xp_to_next
from cogs.outlast import application_card
from cogs.polls import KEY, Polls
from cogs.scans import Scans, scan_intent
from cogs.tickets import sync_tickets
from utils.db import Database
from utils.ui import UserError


class Controls(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Database(str(Path(tmp.name, "db")))
        await self.db.connect()
        self.addAsyncCleanup(self.db.close)
        self.guild = Mock(id=1)
        self.member = Mock(spec=discord.Member, id=4, bot=False, guild=self.guild)
        self.member.guild_permissions = discord.Permissions(moderate_members=True)
        self.bot = NS(db=self.db, user=Mock(id=10), config=NS(guild_id=1, admin_role_id=0,
                      mod_role_id=0, bot_commands_channel_id=2, ai_cooldown=30))
        self.interaction = NS(user=self.member, response=NS(defer=AsyncMock(), is_done=lambda: True),
                              followup=AsyncMock())

    async def application(self):
        await self.db.start_season(1, "S1")
        await self.db.execute("INSERT INTO outlast_applications(season_id,user_id,ign,timezone,availability,"
                              "recording,created_at) VALUES(1,5,'Test','EST','Sat','Yes',0)")
        row = await self.db.one("SELECT * FROM outlast_applications")
        _, view = application_card(row)
        self.assertEqual(view.children[0].action, "interview")

    async def test_reverse_decisions(self):
        db = self.db
        await self.application()
        await db.accept_application(1, 4, 1, "First")
        await db.reopen_application(1, 5, 4, "Reassess")
        self.assertEqual(await db.contestants(1), [])
        self.assertTrue(await db.review_application(1, 4, "denied", "Second"))
        await db.reopen_application(1, 5, 4, "Appeal")
        self.assertTrue((await db.accept_application(1, 4, 1, "Third"))[0])
        self.assertEqual(len(await db.all("SELECT * FROM outlast_history")), 4)
        self.assertEqual((await db.one("SELECT message FROM outlast_decisions"))["message"], "Third")

    async def test_unresolved_vote_blocks_reopen(self):
        await self.application()
        await self.db.accept_application(1, 4, 1)
        await self.db.execute("INSERT INTO outlast_episodes(season_id,number,challenge,twist,player_a,player_b,"
                              "form_url,channel_id,ends_at) VALUES(1,1,'a','b',5,6,'url',1,100)")
        with self.assertRaises(ValueError):
            await self.db.reopen_application(1, 5, 4, "Recheck")
        self.assertEqual(len(await self.db.contestants(1)), 1)

    async def test_ticket_reset(self):
        sql = "INSERT INTO tickets(guild_id,user_id,channel_id,category,created_at) VALUES(1,5,?,'support',1)"
        await self.db.execute(sql, 49)
        thread = Mock(spec=discord.Thread, guild=self.guild, archived=False, locked=False)
        thread.is_private.return_value = True
        self.guild.fetch_channel = AsyncMock(return_value=thread)
        self.assertEqual(await sync_tickets(self.db, self.guild, 4), (0, 0))
        thread.edit.assert_not_awaited()
        self.assertEqual(await sync_tickets(self.db, self.guild, 4, reset=True), (1, 0))
        self.assertTrue(thread.edit.call_args.kwargs["archived"])
        self.assertTrue(thread.edit.call_args.kwargs["locked"])
        new_id, _ = await self.db.execute(sql, 50)
        self.assertEqual(new_id - await self.db.get_state("ticket_offset"), 1)
        self.assertEqual(len(await self.db.all("SELECT * FROM tickets")), 2)
        thread.is_private.return_value = False
        self.assertEqual(await sync_tickets(self.db, self.guild, 4, reset=True), (0, 1))
        self.assertEqual(await self.db.get_state("ticket_offset"), 1)

    async def test_end_poll(self):
        channel = Mock(guild=self.guild)
        channel.permissions_for.return_value = discord.Permissions.all()
        self.bot.get_channel = Mock(return_value=channel)
        link = "https://discord.com/channels/1/2/3"
        await self.db.set_state(KEY, {"link": link, "enabled": True, "next": 50})
        msg = Mock(author=self.bot.user, jump_url=link, end_poll=AsyncMock())
        msg.poll.is_finalised.return_value = False
        channel.fetch_message = AsyncMock(return_value=msg)
        cog = Polls(self.bot)
        await cog.end.callback(cog, self.interaction, pause=True)
        msg.end_poll.assert_awaited_once()
        self.assertEqual(await self.db.get_state(KEY), {"link": link, "enabled": False, "next": 50})
        msg.author = Mock(id=11)
        with self.assertRaises(UserError):
            await cog.fetch_poll(self.member)

    async def test_scan_privacy(self):
        self.assertEqual(scan_intent("can you go through the server for swears (example)"), "swears")
        async def history(limit):
            yield NS(author=NS(bot=False), content="shit private text", jump_url="https://discord.com/link")
        channel = Mock(guild=self.guild, history=history, mention="#public")
        channel.permissions_for.return_value = discord.Permissions.all()
        hidden = Mock(guild=self.guild)
        hidden.permissions_for.return_value = discord.Permissions.none()
        self.guild.text_channels = [channel, hidden]
        self.bot.get_cog = lambda _: NS(blocklist=set())
        scans = Scans(self.bot)
        report = await scans.report(self.member, "both")
        self.assertIn("discord.com/link", report.description)
        self.assertNotIn("private text", report.description)
        hidden.history.assert_not_called()
        self.member.guild_permissions = discord.Permissions.none()
        with self.assertRaisesRegex(UserError, "Only moderators"):
            await scans.report(self.member, "both")

    async def test_conversation(self):
        self.bot.gemini = NS(generate=AsyncMock(return_value="reply"))
        scans = NS(report=AsyncMock(return_value=discord.Embed(title="private")))
        self.bot.get_cog = lambda _: scans
        cog = FAQAndAI(self.bot)
        cog.remember(4, 42, "first prompt", "answer")
        self.member.send = AsyncMock()
        msg = NS(author=self.member, guild=self.guild, channel=NS(id=2), content="unrelated chat",
                 reference=None, reply=AsyncMock(return_value=NS(id=43)))
        await cog.on_message(msg)
        self.bot.gemini.generate.assert_not_awaited()
        msg.content = "go through the server for swears"
        await cog.on_message(msg)
        self.member.send.assert_awaited_once()
        self.bot.gemini.generate.assert_not_awaited()
        msg.reference, msg.content = NS(message_id=42), "what else?"
        await cog.on_message(msg)
        self.assertIn("first prompt", self.bot.gemini.generate.call_args.args[0])

    def test_progressive_levels(self):
        self.assertEqual([xp_to_next(i) for i in range(3)], [100, 155, 220])
        self.assertTrue(all(xp_to_next(i) < xp_to_next(i+1) for i in range(100)))
