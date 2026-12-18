"""Aero: entrypoint."""
from __future__ import annotations

import logging
import sys

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

from config import Config, ConfigError, load_config
from utils import embeds
from utils.db import Database
from utils.gemini import GeminiService
from utils.ui import handle_error

log = logging.getLogger("aero")

EXTENSIONS = tuple(
    f"cogs.{name}"
    for name in ("youtube", "outlast", "faq_ai", "leveling", "roles", "moderation",
                 "embeds", "tickets", "giveaways", "onboarding", "stats", "polls", "tiktok", "scans", "guide")
)


class AeroBot(commands.Bot):
    def __init__(self, config: Config) -> None:
        intents = discord.Intents.default()
        intents.guilds = True
        intents.members = True
        intents.message_content = True
        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=intents,
            help_command=None,
            # Nothing pings unless a send call explicitly allows it.
            allowed_mentions=discord.AllowedMentions.none(),
            allowed_contexts=app_commands.AppCommandContext(guild=True),
            allowed_installs=app_commands.AppInstallationType(guild=True),
        )
        self.config = config
        self.db = Database(config.database_path)
        self.gemini = GeminiService(config.gemini_api_key, config.gemini_model)
        self.session: aiohttp.ClientSession | None = None

    async def on_message(self, message: discord.Message) -> None:
        pass  # no prefix commands; cog listeners still receive messages

    async def setup_hook(self) -> None:
        await self.db.connect()
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20))
        embeds.set_brand(self.config.server_name, self.config.footer_icon_url)

        for extension in EXTENSIONS:
            await self.load_extension(extension)
        self.register_persistent_components()
        self.tree.on_error = handle_error

        guild = discord.Object(id=self.config.guild_id)
        self.tree.copy_global_to(guild=guild)
        synced = await self.tree.sync(guild=guild)
        log.info("Synced %d slash commands", len(synced))

    def register_persistent_components(self) -> None:
        """Re-attach every button and select so they keep working after restarts."""
        for cog in self.cogs.values():
            for view_factory in getattr(cog, "PERSISTENT_VIEWS", ()):
                self.add_view(view_factory())
            self.add_dynamic_items(*getattr(cog, "DYNAMIC_ITEMS", ()))

    async def on_ready(self) -> None:
        guild = self.get_guild(self.config.guild_id)
        if guild is None:
            log.error("Bot is not in the server given by GUILD_ID")
        elif not self.config.footer_icon_url and guild.icon:
            embeds.set_brand(self.config.server_name, guild.icon.url)
        log.info("Logged in as %s", self.user)

    async def close(self) -> None:
        await super().close()
        if self.session:
            await self.session.close()
        await self.db.close()


def main() -> None:
    discord.utils.setup_logging(level=logging.INFO)
    try:
        config = load_config()
    except ConfigError as exc:
        sys.exit(f"Configuration error: {exc}")
    for label, value in (("GEMINI_API_KEY", config.gemini_api_key),
                         ("YOUTUBE_CHANNEL_ID", config.youtube_channel_id),
                         ("MOD_LOGS_CHANNEL_ID", config.mod_logs_channel_id)):
        if not value:
            log.warning("%s is not set; related features are disabled", label)
    AeroBot(config).run(config.discord_token, log_handler=None)


if __name__ == "__main__":
    main()
