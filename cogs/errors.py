"""Shared helpers for slash-command permission checks and errors."""

from __future__ import annotations

import discord
from discord import app_commands

import storage
from config import log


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
