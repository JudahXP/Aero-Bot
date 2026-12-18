"""Offline checks: every cog loads, commands serialise, views are persistent, core DB rules hold.

Run from the project root:  python tests/smoke_test.py
"""
import asyncio
import dataclasses
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("DISCORD_TOKEN", "test")
os.environ.setdefault("GUILD_ID", "1")

import discord  # noqa: E402

from bot import EXTENSIONS, AeroBot  # noqa: E402
from cogs.guide import sections  # noqa: E402
from cogs.giveaways import weighted_sample  # noqa: E402
from cogs.leveling import level_from_xp  # noqa: E402
from cogs.moderation import scam_link_reason  # noqa: E402
from config import load_config  # noqa: E402
from utils.helpers import parse_duration  # noqa: E402


async def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        config = dataclasses.replace(load_config(), database_path=str(Path(tmp, "t.db")),
                                     youtube_channel_id="", gemini_api_key="")
        bot = AeroBot(config)
        bot.wait_until_ready = asyncio.Event().wait  # never logs in: park background loops
        await bot.db.connect()
        try:
            for extension in EXTENSIONS:
                await bot.load_extension(extension)
            bot.register_persistent_components()
            assert bot.persistent_views, "no persistent views"
            assert all(v.is_persistent() for v in bot.persistent_views)

            payload = [c.to_dict(bot.tree) for c in bot.tree.get_commands()]
            def check_names(items):
                for item in items:
                    assert "_" not in item["name"], item
                    check_names(item.get("options", []))

            check_names(payload)
            names = {c["name"] for c in payload}
            expected = {"outlast", "faq", "faqadd", "faqremove", "ask", "gemini", "rank", "leaderboard",
                        "roles", "timeout", "kick", "ban", "warn", "warnings", "purge", "lockdown", "embed",
                        "giveaway", "ticketpanel", "giveawayreroll", "poll"}
            assert expected <= names, expected - names

            assert {"help", "tickets", "scan"} <= names
            guide = sections(bot.tree)
            assert len([c for group in guide.values() for c in group]) == len(
                [c for c in bot.tree.walk_commands() if isinstance(c, discord.app_commands.Command)])
            assert all(len(group) <= 25 for group in guide.values())
            assert "outlast reopen" in {c.qualified_name for c in guide["Outlast applications"]}
            db = bot.db
            await db.start_season(1, None)
            season = await db.active_season(1)
            app_ids = []
            for uid in (10, 11, 12):
                app_id, _ = await db.execute(
                    "INSERT INTO outlast_applications (season_id,user_id,ign,timezone,availability,recording,"
                    "created_at) VALUES (?,?,?,?,?,?,?)", season["id"], uid, f"p{uid}xx", "UTC", "a", "b", 0)
                app_ids.append(app_id)
            assert (await db.accept_application(app_ids[0], 1, 2))[0]
            assert (await db.accept_application(app_ids[0], 1, 2))[0] is None  # no double accept
            assert (await db.accept_application(app_ids[1], 1, 2))[0]
            assert (await db.accept_application(app_ids[2], 1, 2))[0] is None  # roster cap

            episode, _ = await db.execute(
                "INSERT INTO outlast_episodes (season_id,number,challenge,twist,player_a,player_b,form_url,"
                "channel_id,ends_at) VALUES (?,1,'c','t',10,11,'u',1,?)", season["id"], time.time() + 60)
            assert await db.cast_vote(episode, 99, 10) == "ok"
            assert await db.cast_vote(episode, 99, 11) == "duplicate"
            assert await db.cast_vote(episode, 98, 12) == "closed"  # not in the bottom 2
            assert await db.vote_counts(episode) == {10: 1}

            assert await db.add_xp(1, 5, 20) == (0, 20)
            assert await db.add_xp(1, 5, 20) is None  # cooldown
        finally:
            for extension in list(bot.extensions):
                await bot.unload_extension(extension)
            await bot.db.close()

    assert parse_duration("2h30m").total_seconds() == 9000
    assert parse_duration("soon") is None
    assert level_from_xp(100) == (1, 0)
    assert scam_link_reason("free nitro http://dlscord-gift.com/x", set())
    assert scam_link_reason("claim your airdrop https://example.xyz", set())
    assert scam_link_reason("https://discord.gift/abc https://youtu.be/x", set()) is None
    assert len(set(weighted_sample({1: 1, 2: 5, 3: 2}, 2))) == 2
    print(f"OK: {len(EXTENSIONS)} cogs, {len(names)} top-level commands, discord.py {discord.__version__}")


if __name__ == "__main__":
    asyncio.run(main())
