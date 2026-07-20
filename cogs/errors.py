"""Shared helpers for slash-command permission errors."""

from __future__ import annotations

import discord
from discord import app_commands

from config import log


async def send_manage_guild_error(
    interaction: discord.Interaction,
    error: app_commands.AppCommandError,
    command_label: str,
) -> None:
    if isinstance(error, app_commands.MissingPermissions):
        msg = f"You need **Manage Server** permission to run `/{command_label}`."
    else:
        log.exception("Error in /%s", command_label)
        msg = f"Something went wrong running `/{command_label}`."

    if interaction.response.is_done():
        await interaction.followup.send(msg, ephemeral=True)
    else:
        await interaction.response.send_message(msg, ephemeral=True)
