"""Shared interaction plumbing: error handling and safe view/modal base classes."""
from __future__ import annotations

import functools
import logging

import discord
from discord import app_commands

from utils import embeds
from utils.gemini import GeminiError

log = logging.getLogger("aero.ui")


class UserError(app_commands.AppCommandError):
    """An expected failure whose message is safe to show to the user."""


async def respond(interaction: discord.Interaction, content: str | None = None, **kwargs) -> None:
    """Send an ephemeral reply whether or not the interaction was already acknowledged."""
    kwargs.setdefault("ephemeral", True)
    if interaction.response.is_done():
        await interaction.followup.send(content, **kwargs)
    else:
        await interaction.response.send_message(content, **kwargs)


async def handle_error(interaction: discord.Interaction, error: Exception) -> None:
    original = getattr(error, "original", error)
    if isinstance(original, (UserError, GeminiError)):
        message = str(original)
    elif isinstance(error, app_commands.CommandOnCooldown):
        message = f"Slow down. Try again in {error.retry_after:.0f}s."
    elif isinstance(error, app_commands.MissingPermissions):
        message = f"You need: {', '.join(error.missing_permissions)}."
    elif isinstance(error, app_commands.BotMissingPermissions):
        message = f"I'm missing permissions: {', '.join(error.missing_permissions)}."
    elif isinstance(original, discord.Forbidden):
        message = "Discord blocked that. Check my permissions and that my role is above the target role."
    elif isinstance(error, app_commands.TransformerError):
        message = "I couldn't read one of those options. Is that person still in the server?"
    elif isinstance(error, app_commands.CheckFailure):
        message = "You can't use this command here."
    else:
        log.error("Unhandled interaction error", exc_info=original)
        message = "Something went wrong. The error has been logged."
    try:
        # A public "thinking..." placeholder would make the error public, so remove it first.
        if interaction.response.type is discord.InteractionResponseType.deferred_channel_message:
            await interaction.delete_original_response()
    except discord.HTTPException:
        pass
    try:
        await respond(interaction, embed=embeds.red("Can't do that", message))
    except discord.HTTPException:
        log.warning("Could not deliver error message: %s", message)


def guarded(callback):
    """Route DynamicItem callback errors to the global handler."""
    @functools.wraps(callback)
    async def wrapper(self, interaction: discord.Interaction):
        try:
            await callback(self, interaction)
        except Exception as exc:  # noqa: BLE001
            await handle_error(interaction, exc)
    return wrapper


class SafeView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)

    async def on_error(self, interaction, error, item) -> None:
        await handle_error(interaction, error)


class SafeModal(discord.ui.Modal):
    async def on_error(self, interaction, error) -> None:
        await handle_error(interaction, error)
