"""Channel resolution, permission checks, and UOD/weather message delivery."""

from __future__ import annotations

import discord

import storage
from client import bot
from config import log
from uod import build_uod_embed
from weather import build_weather_embed


async def resolve_text_channel(channel_id: int) -> discord.TextChannel | None:
    channel = bot.get_channel(channel_id)
    if channel is None:
        try:
            channel = await bot.fetch_channel(channel_id)
        except discord.HTTPException:
            return None
    if isinstance(channel, discord.TextChannel):
        return channel
    return None


def bot_can_post(guild: discord.Guild, channel: discord.TextChannel) -> bool:
    me = guild.me
    if me is None:
        return False
    perms = channel.permissions_for(me)
    return bool(perms.send_messages and perms.embed_links)


def set_alert_channel(
    guild: discord.Guild,
    channel: discord.abc.GuildChannel,
    user: discord.abc.User | discord.Member,
) -> tuple[bool, str]:
    """Validate permissions, persist channel, return (ok, message)."""
    if not isinstance(channel, discord.TextChannel):
        return False, "Please choose a **text** channel."

    if not bot_can_post(guild, channel):
        return (
            False,
            f"I need **Send Messages** and **Embed Links** in {channel.mention}. "
            "Please fix my permissions and try again.",
        )

    storage.set_guild_channel(guild.id, channel.id)
    log.info(
        "Guild %s configured channel %s by %s",
        guild.id,
        channel.id,
        user,
    )
    return (
        True,
        f"UOD alerts for **{guild.name}** will be posted in {channel.mention}.",
    )


def set_weather_alert_channel(
    guild: discord.Guild,
    channel: discord.abc.GuildChannel,
    user: discord.abc.User | discord.Member,
) -> tuple[bool, str]:
    """Validate permissions, persist weather override channel, return (ok, message)."""
    if not isinstance(channel, discord.TextChannel):
        return False, "Please choose a **text** channel."

    if not bot_can_post(guild, channel):
        return (
            False,
            f"I need **Send Messages** and **Embed Links** in {channel.mention}. "
            "Please fix my permissions and try again.",
        )

    storage.set_weather_channel(guild.id, channel.id)
    log.info(
        "Guild %s configured weather channel %s by %s",
        guild.id,
        channel.id,
        user,
    )
    return (
        True,
        f"Weather alerts for **{guild.name}** will be posted in {channel.mention} "
        "(overrides the UOD channel). Change it again in `/setup` or with "
        "`/weather channel`.",
    )


async def send_uod_to_channel(
    channel_id: int,
    title: str,
    src: str,
    *,
    retrieved_at: str | None = None,
    heading: str = "🪖 Uniform of the Day Update",
) -> bool:
    """Post a UOD embed to one channel. Returns True on success."""
    channel = await resolve_text_channel(channel_id)
    if channel is None:
        return False
    embed = build_uod_embed(
        title,
        src,
        heading=heading,
        retrieved_at=retrieved_at,
    )
    try:
        await channel.send(embed=embed)
        return True
    except discord.HTTPException:
        log.exception("Failed to send UOD to channel %s", channel_id)
        return False


async def broadcast_uod(
    title: str,
    src: str,
    *,
    retrieved_at: str | None = None,
) -> int:
    """Post UOD embed to every configured guild channel. Returns success count."""
    sent = 0
    for guild_id, channel_id in storage.iter_alert_channels():
        ok = await send_uod_to_channel(
            channel_id,
            title,
            src,
            retrieved_at=retrieved_at,
        )
        if ok:
            sent += 1
        else:
            log.warning(
                "Configured channel %s for guild %s is unreachable or send failed",
                channel_id,
                guild_id,
            )
    return sent


async def send_weather_to_channel(
    channel_id: int,
    kinds: list[str],
    summary: str,
    *,
    retrieved_at: str | None = None,
    flag: dict | None = None,
    temp_high: int | None = None,
    temp_low: int | None = None,
) -> bool:
    """Post a weather alert embed to one channel. Returns True on success."""
    channel = await resolve_text_channel(channel_id)
    if channel is None:
        return False
    embed = build_weather_embed(
        kinds,
        summary,
        retrieved_at=retrieved_at,
        flag=flag,
        temp_high=temp_high,
        temp_low=temp_low,
    )
    try:
        await channel.send(embed=embed)
        return True
    except discord.HTTPException:
        log.exception("Failed to send weather alert to channel %s", channel_id)
        return False


async def broadcast_weather(
    kinds: list[str],
    summary: str,
    *,
    retrieved_at: str | None = None,
    flag: dict | None = None,
    temp_high: int | None = None,
    temp_low: int | None = None,
) -> int:
    """Post weather alert to every weather-enabled guild channel. Returns success count."""
    sent = 0
    for guild_id, channel_id in storage.iter_weather_targets():
        ok = await send_weather_to_channel(
            channel_id,
            kinds,
            summary,
            retrieved_at=retrieved_at,
            flag=flag,
            temp_high=temp_high,
            temp_low=temp_low,
        )
        if ok:
            sent += 1
        else:
            log.warning(
                "Weather channel %s for guild %s is unreachable or send failed",
                channel_id,
                guild_id,
            )
    return sent
