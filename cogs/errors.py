"""Shared helpers for slash-command permission checks and errors."""

from __future__ import annotations

import discord
from discord import app_commands

import storage
from config import log

SETUP_REQUIRED_MSG = (
    "An admin needs to run **`/setup`** at least once before CadetHelper "
    "can be used in this server. Personal DM subscriptions still work via "
    "`/subscriptions` (also in a DM with the bot)."
)

INTERACTIONS_DISABLED_MSG = (
    "CadetHelper interactions are disabled for this server "
    "(`interactions_enabled` is off in the admin dashboard / guild JSON)."
)

# Slash commands that do not require guild setup (personal / always-available).
SETUP_BYPASS_COMMANDS = frozenset(
    {
        "setup",
        "subscriptions",
        "help",
        "ping",
        "link",
        "uptime",
        "uod show",
        "uod announce",
        "uod subscribe",
        "weather show",
        "weather subscribe",
        "bus eta",
        "bus map",
        "bus subscribe",
        "bus unsubscribe",
        "calendar",
    }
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


def _qualified_command_name(interaction: discord.Interaction) -> str | None:
    """Return the full slash path (e.g. ``uod subscribe``, ``help``)."""
    command = interaction.command
    if command is not None:
        return command.qualified_name

    data = interaction.data
    if not isinstance(data, dict):
        return None
    name = data.get("name")
    if not isinstance(name, str) or not name:
        return None

    # Walk nested options for subcommand / group+subcommand.
    options = data.get("options")
    parts = [name]
    while isinstance(options, list) and options:
        opt = options[0]
        if not isinstance(opt, dict):
            break
        opt_type = opt.get("type")
        opt_name = opt.get("name")
        # 1 = subcommand, 2 = subcommand group (discord.AppCommandOptionType)
        if opt_type in (1, 2) and isinstance(opt_name, str):
            parts.append(opt_name)
            options = opt.get("options")
            if opt_type == 1:
                break
            continue
        break
    return " ".join(parts)


async def _reply_gate_message(interaction: discord.Interaction, message: str) -> None:
    try:
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)
    except discord.HTTPException:
        log.warning("Failed to send guild gate reply", exc_info=True)


async def guild_interaction_gate(interaction: discord.Interaction) -> bool:
    """Tree-level gate: disabled guilds get a short reply; unset servers need ``/setup``.

    Component/modal interactions are allowed when setup is incomplete so the
    setup wizard itself can finish. Slash commands other than setup and
    personal subscription/utility commands are blocked until setup is completed.

    Important: returning ``False`` without acknowledging a slash command leaves
    Discord stuck on “Sending message…”. Always ack application commands first.
    """
    try:
        guild = interaction.guild
        if guild is None:
            return True

        is_slash = interaction.type is discord.InteractionType.application_command
        is_autocomplete = interaction.type is discord.InteractionType.autocomplete

        if not storage.is_interactions_enabled(guild.id):
            if is_slash:
                await _reply_gate_message(interaction, INTERACTIONS_DISABLED_MSG)
            return False

        if not is_slash and not is_autocomplete:
            return True

        qualified = _qualified_command_name(interaction)
        if qualified is not None and qualified in SETUP_BYPASS_COMMANDS:
            return True
        if _top_level_command_name(interaction) == "setup":
            return True

        if not storage.is_setup_completed(guild.id):
            if is_slash:
                await _reply_gate_message(interaction, SETUP_REQUIRED_MSG)
            return False

        return True
    except Exception:
        log.exception("guild_interaction_gate failed")
        if interaction.type is discord.InteractionType.application_command:
            await _reply_gate_message(
                interaction,
                "CadetHelper hit an internal error checking this server. Try again.",
            )
        return False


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
