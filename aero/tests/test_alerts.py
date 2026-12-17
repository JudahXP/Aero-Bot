"""Notification routing and private Outlast application tests."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord

from cogs.outlast import ApplicationButton, ApplicationModal, ApplyView, validate_reviews
from cogs.tiktok import TikTok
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
                              tiktok_username="test", tiktok_access_token="", youtube_channel_id="test",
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
        tt.fetch_videos = AsyncMock(return_value=[{"id": "old", "create_time": 1}])
        await tt.check_videos()
        tt.fetch_videos.return_value.insert(0, {"id": "new", "create_time": 2,
                                               "share_url": "https://www.tiktok.com/@test/video/2"})
        await tt.check_videos()
        await tt.check_videos()
        self.assertEqual(send.await_count, 3)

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
        for field, value in zip(modal.children, ("Player", "EST", "Sunday", "Mic")):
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
        review = SimpleNamespace(client=self.bot, guild=self.guild, channel_id=5, user=moderator,
                                 response=SimpleNamespace(defer=AsyncMock()), edit_original_response=AsyncMock(),
                                 message=SimpleNamespace(embeds=[self.channels[5].send.call_args.kwargs["embed"]]))
        for action, label in (("waitlist", "Waitlisted"), ("accept", "Accepted")):
            await ApplicationButton(action, 1).callback(review)
            self.assertIn(label, interaction.user.send.call_args.kwargs["embed"].title)
        self.assertIsNone(review.edit_original_response.call_args.kwargs["view"])
        await self.db.set_state("applications_closed:1", True)
        with self.assertRaises(UserError):
            await modal.on_submit(interaction)
