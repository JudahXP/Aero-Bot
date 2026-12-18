"""Notification routing and private Outlast application tests."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord

from cogs.outlast import ApplicationButton, ApplicationModal, ApplyView, DecisionModal, Outlast, validate_reviews
from cogs.tiktok import TikTok
from cogs.onboarding import Onboarding
from cogs.roles import RoleView
from cogs.tickets import open_interview
from cogs.moderation import scam_link_reason
from cogs.youtube import YouTube
from utils.db import Database
from utils.ui import UserError


class AlertTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Database(str(Path(tmp.name, "test.db")))
        await self.db.connect()
        self.addAsyncCleanup(self.db.close)
        self.guild = Mock(id=1)
        self.channels = {}
        for cid in (2, 3, 4, 5):
            channel = Mock(spec=discord.TextChannel, id=cid, guild=self.guild, overwrites={})
            channel.permissions_for.side_effect = lambda member: SimpleNamespace(
                view_channel=member == self.guild.me, send_messages=True, embed_links=True)
            channel.send = AsyncMock()
            self.channels[cid] = channel
        cfg = SimpleNamespace(guild_id=1, uploads_role_id=20, streams_role_id=30, tiktok_role_id=40,
                              uploads_channel_id=2, streams_channel_id=3, tiktok_channel_id=4,
                              tiktok_username="test", youtube_channel_id="test",
                              youtube_api_key="fake", live_check_enabled=True, outlast_apps_channel_id=5,
                              admin_role_id=80, mod_role_id=90)
        self.bot = SimpleNamespace(config=cfg, db=self.db, get_channel=self.channels.get)

    async def test_youtube(self):
        yt = YouTube(self.bot)
        videos = [{"id": "a", "title": "stream", "author": "A"}]
        yt.fetch_videos = AsyncMock(return_value=videos)
        yt.live_status = AsyncMock(return_value={"a": "upcoming"})
        await yt.check()
        self.channels[3].send.assert_not_awaited()
        videos.append({"id": "b", "title": "upload", "author": "A"})
        yt.live_status.return_value = {"a": "live", "b": "none"}
        await yt.check()
        await yt.check()
        for cid in (2, 3):
            send = self.channels[cid].send
            send.assert_awaited_once()
            self.assertEqual(send.call_args.kwargs["content"], f"<@&{cid * 10}>")
            self.assertEqual(send.call_args.kwargs["allowed_mentions"].to_dict()["roles"], [cid * 10])

    async def test_tiktok(self):
        tt = TikTok(self.bot)
        tt.client = AsyncMock()
        tt.client.fetch_is_live.side_effect = [True, True, False, True, False, False, True]
        for _ in range(7):
            await tt.check_live()
        send = self.channels[4].send
        self.assertEqual(send.await_count, 2)
        self.assertEqual(send.call_args.kwargs["content"], "<@&40>")

    async def test_review_privacy(self):
        channel = self.channels[5]
        cfg = self.bot.config
        with self.assertRaises(UserError):
            validate_reviews(channel, self.guild, cfg, 5)
        role = Mock(spec=discord.Role, id=12, tags=None, permissions=discord.Permissions.none())
        channel.overwrites = {role: discord.PermissionOverwrite(view_channel=True)}
        with self.assertRaises(UserError):
            validate_reviews(channel, self.guild, cfg)
        role.id = cfg.mod_role_id
        validate_reviews(channel, self.guild, cfg)
        channel.permissions_for.side_effect = None
        channel.permissions_for.return_value = discord.Permissions.all()
        with self.assertRaises(UserError):
            validate_reviews(channel, self.guild, cfg)

    async def test_application(self):
        self.assertEqual(str(ApplyView().children[0].emoji), "✨")
        await self.db.start_season(1, None)
        modal = ApplicationModal(1)
        self.assertEqual(len(modal.children), 5)
        for row in modal.to_dict()["components"]:
            self.assertLessEqual(len(row["components"][0]["label"]), 45)
        for field, value in zip(modal.children, ("Player", "EST", "Sunday", "Mic", "Yes, 1080p60")):
            field._value = value
        interaction = SimpleNamespace(client=self.bot, guild_id=1, guild=self.guild, channel_id=2,
                                      response=SimpleNamespace(defer=AsyncMock(), is_done=lambda: True),
                                      followup=AsyncMock(), user=AsyncMock(id=42))
        await modal.on_submit(interaction)
        self.channels[2].send.assert_not_awaited()
        self.channels[5].send.assert_awaited_once()
        interaction.user.send.assert_awaited_once()
        self.assertTrue(interaction.followup.send.call_args.kwargs["ephemeral"])
        moderator = Mock(spec=discord.Member, id=21)
        moderator.guild_permissions = discord.Permissions(moderate_members=True)
        self.bot.get_user = Mock(return_value=interaction.user)
        self.bot.config.max_contestants = 16
        self.bot.config.contestant_role_id = self.bot.config.eliminated_role_id = 0
        self.guild.get_member.return_value = interaction.user
        review = SimpleNamespace(client=self.bot, guild=self.guild, guild_id=1, channel_id=5, user=moderator,
                                 response=SimpleNamespace(send_modal=AsyncMock(), defer=AsyncMock(), is_done=lambda: True), followup=AsyncMock(),
                                 message=SimpleNamespace(edit=AsyncMock(), embeds=[self.channels[5].send.call_args.kwargs["embed"]]))
        for action, label in (("waitlist", "Waitlisted"), ("accept", "Accepted")):
            await ApplicationButton(action, 1).callback(review)
            decision = review.response.send_modal.call_args.args[0]
            decision.feedback._value = f"{label} because test"
            await decision.on_submit(review)
            self.assertIn(label, interaction.user.send.call_args.kwargs["embed"].title)
        self.assertIn("1080p60", review.message.edit.call_args.kwargs["embed"].fields[-2].value)
        decision = await self.db.one("SELECT * FROM outlast_decisions WHERE status='accepted'")
        self.assertEqual(decision["message"], "Accepted because test")
        self.assertFalse(await self.db.review_application(1, 22, "denied", "late"))
        self.assertIsNone(review.message.edit.call_args.kwargs["view"])
        await self.db.set_state("applications_closed:1", True)
        with self.assertRaises(UserError):
            await modal.on_submit(interaction)

    async def test_interview_is_private_and_reused(self):
        await self.db.set_state("outlast_interviews", 2)
        parent = self.channels[2]
        parent.permissions_for.side_effect = None
        parent.permissions_for.return_value = discord.Permissions.all()
        thread = AsyncMock(id=67, archived=False, jump_url="https://discord.com/channels/1/67")
        parent.create_thread = AsyncMock(return_value=thread)
        applicant = AsyncMock(id=43)
        review = SimpleNamespace(client=self.bot, channel_id=5, guild_id=1, guild=self.guild, user=Mock(id=21))
        await open_interview(review, {"id": 7}, applicant, "Which days work?")
        self.assertEqual(parent.create_thread.call_args.kwargs["type"], discord.ChannelType.private_thread)
        self.assertFalse(parent.create_thread.call_args.kwargs["invitable"])
        self.assertEqual([c.args[0] for c in thread.add_user.await_args_list], [review.user, applicant])
        controls = thread.send.call_args.kwargs["view"].children
        self.assertEqual([c.custom_id for c in controls], ["tickets:close"])
        parent.send.assert_not_awaited()
        self.guild.fetch_channel = AsyncMock(return_value=thread)
        await open_interview(review, {"id": 7}, applicant, "Would Sunday work?")
        parent.create_thread.assert_awaited_once()
        self.assertEqual(thread.send.await_count, 2)

    async def test_interview_requires_parent_access(self):
        await self.db.set_state("outlast_interviews", 2)
        review = SimpleNamespace(client=self.bot, guild_id=1, guild=self.guild, channel_id=5, user=Mock(id=21))
        with self.assertRaises(UserError):
            await open_interview(review, {"id": 9}, Mock(id=7), "Hello")
        self.assertIsNone(await self.db.one("SELECT * FROM tickets"))

    async def test_welcome_once(self):
        self.bot.config.welcome_channel_id = 2
        self.guild.member_count = 45
        member = Mock(guild=self.guild, bot=False, pending=True, mention="<@45>", id=45)
        await Onboarding(self.bot).on_member_join(member)
        sent = self.channels[2].send.call_args.kwargs
        self.assertEqual(sent["content"], "<@45>")
        self.assertNotIn("<@45>", str(sent["embed"].to_dict()))
        self.assertEqual(sent["allowed_mentions"].users, [member])

    async def test_roles_reject_staff_access(self):
        cfg = self.bot.config
        cfg.contestant_role_id, cfg.eliminated_role_id = 7, 8
        role = Mock(id=cfg.uploads_role_id, permissions=discord.Permissions(administrator=True))
        self.guild.get_role.return_value = role
        member = AsyncMock(roles=[])
        interaction = SimpleNamespace(guild_id=1, guild=self.guild, client=self.bot, user=member)
        with self.assertRaises(UserError):
            await RoleView().children[0].callback(interaction)
        member.add_roles.assert_not_awaited()

    async def test_warning_scope_and_audit(self):
        warning = await self.db.add_warning(1, 2, 3, "spam")
        self.assertFalse(await self.db.revoke_warning(2, 2, warning, 3, "wrong guild"))
        self.assertFalse(await self.db.revoke_warning(1, 4, warning, 3, "wrong member"))
        self.assertTrue(await self.db.revoke_warning(1, 2, warning, 3, "appeal accepted"))
        self.assertFalse(await self.db.revoke_warning(1, 2, warning, 4, "duplicate"))
        self.assertFalse(await self.db.get_warnings(1, 2))
        self.assertEqual((await self.db.one("SELECT * FROM warnings"))["reason"], "spam")
        self.assertEqual((await self.db.one("SELECT * FROM warning_revocations"))["reason"], "appeal accepted")
        self.assertTrue(scam_link_reason("https://bad\u200bhost.example", {"badhost.example"}))

    async def test_denial_with_blocked_dms_and_self_review(self):
        await self.db.start_season(1, None)
        await self.db.execute(
            "INSERT INTO outlast_applications (season_id,user_id,ign,timezone,availability,recording,created_at)"
            " VALUES (1,42,'Player','EST','Sat','1080p',1)")
        moderator = Mock(spec=discord.Member, id=42)
        moderator.guild_permissions = discord.Permissions(moderate_members=True)
        review = SimpleNamespace(client=self.bot, guild=self.guild, guild_id=1, channel_id=5, user=moderator,
                                 response=SimpleNamespace(defer=AsyncMock(), is_done=lambda: True), followup=AsyncMock())
        modal = DecisionModal("deny", 1, AsyncMock())
        modal.feedback._value = "We need Sunday availability this season."
        with self.assertRaises(UserError):
            await modal.on_submit(review)
        moderator.id = 21
        self.bot.get_user = Mock(return_value=Mock(id=42))
        with patch("cogs.outlast.safe_dm", new=AsyncMock(return_value=False)):
            await modal.on_submit(review)
        self.assertIn("DM unavailable", review.followup.send.call_args.args[0])
        review.user = Mock(id=42)
        await Outlast.status.callback(Outlast(self.bot), review)
        reply = review.followup.send.call_args.kwargs
        self.assertTrue(reply["ephemeral"])
        self.assertEqual(reply["embed"].fields[0].value, modal.feedback.value)
        self.assertIn("Denied", reply["embed"].title)
