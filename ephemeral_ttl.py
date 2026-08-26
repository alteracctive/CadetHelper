"""Auto-dismiss guild ephemeral (“Only you can see this”) messages after idle time.

DM messages are left alone. Component/modal activity on an ephemeral panel
resets the timer.

Does **not** monkeypatch ``InteractionResponse`` / ``Webhook`` — those patches
broke slash acks on discord.py 2.5+ (stuck on “Sending message…”).
"""

from __future__ import annotations

import asyncio

import discord

from config import log

EPHEMERAL_IDLE_SECONDS = 5 * 60

_tasks: dict[int, asyncio.Task[None]] = {}
_installed = False


def _channel_guild(message: discord.Message) -> discord.Guild | None:
    guild = message.guild
    if guild is not None:
        return guild
    channel = message.channel
    return getattr(channel, "guild", None)


def _is_ephemeral(message: discord.Message) -> bool:
    flags = getattr(message, "flags", None)
    if flags is None:
        return False
    return bool(getattr(flags, "ephemeral", False))


def cancel_ephemeral_dismiss(message_id: int) -> None:
    task = _tasks.pop(message_id, None)
    if task is not None and not task.done():
        task.cancel()


def schedule_ephemeral_dismiss(
    message: discord.Message | None,
    *,
    require_ephemeral_flag: bool = True,
) -> None:
    """Start/reset a 5-minute idle dismiss for a guild ephemeral message."""
    if message is None or _channel_guild(message) is None:
        return
    if require_ephemeral_flag and not _is_ephemeral(message):
        return

    cancel_ephemeral_dismiss(message.id)

    async def _job() -> None:
        try:
            await asyncio.sleep(EPHEMERAL_IDLE_SECONDS)
            try:
                await message.delete()
            except (discord.NotFound, discord.HTTPException):
                log.debug(
                    "Ephemeral idle dismiss failed for message %s",
                    message.id,
                    exc_info=True,
                )
        except asyncio.CancelledError:
            return
        finally:
            current = _tasks.get(message.id)
            if current is asyncio.current_task():
                _tasks.pop(message.id, None)

    _tasks[message.id] = asyncio.create_task(
        _job(),
        name=f"ephemeral-ttl-{message.id}",
    )


async def dismiss_interaction_message(interaction: discord.Interaction) -> None:
    """Ack a Close/Cancel click and delete the panel for that user.

    Ephemeral messages must be deleted via the interaction webhook (not the
    bot token), so this uses ``followup.delete_message``.
    """
    message = interaction.message
    if message is not None:
        cancel_ephemeral_dismiss(message.id)
    try:
        if not interaction.response.is_done():
            await interaction.response.defer()
        if message is not None:
            await interaction.followup.delete_message(message.id)
        else:
            await interaction.delete_original_response()
    except discord.NotFound:
        return
    except discord.HTTPException:
        log.debug("Failed to dismiss interaction message", exc_info=True)


async def arm_interaction_ephemeral(interaction: discord.Interaction) -> None:
    """Fetch the interaction's original response and arm idle dismiss if ephemeral."""
    if interaction.guild is None:
        return
    try:
        message = await interaction.original_response()
    except (discord.HTTPException, discord.ClientException):
        return
    schedule_ephemeral_dismiss(message, require_ephemeral_flag=True)


def install_ephemeral_idle_dismiss(bot: discord.Client) -> None:
    """Refresh ephemeral idle timers from component/modal activity."""
    global _installed
    if _installed:
        return
    _installed = True

    @bot.listen("on_interaction")
    async def _refresh_ephemeral_idle(interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            return
        if interaction.type is discord.InteractionType.component:
            message = interaction.message
            if message is not None and _is_ephemeral(message):
                schedule_ephemeral_dismiss(message)
        elif interaction.type is discord.InteractionType.modal_submit:
            asyncio.create_task(
                arm_interaction_ephemeral(interaction),
                name="arm-ephemeral-modal",
            )

    log.info(
        "Guild ephemeral idle dismiss installed (%ss, no response monkeypatch)",
        EPHEMERAL_IDLE_SECONDS,
    )
