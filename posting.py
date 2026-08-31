"""Channel resolution, permission checks, and UOD/weather message delivery."""

from __future__ import annotations

from datetime import datetime
from io import BytesIO

import discord

import storage
from bus import BusDeparture, build_bus_eta_embed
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


async def resolve_user(user_id: int) -> discord.User | None:
    user = bot.get_user(user_id)
    if user is not None:
        return user
    try:
        return await bot.fetch_user(user_id)
    except discord.HTTPException:
        return None


async def can_dm_user(user: discord.abc.User) -> bool:
    """Return True if the bot can send a DM to ``user``.

    Probes with a disposable message that is deleted immediately so the
    user's inbox is not left with a confirmation note.
    """
    try:
        msg = await user.send("\u200b")
    except discord.Forbidden:
        return False
    except discord.HTTPException:
        log.exception("Failed DM probe to user %s", user.id)
        return False
    try:
        await msg.delete()
    except discord.HTTPException:
        pass
    return True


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
    """Validate permissions, persist default auto channel, return (ok, message)."""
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
        "Guild %s configured default channel %s by %s",
        guild.id,
        channel.id,
        user,
    )
    return (
        True,
        f"Default auto messages for **{guild.name}** will be posted in "
        f"{channel.mention}. UOD and weather use this unless you set an override.",
    )


def set_uod_alert_channel(
    guild: discord.Guild,
    channel: discord.abc.GuildChannel,
    user: discord.abc.User | discord.Member,
) -> tuple[bool, str]:
    """Validate permissions, persist UOD override channel, return (ok, message)."""
    if not isinstance(channel, discord.TextChannel):
        return False, "Please choose a **text** channel."

    if not bot_can_post(guild, channel):
        return (
            False,
            f"I need **Send Messages** and **Embed Links** in {channel.mention}. "
            "Please fix my permissions and try again.",
        )

    storage.set_uod_channel(guild.id, channel.id)
    log.info(
        "Guild %s configured UOD channel %s by %s",
        guild.id,
        channel.id,
        user,
    )
    return (
        True,
        f"UOD alerts for **{guild.name}** will be posted in {channel.mention} "
        "(overrides the default channel). Clear it in `/setup` to use the default.",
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
        "(overrides the default channel). Change it again in `/setup` or with "
        "`/weather channel`.",
    )


async def send_uod_to_channel(
    channel_id: int,
    title: str,
    src: str,
    *,
    retrieved_at: str | None = None,
    heading: str = "🪖 Uniform of the Day Update",
    guild_id: int | None = None,
    source: str = "user",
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
        from metrics import record

        record(
            "uod_channel",
            source="automated" if source == "automated" else "user",
            guild_id=guild_id,
        )
        return True
    except discord.HTTPException:
        log.exception("Failed to send UOD to channel %s", channel_id)
        return False


async def send_uod_to_user(
    user_id: int,
    title: str,
    src: str,
    *,
    retrieved_at: str | None = None,
    heading: str = "🪖 Uniform of the Day Update",
    source: str = "user",
) -> bool:
    """DM a UOD embed to one user. Returns True on success."""
    if storage.is_dm_blocked(user_id):
        log.info("UOD DM skipped (blocked) for user %s", user_id)
        return False
    user = await resolve_user(user_id)
    if user is None:
        return False
    embed = build_uod_embed(
        title,
        src,
        heading=heading,
        retrieved_at=retrieved_at,
    )
    try:
        await user.send(embed=embed)
        from metrics import record

        record(
            "uod_dm",
            source="automated" if source == "automated" else "user",
            user_id=user_id,
        )
        return True
    except discord.Forbidden:
        log.warning(
            "Cannot DM UOD to user %s (DMs closed); unsubscribing",
            user_id,
        )
        storage.set_uod_subscriber(user_id, False)
        return False
    except discord.HTTPException:
        log.exception("Failed to DM UOD to user %s", user_id)
        return False


async def broadcast_uod(
    title: str,
    src: str,
    *,
    retrieved_at: str | None = None,
    respect_sleeptime: bool = False,
    dm_subscribers: bool | None = None,
    exclude_guild_id: int | None = None,
) -> int:
    """Post UOD embed to every configured guild channel. Returns success count.

    When ``respect_sleeptime`` is True (automatic change alerts), guilds currently
    in a sleeptime window or outside ``daily_days`` are skipped. User-triggered
    broadcasts pass False.

    When ``dm_subscribers`` is None, DMs are sent only if ``src`` differs from the
    first UOD of the operational day (7 AM CT). Pass True/False to override.

    When ``exclude_guild_id`` is set, that guild is skipped (e.g. already posted
    to an override channel by ``/uod_forced``).
    """
    sent = 0
    for guild_id, channel_id in storage.iter_alert_channels():
        if exclude_guild_id is not None and guild_id == exclude_guild_id:
            continue
        if respect_sleeptime and storage.is_in_sleeptime(guild_id):
            log.info(
                "UOD change alert skipped (sleeptime) for guild %s",
                guild_id,
            )
            continue
        if respect_sleeptime and not storage.is_uod_change_day_allowed(guild_id):
            log.info(
                "UOD change alert skipped (daily days) for guild %s",
                guild_id,
            )
            continue
        ok = await send_uod_to_channel(
            channel_id,
            title,
            src,
            retrieved_at=retrieved_at,
            guild_id=guild_id,
            source="automated" if respect_sleeptime else "user",
        )
        if ok:
            sent += 1
        else:
            log.warning(
                "Configured channel %s for guild %s is unreachable or send failed",
                channel_id,
                guild_id,
            )

    notify_dms = (
        storage.uod_differs_from_first_of_day(src)
        if dm_subscribers is None
        else dm_subscribers
    )
    if not notify_dms:
        if storage.iter_uod_subscribers():
            log.info(
                "UOD subscriber DMs skipped (matches first UOD of day or suppressed)"
            )
        return sent

    dm_sent = 0
    for user_id in storage.iter_uod_subscribers():
        ok = await send_uod_to_user(
            user_id,
            title,
            src,
            retrieved_at=retrieved_at,
            source="automated" if respect_sleeptime else "user",
        )
        if ok:
            dm_sent += 1
    if dm_sent:
        log.info("UOD change DM'd to %s subscriber(s)", dm_sent)
    return sent


def _weather_embed(
    summary: str,
    *,
    retrieved_at: str | None = None,
    flag: dict | None = None,
    temp_high: int | None = None,
    temp_low: int | None = None,
    pop_max: int | None = None,
    pop_min: int | None = None,
    expected_text: str | None = None,
) -> discord.Embed:
    # Keep the embed text-only so widen_embed can set width (same as /weather
    # show). Discord sizes embeds with set_image to the image (~400px).
    return build_weather_embed(
        summary,
        retrieved_at=retrieved_at,
        flag=flag,
        temp_high=temp_high,
        temp_low=temp_low,
        pop_max=pop_max,
        pop_min=pop_min,
        expected_text=expected_text,
    )


async def send_weather_to_channel(
    channel_id: int,
    summary: str,
    *,
    retrieved_at: str | None = None,
    flag: dict | None = None,
    temp_high: int | None = None,
    temp_low: int | None = None,
    pop_max: int | None = None,
    pop_min: int | None = None,
    expected_text: str | None = None,
    gif_bytes: bytes | None = None,
    guild_id: int | None = None,
    source: str = "user",
) -> discord.Message | None:
    """Post a weather alert embed to one channel. Returns the message on success."""
    channel = await resolve_text_channel(channel_id)
    if channel is None:
        return None
    embed = _weather_embed(
        summary,
        retrieved_at=retrieved_at,
        flag=flag,
        temp_high=temp_high,
        temp_low=temp_low,
        pop_max=pop_max,
        pop_min=pop_min,
        expected_text=expected_text,
    )
    try:
        if gif_bytes:
            message = await channel.send(
                embed=embed,
                file=discord.File(BytesIO(gif_bytes), filename="radar.gif"),
            )
        else:
            message = await channel.send(embed=embed)
        from metrics import record

        record(
            "weather_channel",
            source="automated" if source == "automated" else "user",
            guild_id=guild_id,
        )
        return message
    except discord.HTTPException:
        log.exception("Failed to send weather alert to channel %s", channel_id)
        return None


async def send_weather_to_user(
    user_id: int,
    summary: str,
    *,
    retrieved_at: str | None = None,
    flag: dict | None = None,
    temp_high: int | None = None,
    temp_low: int | None = None,
    pop_max: int | None = None,
    pop_min: int | None = None,
    expected_text: str | None = None,
    gif_bytes: bytes | None = None,
    source: str = "user",
) -> discord.Message | None:
    """DM a weather alert embed to one user. Returns the message on success."""
    if storage.is_dm_blocked(user_id):
        log.info("Weather DM skipped (blocked) for user %s", user_id)
        return None
    user = await resolve_user(user_id)
    if user is None:
        return None
    embed = _weather_embed(
        summary,
        retrieved_at=retrieved_at,
        flag=flag,
        temp_high=temp_high,
        temp_low=temp_low,
        pop_max=pop_max,
        pop_min=pop_min,
        expected_text=expected_text,
    )
    try:
        if gif_bytes:
            message = await user.send(
                embed=embed,
                file=discord.File(BytesIO(gif_bytes), filename="radar.gif"),
            )
        else:
            message = await user.send(embed=embed)
        from metrics import record

        record(
            "weather_dm",
            source="automated" if source == "automated" else "user",
            user_id=user_id,
        )
        return message
    except discord.Forbidden:
        log.warning(
            "Cannot DM weather to user %s (DMs closed); unsubscribing",
            user_id,
        )
        storage.set_weather_subscriber(user_id, False)
        return None
    except discord.HTTPException:
        log.exception("Failed to DM weather alert to user %s", user_id)
        return None


async def _resolve_dm_channel(user_id: int) -> discord.DMChannel | None:
    user = await resolve_user(user_id)
    if user is None:
        return None
    if user.dm_channel is not None:
        return user.dm_channel
    try:
        return await user.create_dm()
    except discord.HTTPException:
        return None


async def _fetch_weather_alert_message(
    post: dict,
) -> discord.Message | None:
    """Return the Discord message, or None if the channel/user cannot be resolved.

    ``discord.NotFound`` / ``Forbidden`` / other HTTP errors propagate so the
    caller can decide whether to drop the stored post.
    """
    kind = post.get("kind")
    try:
        message_id = int(post.get("message_id"))
    except (TypeError, ValueError):
        return None
    if kind == "channel":
        try:
            channel = await resolve_text_channel(int(post["channel_id"]))
        except (TypeError, ValueError, KeyError):
            return None
        if channel is None:
            return None
        return await channel.fetch_message(message_id)
    if kind == "dm":
        try:
            user_id = int(post["user_id"])
        except (TypeError, ValueError, KeyError):
            return None
        dm = await _resolve_dm_channel(user_id)
        if dm is None:
            return None
        return await dm.fetch_message(message_id)
    return None


async def refresh_weather_alert_posts(
    posts: list[dict],
    summary: str,
    *,
    retrieved_at: str | None = None,
    flag: dict | None = None,
    temp_high: int | None = None,
    temp_low: int | None = None,
    pop_max: int | None = None,
    pop_min: int | None = None,
    expected_text: str | None = None,
) -> int:
    """Edit previously sent automatic weather alerts in place.

    Updates embed text (including expected rain/thunder timing) and leaves
    the attached radar GIF as-is. Drops posts that can no longer be edited.
    Returns how many messages were successfully edited.
    """
    if not posts:
        return 0
    embed = _weather_embed(
        summary,
        retrieved_at=retrieved_at,
        flag=flag,
        temp_high=temp_high,
        temp_low=temp_low,
        pop_max=pop_max,
        pop_min=pop_min,
        expected_text=expected_text,
    )
    edited = 0
    stale: list[dict] = []
    for post in posts:
        try:
            message = await _fetch_weather_alert_message(post)
            if message is None:
                stale.append(post)
                continue
            await message.edit(embed=embed)
            edited += 1
        except (discord.NotFound, discord.Forbidden):
            stale.append(post)
        except discord.HTTPException:
            log.exception(
                "Failed to update weather alert message %s",
                post.get("message_id"),
            )
    if stale:
        storage.drop_weather_alert_posts(stale)
    return edited


async def broadcast_weather(
    summary: str,
    *,
    retrieved_at: str | None = None,
    flag: dict | None = None,
    temp_high: int | None = None,
    temp_low: int | None = None,
    pop_max: int | None = None,
    pop_min: int | None = None,
    expected_text: str | None = None,
    respect_sleeptime: bool = False,
    include_radar_gif: bool = True,
) -> int:
    """Post weather alert to every weather-enabled guild channel. Returns success count.

    When ``respect_sleeptime`` is True (automatic threat alerts), guilds in a
    sleeptime window or outside ``weather_daily_days`` are skipped and
    already-notified guilds for this threat episode are not re-alerted. Call
    again while the threat stays active to catch guilds leaving sleeptime or
    entering an allowed weekday. User-triggered sends pass False.

    Also DMs global weather subscribers once per threat episode (ignores guild
    sleeptime and daily days; uses ``notified_user_ids`` for dedupe). Automatic
    sends store message IDs on ``last_weather_threat.alert_posts`` so later
    polls can edit expected rain/thunder timing in place.

    When ``include_radar_gif`` is True and at least one recipient will be notified,
    builds the IEM HRRR campus radar GIF once and attaches it to each send.
    """
    from weather import fetch_radar_map_gif

    sent = 0
    newly_notified: list[int] = []
    new_posts: list[dict] = []
    already = (
        storage.get_weather_notified_guild_ids() if respect_sleeptime else set()
    )
    guild_targets: list[tuple[int, int]] = []
    for guild_id, channel_id in storage.iter_weather_targets():
        if respect_sleeptime:
            if guild_id in already:
                continue
            if storage.is_in_sleeptime(guild_id):
                log.info(
                    "Weather alert skipped (sleeptime) for guild %s",
                    guild_id,
                )
                continue
            if not storage.is_weather_change_day_allowed(guild_id):
                log.info(
                    "Weather alert skipped (daily days) for guild %s",
                    guild_id,
                )
                continue
        guild_targets.append((guild_id, channel_id))

    already_users = storage.get_weather_notified_user_ids()
    user_targets = [
        uid
        for uid in storage.iter_weather_subscribers()
        if uid not in already_users
    ]
    if not guild_targets and not user_targets:
        return 0

    gif_bytes: bytes | None = None
    if include_radar_gif:
        try:
            gif_bytes = await fetch_radar_map_gif()
        except Exception:
            log.exception("Failed to build radar GIF for weather alert")

    for guild_id, channel_id in guild_targets:
        message = await send_weather_to_channel(
            channel_id,
            summary,
            retrieved_at=retrieved_at,
            flag=flag,
            temp_high=temp_high,
            temp_low=temp_low,
            pop_max=pop_max,
            pop_min=pop_min,
            expected_text=expected_text,
            gif_bytes=gif_bytes,
            guild_id=guild_id,
            source="automated" if respect_sleeptime else "user",
        )
        if message:
            sent += 1
            if respect_sleeptime:
                newly_notified.append(guild_id)
                post = {
                    "kind": "channel",
                    "channel_id": channel_id,
                    "message_id": message.id,
                    "guild_id": guild_id,
                }
                new_posts.append(post)
        else:
            log.warning(
                "Weather channel %s for guild %s is unreachable or send failed",
                channel_id,
                guild_id,
            )
    if newly_notified:
        storage.mark_weather_guilds_notified(newly_notified)

    newly_notified_users: list[int] = []
    dm_sent = 0
    for user_id in user_targets:
        message = await send_weather_to_user(
            user_id,
            summary,
            retrieved_at=retrieved_at,
            flag=flag,
            temp_high=temp_high,
            temp_low=temp_low,
            pop_max=pop_max,
            pop_min=pop_min,
            expected_text=expected_text,
            gif_bytes=gif_bytes,
            source="automated" if respect_sleeptime else "user",
        )
        if message:
            dm_sent += 1
            newly_notified_users.append(user_id)
            if respect_sleeptime:
                new_posts.append(
                    {
                        "kind": "dm",
                        "user_id": user_id,
                        "message_id": message.id,
                    }
                )
    if newly_notified_users:
        storage.mark_weather_users_notified(newly_notified_users)
    if new_posts:
        storage.record_weather_alert_posts(new_posts)
    if dm_sent:
        log.info("Weather alert DM'd to %s subscriber(s)", dm_sent)
    return sent


async def send_bus_to_user(
    user_id: int,
    *,
    route_short_name: str,
    route_name: str,
    direction_name: str,
    destination: str,
    stop_name: str,
    stop_code: str,
    departures: list[BusDeparture],
    retrieved_at: str | None = None,
    source: str = "automated",
) -> bool:
    """DM a bus ETA embed to one user. Returns True on success.

    Closed DMs remove **all** bus subscriptions for that user.
    """
    if storage.is_dm_blocked(user_id):
        log.info("Bus DM skipped (blocked) for user %s", user_id)
        return False
    user = await resolve_user(user_id)
    if user is None:
        return False
    when = None
    if retrieved_at:
        try:
            when = datetime.fromisoformat(retrieved_at.replace("Z", "+00:00"))
        except ValueError:
            when = None
    embed = build_bus_eta_embed(
        route_short_name=route_short_name,
        route_name=route_name,
        direction_name=direction_name,
        destination=destination,
        stop_name=stop_name,
        stop_code=stop_code,
        departures=departures,
        retrieved_at=when,
    )
    try:
        await user.send(embed=embed)
        from metrics import record

        record(
            "bus_dm",
            source="automated" if source == "automated" else "user",
            user_id=user_id,
        )
        return True
    except discord.Forbidden:
        log.warning(
            "Cannot DM bus alert to user %s (DMs closed); removing bus subscriptions",
            user_id,
        )
        storage.remove_all_bus_subscriptions_for_user(user_id)
        return False
    except discord.HTTPException:
        log.exception("Failed to DM bus alert to user %s", user_id)
        return False
