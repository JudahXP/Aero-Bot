"""Offline regression tests using SQLite and simulated Discord channels."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord

from cogs.faq_ai import review_embed
from cogs.polls import BACKUPS, KEY, Polls, choose
from utils.db import Database
from utils.gemini import GeminiService, PollIdea


class UpgradeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Database(str(Path(tmp.name, "test.db")))
        await self.db.connect()
        self.addAsyncCleanup(self.db.close)
        self.channel = Mock(spec=discord.TextChannel, id=4)
        self.channel.guild.id = 1
        self.channel.send = AsyncMock(return_value=SimpleNamespace(jump_url="https://discord.com/test"))
        self.bot = SimpleNamespace(db=self.db, config=SimpleNamespace(guild_id=1, polls_role_id=77),
                                   get_channel=lambda _: self.channel, gemini=GeminiService("", "test"))
        await self.db.set_state(KEY, {"enabled": True, "channel": 4})

    async def test_restart_and_cadence(self):
        with patch("cogs.polls.time.time", return_value=1000) as now:
            await Polls(self.bot).tick()
            poll = self.channel.send.call_args.kwargs["poll"]
            self.assertEqual(poll.duration.total_seconds(), 24 * 3600)
            self.assertEqual(self.channel.send.call_args.kwargs["content"], "<@&77>")
            self.assertIn(poll.question, BACKUPS)
            now.return_value += 24 * 3600 - 1
            await Polls(self.bot).tick()
            self.channel.send.assert_awaited_once()
            now.return_value += 1
            await Polls(self.bot).tick()
            self.assertEqual(self.channel.send.await_count, 2)
            self.assertNotEqual(self.channel.send.call_args.kwargs["poll"].question, poll.question)

    async def test_pause_and_retry(self):
        self.channel.permissions_for.return_value.send_polls = False
        await Polls(self.bot).tick()
        state = await self.db.get_state(KEY)
        self.assertIn("retry", state)
        self.channel.permissions_for.return_value.send_polls = True
        await Polls(self.bot).tick()
        await self.db.set_state(KEY, {"enabled": False, "channel": 4})
        await Polls(self.bot).tick()
        self.channel.send.assert_not_awaited()

    async def test_generated_poll(self):
        idea = PollIdea(question="Pick a map?", choices=["City", "Forest", "Lake"])
        self.bot.gemini.poll = AsyncMock(return_value=idea)
        await Polls(self.bot).tick()
        poll = self.channel.send.call_args.kwargs["poll"]
        self.assertEqual(poll.question, idea.question)
        self.assertEqual([a.text for a in poll.answers], idea.choices)
        self.assertIn(choose(idea, [idea.question]).question, BACKUPS)
        for bad in [["Yes", "yes"], ["@everyone", "Other"], ["a" * 60, "B"]]:
            self.assertIn(choose(PollIdea(question="Test?", choices=bad), []).question, BACKUPS)

    async def test_review(self):
        rid, _ = await self.db.execute(
            "INSERT INTO qna_reviews(user_id,question,normalized,created_at) VALUES(1,'Why?','why',0)")
        answer = "x" * 2000
        self.assertTrue(await self.db.upsert_faq("Why?", "why", answer, 2, review_id=rid))
        self.assertFalse(await self.db.upsert_faq("Why?", "why", "Oops", 3, review_id=rid))
        self.assertEqual((await self.db.find_faq("why"))["answer"], answer)
        mod = SimpleNamespace(mention="<@2>")
        card = review_embed("Why?", 1, moderator=mod, answer=answer)
        self.assertIn("answered", card.title)
        self.assertIn(answer, card.description)
        self.assertIn("dismissed", review_embed("Why?", 1, moderator=mod).title)

    async def test_migrate_schedule_once(self):
        await self.db.set_state(KEY, {"next": 3 * 86400, "enabled": False, "channel": 4})
        for _ in range(2):
            cog = Polls(self.bot)
            with patch.object(cog.scheduler, "start"):
                await cog.cog_load()
            state = await self.db.get_state(KEY)
            self.assertEqual(state["next"], 86400)
            self.assertFalse(state["enabled"])

    async def test_queue_only_consumed_on_success(self):
        idea = {"question": "Pick a day?", "choices": ["Friday", "Saturday"]}
        await self.db.set_state("next_poll", idea)
        self.channel.permissions_for.return_value.send_polls = False
        await Polls(self.bot).tick()
        self.assertEqual(await self.db.get_state("next_poll"), idea)
        self.channel.permissions_for.return_value.send_polls = True
        await self.db.set_state(KEY, {"channel": 4, "enabled": True})
        await Polls(self.bot).tick()
        self.assertIsNone(await self.db.get_state("next_poll"))
        self.assertEqual(self.channel.send.call_args.kwargs["poll"].question, idea["question"])
