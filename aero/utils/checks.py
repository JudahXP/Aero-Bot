"""Permission helpers for commands and component callbacks."""
from __future__ import annotations

import discord
from discord import app_commands

from utils.ui import UserError


def _has_role(member: discord.Member, role_id: int) -> bool:
    return bool(role_id) and member.get_role(role_id) is not None


def is_admin(member, config) -> bool:
    return isinstance(member, discord.Member) and (
        member.guild_permissions.manage_guild or _has_role(member, config.admin_role_id)
    )


def is_mod(member, config) -> bool:
    return is_admin(member, config) or (
        isinstance(member, discord.Member)
        and (member.guild_permissions.moderate_members or _has_role(member, config.mod_role_id))
    )


def require_admin(interaction: discord.Interaction) -> None:
    if not is_admin(interaction.user, interaction.client.config):
        raise UserError("Only admins can do that.")


def require_mod(interaction: discord.Interaction) -> None:
    if not is_mod(interaction.user, interaction.client.config):
        raise UserError("Only moderators can do that.")


def admin_only():
    def predicate(interaction):
        require_admin(interaction)
        return True
    return app_commands.check(predicate)


def mod_only():
    def predicate(interaction):
        require_mod(interaction)
        return True
    return app_commands.check(predicate)


def perms_or_admin(**perms: bool):
    """has_permissions, but the configured admin role also passes."""
    def predicate(interaction):
        if is_admin(interaction.user, interaction.client.config):
            return True
        missing = [name for name in perms if not getattr(interaction.permissions, name)]
        if missing:
            raise app_commands.MissingPermissions(missing)
        return True
    return app_commands.check(predicate)


def ensure_outranks(actor: discord.Member, target: discord.Member) -> None:
    guild = actor.guild
    if target.id in (actor.id, guild.owner_id, guild.me.id):
        raise UserError("You can't use that on this member.")
    if actor.id != guild.owner_id and target.top_role >= actor.top_role:
        raise UserError("That member's top role is equal to or above yours.")
    if target.top_role >= guild.me.top_role:
        raise UserError("That member's top role is equal to or above mine.")
