"""Shared helpers for slash-command permission checks and errors."""

from __future__ import annotations

import discord
from discord import app_commands

import storage
from config import log

SETUP_REQUIRED_MSG = (
    "An admin needs to run **`/setup`** at least once before CadetHelper "
    "can be used in this server."
)


class BotManagerCheckFailure(app_commands.CheckFailure):
    """Raised when the user is neither Manage Server nor a bot admin."""


def member_has_manage_guild(interaction: discord.Interaction) -> bool:
    user = interaction.user
    if isinstance(user, discord.Member):
        return bool(user.guild_permissions.manage_guild)
    return False


def can_configure_bot(interaction: discord.Interaction) -> bool:
    """True if Manage Server or listed as a bot admin for this guild."""
    if interaction.guild is None:
        return False
    if member_has_manage_guild(interaction):
        return True
    return storage.is_bot_admin(interaction.guild.id, interaction.user.id)


def bot_manager_check():
    """Allow Manage Server or per-guild bot admins."""

    async def predicate(interaction: discord.Interaction) -> bool:
        if can_configure_bot(interaction):
            return True
        raise BotManagerCheckFailure(
            "You need Manage Server or Bot Admin to run this command."
        )

    return app_commands.check(predicate)


def _top_level_command_name(interaction: discord.Interaction) -> str | None:
    """Return the root slash-command name (e.g. ``setup``, ``uod``)."""
    data = interaction.data
    if isinstance(data, dict):
        name = data.get("name")
        if isinstance(name, str) and name:
            return name
    command = interaction.command
    if command is not None:
        qualified = command.qualified_name
        return qualified.split(" ", 1)[0]
    return None


async def _reply_gate_message(interaction: discord.Interaction, message: str) -> None:
    try:
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)
    except discord.HTTPException:
        log.debug("Failed to send guild gate reply", exc_info=True)


async def guild_interaction_gate(interaction: discord.Interaction) -> bool:
    """Tree-level gate: disabled guilds stay silent; unset servers need ``/setup``.

    Component/modal interactions are allowed when setup is incomplete so the
    setup wizard itself can finish. Slash commands other than ``/setup`` are
    blocked until setup is completed.
    """
    guild = interaction.guild
    if guild is None:
        return True

    if not storage.is_interactions_enabled(guild.id):
        # Developer kill-switch: do not acknowledge (no reply / no posts).
        return False

    is_slash = interaction.type in (
        discord.InteractionType.application_command,
        discord.InteractionType.autocomplete,
    )
    if not is_slash:
        return True

    if _top_level_command_name(interaction) == "setup":
        return True

    if not storage.is_setup_completed(guild.id):
        await _reply_gate_message(interaction, SETUP_REQUIRED_MSG)
        return False

    return True


async def send_manage_guild_error(
    interaction: discord.Interaction,
    error: app_commands.AppCommandError,
    command_label: str,
) -> None:
    if isinstance(error, (BotManagerCheckFailure, app_commands.MissingPermissions)):
        msg = (
            f"You need **Manage Server** or **Bot Admin** permission "
            f"to run `/{command_label}`."
        )
    else:
        log.exception("Error in /%s", command_label)
        msg = f"Something went wrong running `/{command_label}`."

    if interaction.response.is_done():
        await interaction.followup.send(msg, ephemeral=True)
    else:
        await interaction.response.send_message(msg, ephemeral=True)
