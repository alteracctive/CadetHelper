"""Auto-dismiss guild ephemeral (“Only you can see this”) messages after idle time.

DM messages are left alone. Any interaction with an ephemeral panel resets the timer.
"""

from __future__ import annotations

import asyncio
from typing import Any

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


async def arm_interaction_ephemeral(interaction: discord.Interaction) -> None:
    """Fetch the interaction's original response and arm idle dismiss."""
    if interaction.guild is None:
        return
    try:
        message = await interaction.original_response()
    except (discord.HTTPException, discord.ClientException):
        return
    # Caller only arms after ephemeral=True sends; don't require the flag bit.
    schedule_ephemeral_dismiss(message, require_ephemeral_flag=False)


def install_ephemeral_idle_dismiss(bot: discord.Client) -> None:
    """Patch interaction response/followup sends and refresh timers on activity."""
    global _installed
    if _installed:
        return
    _installed = True

    original_send_message = discord.InteractionResponse.send_message
    original_defer = discord.InteractionResponse.defer
    original_webhook_send = discord.Webhook.send

    async def send_message(
        self: discord.InteractionResponse,
        *args: Any,
        ephemeral: bool = False,
        **kwargs: Any,
    ) -> Any:
        result = await original_send_message(
            self, *args, ephemeral=ephemeral, **kwargs
        )
        if ephemeral and self._parent.guild is not None:
            asyncio.create_task(
                arm_interaction_ephemeral(self._parent),
                name="arm-ephemeral-send",
            )
        return result

    async def defer(
        self: discord.InteractionResponse,
        *,
        ephemeral: bool = False,
        thinking: bool = False,
    ) -> Any:
        result = await original_defer(self, ephemeral=ephemeral, thinking=thinking)
        if ephemeral and self._parent.guild is not None:
            asyncio.create_task(
                arm_interaction_ephemeral(self._parent),
                name="arm-ephemeral-defer",
            )
        return result

    async def webhook_send(
        self: discord.Webhook,
        *args: Any,
        ephemeral: bool = False,
        **kwargs: Any,
    ) -> Any:
        result = await original_webhook_send(
            self, *args, ephemeral=ephemeral, **kwargs
        )
        if ephemeral and isinstance(result, discord.Message):
            schedule_ephemeral_dismiss(result, require_ephemeral_flag=False)
        return result

    discord.InteractionResponse.send_message = send_message  # type: ignore[method-assign]
    discord.InteractionResponse.defer = defer  # type: ignore[method-assign]
    discord.Webhook.send = webhook_send  # type: ignore[method-assign]

    @bot.listen("on_interaction")
    async def _refresh_ephemeral_idle(interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            return
        if interaction.type is discord.InteractionType.component:
            message = interaction.message
            if message is not None and _is_ephemeral(message):
                schedule_ephemeral_dismiss(message)
        elif interaction.type is discord.InteractionType.modal_submit:
            # Modal flows usually edit the originating ephemeral panel.
            asyncio.create_task(
                arm_interaction_ephemeral(interaction),
                name="arm-ephemeral-modal",
            )

    log.info(
        "Guild ephemeral idle dismiss installed (%ss)",
        EPHEMERAL_IDLE_SECONDS,
    )
