"""Background loops: UOD change polling, scheduled auto posts, and weather alerts."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import discord
from discord.ext import commands, tasks

import storage
from admin_state import (
    UOD_NIGHT_END_HOUR,
    UOD_NIGHT_START_HOUR,
    WEATHER_NIGHT_END_HOUR,
    WEATHER_NIGHT_START_HOUR,
    get_polling_settings,
    in_ct_hour_window,
    uod_overclock_interval_minutes,
    uod_poll_interval_minutes,
    weather_poll_interval_minutes,
)
from config import (
    AUTO_CHECK_SECONDS,
    BUS_CHECK_SECONDS,
    CENTRAL_TZ,
    POLLING_DAY_START_HOUR,
    WEATHER_CONFIRM_GAP_MINUTES,
    WEATHER_CONFIRM_WINDOW_MINUTES,
    log,
)
from posting import (
    broadcast_uod,
    broadcast_weather,
    refresh_weather_alert_posts,
    send_bus_to_user,
    send_uod_to_channel,
    send_weather_to_channel,
)
from bus import fetch_next_departures
from uod import fetch_uod
from weather import fetch_radar_map_gif, fetch_weather_threat


async def _set_watching(bot: commands.Bot, name: str) -> None:
    try:
        await bot.change_presence(
            activity=discord.Activity(
                type=discord.ActivityType.watching,
                name=name[:128],
            )
        )
    except discord.HTTPException:
        log.exception("Failed to update bot activity to Watching %s", name)


async def apply_uod_activity_override(bot: commands.Bot, title: str) -> None:
    from admin_state import format_uod_activity_override, start_activity_override

    name = start_activity_override("uod", format_uod_activity_override(title))
    if name:
        log.info("Activity override (UOD) → Watching %s", name)
        await _set_watching(bot, name)


async def apply_weather_activity_override(bot: commands.Bot, threat: dict) -> None:
    from admin_state import (
        format_weather_activity_override,
        start_activity_override,
    )

    kinds = threat.get("kinds") if isinstance(threat.get("kinds"), list) else []
    expected = threat.get("expected_text")
    label = format_weather_activity_override(
        expected_text=expected if isinstance(expected, str) else None,
        kinds=[str(k) for k in kinds],
    )
    name = start_activity_override("weather", label)
    if name:
        log.info("Activity override (weather) → Watching %s", name)
        await _set_watching(bot, name)


async def refresh_weather_activity_override(bot: commands.Bot, threat: dict) -> None:
    from admin_state import (
        format_weather_activity_override,
        refresh_activity_override_name,
    )

    kinds = threat.get("kinds") if isinstance(threat.get("kinds"), list) else []
    expected = threat.get("expected_text")
    label = format_weather_activity_override(
        expected_text=expected if isinstance(expected, str) else None,
        kinds=[str(k) for k in kinds],
    )
    name = refresh_activity_override_name("weather", label)
    if name:
        log.info("Activity override (weather) updated → Watching %s", name)
        await _set_watching(bot, name)


async def wait_until_polling_window(*, allow_overnight: bool = False) -> None:
    """Block until Central Time is at/after ``POLLING_DAY_START_HOUR`` (default 7 AM).

    Overnight iterations sleep until 7:00 AM CT so the first UOD/weather poll of
    the operational day runs at that boundary. When ``allow_overnight`` is True
    (night slowdown or UOD weather overclock), the pause is skipped so reduced /
    accelerated overnight polls can run.
    """
    now = datetime.now(CENTRAL_TZ)
    if now.hour >= POLLING_DAY_START_HOUR:
        return
    if allow_overnight:
        return
    target = now.replace(
        hour=POLLING_DAY_START_HOUR,
        minute=0,
        second=0,
        microsecond=0,
    )
    delay = (target - now).total_seconds()
    log.info(
        "Polling paused until %s CT (%.0f seconds)",
        target.strftime("%Y-%m-%d %H:%M"),
        delay,
    )
    await asyncio.sleep(max(delay, 1))


def _parse_weather_confirm_first_seen(previous: dict | None) -> datetime | None:
    """UTC time of the first unconfirmed HRRR hit, or None."""
    if not isinstance(previous, dict) or not previous.get("confirm_pending"):
        return None
    raw = previous.get("confirm_first_seen_at")
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _hrrr_init_key(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _expected_text_value(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


class PollingCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        # Track UOD change fan-out during a weather-overclock episode.
        self._uod_overclock_expected_key: str | None = None
        self._uod_overclock_change_sent: bool = False
        self._last_uod_poll_at = storage.get_last_poll_at("uod")
        self._last_weather_poll_at = storage.get_last_poll_at("weather")

    def _record_poll(self, kind: str, when: datetime | None) -> None:
        """Keep in-memory last-poll stamps in sync with ``global.json``."""
        if kind == "uod":
            self._last_uod_poll_at = when
        else:
            self._last_weather_poll_at = when
        storage.set_last_poll_at(kind, when)

    def start_loops(self) -> None:
        if not self.check_uod.is_running():
            self.check_uod.start()
        if not self.check_auto_uod.is_running():
            self.check_auto_uod.start()
        if not self.check_auto_weather.is_running():
            self.check_auto_weather.start()
        if not self.check_weather.is_running():
            self.check_weather.start()
        if not self.check_bus.is_running():
            self.check_bus.start()
        if not self.check_admin_commands.is_running():
            self.check_admin_commands.start()

    def cog_unload(self) -> None:
        self.check_uod.cancel()
        self.check_auto_uod.cancel()
        self.check_auto_weather.cancel()
        self.check_weather.cancel()
        self.check_bus.cancel()
        self.check_admin_commands.cancel()

    def _sync_overclock_episode(self, expected_at: str | None) -> None:
        """Reset change-sent flag when the precip onset episode changes."""
        key = expected_at if isinstance(expected_at, str) and expected_at.strip() else None
        if key != self._uod_overclock_expected_key:
            self._uod_overclock_expected_key = key
            self._uod_overclock_change_sent = False

    def _mark_uod_change_sent_for_overclock(self) -> None:
        threat = storage.get_last_weather_threat()
        expected = (
            threat.get("expected_at")
            if isinstance(threat, dict) and threat.get("active")
            else None
        )
        self._sync_overclock_episode(expected if isinstance(expected, str) else None)
        if self._uod_overclock_expected_key:
            self._uod_overclock_change_sent = True

    def _effective_uod_interval(self, settings: dict | None = None) -> int:
        cfg = settings if isinstance(settings, dict) else get_polling_settings()
        threat = storage.get_last_weather_threat()
        expected_at = (
            threat.get("expected_at")
            if isinstance(threat, dict) and threat.get("active")
            else None
        )
        self._sync_overclock_episode(
            expected_at if isinstance(expected_at, str) else None
        )
        return uod_poll_interval_minutes(
            cfg,
            expected_at=expected_at if isinstance(expected_at, str) else None,
            change_sent=self._uod_overclock_change_sent,
        )

    def _poll_due(self, last: datetime | None, interval_minutes: int) -> bool:
        if last is None:
            return True
        elapsed = (datetime.now(timezone.utc) - last).total_seconds()
        return elapsed >= max(interval_minutes, 1) * 60 - 5

    def _uod_allow_overnight(self, settings: dict) -> bool:
        now = datetime.now(CENTRAL_TZ)
        if settings.get("uod_night_slowdown") and in_ct_hour_window(
            now,
            start_hour=UOD_NIGHT_START_HOUR,
            end_hour=UOD_NIGHT_END_HOUR,
        ):
            return True
        if not settings.get("uod_weather_overclock"):
            return False
        threat = storage.get_last_weather_threat()
        expected_at = (
            threat.get("expected_at")
            if isinstance(threat, dict) and threat.get("active")
            else None
        )
        return (
            uod_overclock_interval_minutes(
                expected_at=expected_at if isinstance(expected_at, str) else None,
                change_sent=self._uod_overclock_change_sent,
            )
            is not None
        )

    def _weather_allow_overnight(self, settings: dict) -> bool:
        if not settings.get("weather_night_slowdown"):
            return False
        return in_ct_hour_window(
            datetime.now(CENTRAL_TZ),
            start_hour=WEATHER_NIGHT_START_HOUR,
            end_hour=WEATHER_NIGHT_END_HOUR,
        )

    @tasks.loop(minutes=1)
    async def check_uod(self) -> None:
        settings = get_polling_settings()
        interval = self._effective_uod_interval(settings)
        if not self._poll_due(self._last_uod_poll_at, interval):
            return

        await wait_until_polling_window(
            allow_overnight=self._uod_allow_overnight(settings)
        )
        # Re-check due after a possible overnight sleep.
        interval = self._effective_uod_interval(settings)
        if not self._poll_due(self._last_uod_poll_at, interval):
            return

        try:
            uod = await fetch_uod()
        except Exception:
            log.exception("Failed to fetch UOD")
            self._record_poll("uod", datetime.now(timezone.utc))
            return

        self._record_poll("uod", datetime.now(timezone.utc))
        if not uod:
            return

        src, title = uod["src"], uod["title"]
        last = storage.get_last_uod()
        seeded_first = storage.ensure_first_uod_of_day(src, title)

        # First successful check ever: seed state only (no spam)
        if last is None:
            storage.set_last_uod(src, title)
            log.info("Initial UOD recorded: %s (%s)", title, src)
            return

        if src == last["src"]:
            # Refresh stored title / retrieval time even when the image URL is unchanged
            storage.set_last_uod(src, title)
            if seeded_first:
                log.info("UOD unchanged at start of operational day: %s", title)
            else:
                log.info("UOD unchanged: %s", title)
            return

        retrieved_at = storage.set_last_uod(src, title)
        log.info("UOD changed to: %s (%s)", title, src)
        await broadcast_uod(
            title,
            src,
            retrieved_at=retrieved_at,
            respect_sleeptime=True,
            # First seed of the day is the baseline — do not DM subscribers for it.
            # Later changes DM only when different from that first UOD.
            dm_subscribers=(
                not seeded_first and storage.uod_differs_from_first_of_day(src)
            ),
        )
        self._mark_uod_change_sent_for_overclock()
        await apply_uod_activity_override(self.bot, title)

    @check_uod.before_loop
    async def before_check_uod(self) -> None:
        await self.bot.wait_until_ready()

    @tasks.loop(seconds=AUTO_CHECK_SECONDS)
    async def check_auto_uod(self) -> None:
        """Post scheduled UOD messages in Central Time; live-fetch before each send."""
        now = datetime.now(CENTRAL_TZ)
        fire_key = now.strftime("%Y-%m-%dT%H:%M")
        weekday = now.weekday()
        hour = now.hour
        minute = now.minute

        due: list[dict] = []
        for target in storage.iter_auto_targets():
            if target.get("last_auto_fire") == fire_key:
                continue
            matched = any(
                s["weekday"] == weekday
                and s["hour"] == hour
                and s["minute"] == minute
                for s in target["auto_schedules"]
            )
            if not matched:
                continue
            if storage.is_in_sleeptime(
                target["guild_id"],
                now,
                periods=target.get("sleeptime_periods"),
            ):
                # Consume the minute so the quiet slot is not retried mid-minute.
                storage.set_last_auto_fire(target["guild_id"], fire_key)
                log.info(
                    "Scheduled auto UOD skipped (sleeptime) for guild %s at %s CT",
                    target["guild_id"],
                    fire_key,
                )
                continue
            due.append(target)

        if not due:
            return

        try:
            uod = await fetch_uod()
        except Exception:
            log.exception("Failed to fetch UOD for scheduled auto post")
            return

        if not uod:
            log.warning("Scheduled auto post skipped: UOD image not found")
            return

        src, title = uod["src"], uod["title"]
        if datetime.now(CENTRAL_TZ).hour >= POLLING_DAY_START_HOUR:
            storage.ensure_first_uod_of_day(src, title)
        retrieved_at = storage.set_last_uod(src, title)
        log.info(
            "Scheduled auto UOD fetch: %s (%s) for %s guild(s) at %s CT",
            title,
            src,
            len(due),
            fire_key,
        )

        for target in due:
            guild_id = target["guild_id"]
            channel_id = target["channel_id"]
            ok = await send_uod_to_channel(
                channel_id,
                title,
                src,
                retrieved_at=retrieved_at,
                heading="🪖 Uniform of the Day",
                guild_id=guild_id,
                source="automated",
            )
            if ok:
                storage.set_last_auto_fire(guild_id, fire_key)
                log.info(
                    "Scheduled auto UOD posted to guild %s channel %s",
                    guild_id,
                    channel_id,
                )
            else:
                log.warning(
                    "Scheduled auto UOD failed for guild %s channel %s",
                    guild_id,
                    channel_id,
                )

    @check_auto_uod.before_loop
    async def before_check_auto_uod(self) -> None:
        await self.bot.wait_until_ready()

    @tasks.loop(seconds=AUTO_CHECK_SECONDS)
    async def check_auto_weather(self) -> None:
        """Post scheduled weather outlooks in Central Time; live-fetch before each send."""
        now = datetime.now(CENTRAL_TZ)
        fire_key = now.strftime("%Y-%m-%dT%H:%M")
        weekday = now.weekday()
        hour = now.hour
        minute = now.minute

        due: list[dict] = []
        for target in storage.iter_weather_auto_targets():
            if target.get("last_auto_fire") == fire_key:
                continue
            matched = any(
                s["weekday"] == weekday
                and s["hour"] == hour
                and s["minute"] == minute
                for s in target["auto_schedules"]
            )
            if not matched:
                continue
            if storage.is_in_sleeptime(
                target["guild_id"],
                now,
                periods=target.get("sleeptime_periods"),
            ):
                # Consume the minute so the quiet slot is not retried mid-minute.
                storage.set_last_weather_auto_fire(target["guild_id"], fire_key)
                log.info(
                    "Scheduled auto weather skipped (sleeptime) for guild %s at %s CT",
                    target["guild_id"],
                    fire_key,
                )
                continue
            due.append(target)

        if not due:
            return

        try:
            threat = await fetch_weather_threat()
        except Exception:
            log.exception("Failed to fetch weather for scheduled auto post")
            return

        summary = str(threat.get("summary") or "Campus weather outlook")
        retrieved_at = threat.get("retrieved_at")

        gif_bytes: bytes | None = None
        try:
            gif_bytes = await fetch_radar_map_gif()
        except Exception:
            log.exception("Failed to build radar GIF for scheduled auto weather")

        log.info(
            "Scheduled auto weather fetch for %s guild(s) at %s CT",
            len(due),
            fire_key,
        )

        for target in due:
            guild_id = target["guild_id"]
            channel_id = target["channel_id"]
            ok = await send_weather_to_channel(
                channel_id,
                summary,
                retrieved_at=retrieved_at,
                flag=threat.get("flag"),
                temp_high=threat.get("temp_high"),
                temp_low=threat.get("temp_low"),
                pop_max=threat.get("pop_max"),
                pop_min=threat.get("pop_min"),
                expected_text=threat.get("expected_text"),
                gif_bytes=gif_bytes,
                guild_id=guild_id,
                source="automated",
            )
            if ok:
                storage.set_last_weather_auto_fire(guild_id, fire_key)
                log.info(
                    "Scheduled auto weather posted to guild %s channel %s",
                    guild_id,
                    channel_id,
                )
            else:
                log.warning(
                    "Scheduled auto weather failed for guild %s channel %s",
                    guild_id,
                    channel_id,
                )

    @check_auto_weather.before_loop
    async def before_check_auto_weather(self) -> None:
        await self.bot.wait_until_ready()

    @tasks.loop(minutes=1)
    async def check_weather(self) -> None:
        """Rising-edge rain/thunder alerts within the configured lookahead."""
        settings = get_polling_settings()
        interval = weather_poll_interval_minutes(settings)
        confirm_enabled = bool(settings.get("weather_confirm_double_check"))
        previous = storage.get_last_weather_threat()
        first_seen = _parse_weather_confirm_first_seen(previous)
        recheck_due = False
        now = datetime.now(timezone.utc)

        if confirm_enabled and first_seen is not None:
            age_sec = (now - first_seen).total_seconds()
            if age_sec >= WEATHER_CONFIRM_WINDOW_MINUTES * 60:
                prev = previous if isinstance(previous, dict) else {}
                storage.set_last_weather_threat(
                    active=False,
                    kinds=[],
                    summary=str(prev.get("summary") or ""),
                    retrieved_at=(
                        str(prev["retrieved_at"])
                        if prev.get("retrieved_at")
                        else None
                    ),
                    temp_high=prev.get("temp_high"),
                    temp_low=prev.get("temp_low"),
                    pop_max=prev.get("pop_max"),
                    pop_min=prev.get("pop_min"),
                    flag=prev.get("flag")
                    if isinstance(prev.get("flag"), dict)
                    else None,
                    confirm_pending=False,
                )
                log.info(
                    "Weather confirmation window expired without a second check"
                )
                first_seen = None
            elif age_sec < WEATHER_CONFIRM_GAP_MINUTES * 60:
                # Hold until a later HRRR forecast minute (15-min native step).
                return
            else:
                recheck_due = True

        if not recheck_due and not self._poll_due(self._last_weather_poll_at, interval):
            return

        if not recheck_due:
            await wait_until_polling_window(
                allow_overnight=self._weather_allow_overnight(settings)
            )
            interval = weather_poll_interval_minutes(settings)
            if not self._poll_due(self._last_weather_poll_at, interval):
                return

        try:
            threat = await fetch_weather_threat()
        except Exception:
            log.exception("Failed to fetch weather threat")
            self._record_poll("weather", datetime.now(timezone.utc))
            return

        self._record_poll("weather", datetime.now(timezone.utc))
        previous = storage.get_last_weather_threat()
        was_active = bool(previous and previous.get("active"))
        pending = bool(previous and previous.get("confirm_pending"))
        prev_expected_text = _expected_text_value(
            previous.get("expected_text") if isinstance(previous, dict) else None
        )
        prev_alert_posts = (
            list(previous.get("alert_posts") or [])
            if isinstance(previous, dict)
            else []
        )

        weather_snapshot = {
            "temp_high": threat.get("temp_high"),
            "temp_low": threat.get("temp_low"),
            "pop_max": threat.get("pop_max"),
            "pop_min": threat.get("pop_min"),
            "flag": threat.get("flag") if isinstance(threat.get("flag"), dict) else None,
            "expected_at": threat.get("expected_at"),
            "expected_text": threat.get("expected_text"),
        }

        if not threat["active"]:
            if pending and threat.get("local_precip") is None:
                log.info(
                    "Weather confirmation fetch failed; keeping pending until "
                    "a later forecast frame can be checked"
                )
                return
            storage.set_last_weather_threat(
                active=False,
                kinds=[],
                summary=threat["summary"],
                retrieved_at=threat["retrieved_at"],
                confirm_pending=False,
                **weather_snapshot,
            )
            if pending:
                log.info(
                    "Weather confirmation failed (later check clear); "
                    "treating as a false mixed signal"
                )
            elif was_active:
                log.info("Weather threat cleared for TAMU campus")
            else:
                log.info("Weather clear: %s", threat["summary"])
            return

        if confirm_enabled and not was_active and not pending:
            storage.set_last_weather_threat(
                active=False,
                kinds=threat["kinds"],
                summary=threat["summary"],
                retrieved_at=threat["retrieved_at"],
                confirm_pending=True,
                confirm_first_seen_at=threat["retrieved_at"],
                confirm_hrrr_init=_hrrr_init_key(threat.get("hrrr_init")),
                **weather_snapshot,
            )
            log.info(
                "Weather threat candidate %s (%s); waiting %s minutes for a "
                "later HRRR forecast frame",
                threat["kinds"],
                threat["summary"],
                WEATHER_CONFIRM_GAP_MINUTES,
            )
            return

        retrieved_at = storage.set_last_weather_threat(
            active=True,
            kinds=threat["kinds"],
            summary=threat["summary"],
            retrieved_at=threat["retrieved_at"],
            confirm_pending=False,
            **weather_snapshot,
        )

        if was_active:
            log.info(
                "Weather threat ongoing: %s (%s)",
                threat["kinds"],
                threat["summary"],
            )
        else:
            if pending:
                log.info(
                    "Weather threat confirmed after double-check: %s (%s)",
                    threat["kinds"],
                    threat["summary"],
                )
            else:
                log.info(
                    "Weather threat onset: %s (%s)",
                    threat["kinds"],
                    threat["summary"],
                )
            await apply_weather_activity_override(self.bot, threat)

        # Rising-edge plus catch-up for guilds that were in sleeptime at onset.
        sent = await broadcast_weather(
            threat["summary"],
            retrieved_at=retrieved_at,
            flag=threat.get("flag"),
            temp_high=threat.get("temp_high"),
            temp_low=threat.get("temp_low"),
            pop_max=threat.get("pop_max"),
            pop_min=threat.get("pop_min"),
            expected_text=threat.get("expected_text"),
            respect_sleeptime=True,
        )
        if sent:
            log.info("Weather alert posted to %s channel(s)", sent)

        new_expected_text = _expected_text_value(threat.get("expected_text"))
        if was_active and new_expected_text != prev_expected_text:
            edited = await refresh_weather_alert_posts(
                prev_alert_posts,
                threat["summary"],
                retrieved_at=retrieved_at,
                flag=threat.get("flag")
                if isinstance(threat.get("flag"), dict)
                else None,
                temp_high=threat.get("temp_high"),
                temp_low=threat.get("temp_low"),
                pop_max=threat.get("pop_max"),
                pop_min=threat.get("pop_min"),
                expected_text=threat.get("expected_text"),
            )
            log.info(
                "Weather expected time updated to %s; edited %s alert(s)",
                new_expected_text or "(none)",
                edited,
            )
            await refresh_weather_activity_override(self.bot, threat)

    @check_weather.before_loop
    async def before_check_weather(self) -> None:
        await self.bot.wait_until_ready()

    @tasks.loop(seconds=BUS_CHECK_SECONDS)
    async def check_bus(self) -> None:
        """DM scheduled Aggie Spirit ETA alerts (no overnight gate)."""
        # Monday 07:00 CT week roll: drop last week's drawn route maps.
        storage.invalidate_stale_bus_map_cache()

        now = datetime.now(CENTRAL_TZ)
        weekday = now.weekday()
        hour = now.hour
        minute = now.minute
        fire_key = now.strftime("%Y-%m-%dT%H:%M")

        due = [
            sub
            for sub in storage.iter_bus_subscriptions()
            if weekday in (sub.get("days") or [])
            and int(sub["hour"]) == hour
            and int(sub["minute"]) == minute
            and sub.get("last_fire") != fire_key
        ]
        if not due:
            return

        for sub in due:
            # Consume the minute even if the fetch/DM fails so we don't retry
            # mid-minute spam; users get the next matching day/time instead.
            storage.set_bus_subscription_last_fire(sub["id"], fire_key)
            try:
                departures = await fetch_next_departures(
                    route_key=sub["route_key"],
                    direction_key=sub["direction_key"],
                    stop_code=sub["stop_code"],
                    limit=3,
                )
            except Exception:
                log.exception(
                    "Failed to fetch bus ETAs for subscription %s user %s",
                    sub["id"],
                    sub["user_id"],
                )
                continue

            retrieved_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
            ok = await send_bus_to_user(
                sub["user_id"],
                route_short_name=sub.get("route_short_name") or "",
                route_name=sub.get("route_name") or "",
                direction_name=sub.get("direction_name") or "",
                destination=sub.get("destination") or "",
                stop_name=sub.get("stop_name") or sub.get("stop_code") or "",
                stop_code=sub["stop_code"],
                departures=departures,
                retrieved_at=retrieved_at,
            )
            if ok:
                log.info(
                    "Bus ETA DM'd to user %s for subscription %s",
                    sub["user_id"],
                    sub["id"],
                )

    @check_bus.before_loop
    async def before_check_bus(self) -> None:
        await self.bot.wait_until_ready()

    @tasks.loop(seconds=5)
    async def check_admin_commands(self) -> None:
        """Process commands queued by the local admin dashboard."""
        from admin_state import (
            clear_expired_activity_override,
            effective_activity_name,
            pop_pending_admin_commands,
            record_admin_command_result,
            save_bot_profile,
        )

        if clear_expired_activity_override():
            restored = effective_activity_name()
            log.info("Activity override expired; restored Watching %s", restored)
            await _set_watching(self.bot, restored)

        pending = pop_pending_admin_commands()
        if not pending:
            return

        for cmd in pending:
            cmd_id = str(cmd.get("id") or "?")
            cmd_type = str(cmd.get("type") or "")
            payload = cmd.get("payload") if isinstance(cmd.get("payload"), dict) else {}
            try:
                if cmd_type == "force_uod":
                    msg = await self._admin_force_uod()
                    record_admin_command_result(cmd_id, ok=True, message=msg)
                elif cmd_type == "set_activity":
                    name = str(payload.get("activity_name") or "").strip()[:128]
                    if not name:
                        record_admin_command_result(
                            cmd_id, ok=False, message="Empty activity name"
                        )
                        continue
                    save_bot_profile(activity_name=name)
                    shown = effective_activity_name()
                    await _set_watching(self.bot, shown)
                    if shown == name:
                        record_admin_command_result(
                            cmd_id, ok=True, message=f"Activity set to Watching {name}"
                        )
                    else:
                        record_admin_command_result(
                            cmd_id,
                            ok=True,
                            message=(
                                f"Base activity set to {name}; "
                                f"override still showing Watching {shown}"
                            ),
                        )
                elif cmd_type == "set_activity_overrides":
                    save_bot_profile(
                        activity_override_uod=bool(payload.get("uod")),
                        activity_override_weather=bool(payload.get("weather")),
                    )
                    shown = effective_activity_name()
                    await _set_watching(self.bot, shown)
                    record_admin_command_result(
                        cmd_id,
                        ok=True,
                        message=(
                            "Activity overrides updated "
                            f"(uod={bool(payload.get('uod'))}, "
                            f"weather={bool(payload.get('weather'))}); "
                            f"Watching {shown}"
                        ),
                    )
                elif cmd_type == "set_description":
                    description = str(payload.get("description") or "")[:400]
                    save_bot_profile(description=description)
                    await self.bot.http.edit_application_info(
                        reason="CadetHelper admin dashboard",
                        payload={"description": description},
                    )
                    record_admin_command_result(
                        cmd_id, ok=True, message="Bot description updated"
                    )
                elif cmd_type == "refresh_radar":
                    await fetch_radar_map_gif()
                    record_admin_command_result(
                        cmd_id, ok=True, message="Radar GIF refreshed"
                    )
                elif cmd_type == "apply_polling_settings":
                    # Clear last-poll stamps so the next 1-minute tick can run
                    # immediately under the new intervals when due.
                    self._record_poll("uod", None)
                    self._record_poll("weather", None)
                    settings = get_polling_settings()
                    uod_m = self._effective_uod_interval(settings)
                    weather_m = weather_poll_interval_minutes(settings)
                    record_admin_command_result(
                        cmd_id,
                        ok=True,
                        message=(
                            f"Polling settings applied "
                            f"(UOD {uod_m}m, weather {weather_m}m)"
                        ),
                    )
                else:
                    record_admin_command_result(
                        cmd_id, ok=False, message=f"Unknown command: {cmd_type}"
                    )
            except Exception as exc:
                log.exception("Admin command %s (%s) failed", cmd_id, cmd_type)
                record_admin_command_result(
                    cmd_id, ok=False, message=f"{type(exc).__name__}: {exc}"
                )

    @check_admin_commands.before_loop
    async def before_check_admin_commands(self) -> None:
        await self.bot.wait_until_ready()

    async def _admin_force_uod(self) -> str:
        uod = await fetch_uod()
        if not uod:
            return "UOD image not found on WordPress"
        src, title = uod["src"], uod["title"]
        if datetime.now(CENTRAL_TZ).hour >= POLLING_DAY_START_HOUR:
            storage.ensure_first_uod_of_day(src, title)
        previous = storage.get_last_uod()
        prev_src = previous.get("src") if previous else None
        retrieved_at = storage.set_last_uod(src, title)
        if prev_src == src:
            return f"UOD unchanged: {title} (updated retrieved_at)"
        sent = await broadcast_uod(
            title,
            src,
            retrieved_at=retrieved_at,
            respect_sleeptime=False,
        )
        self._mark_uod_change_sent_for_overclock()
        await apply_uod_activity_override(self.bot, title)
        return f"UOD updated to {title}; alerted {sent} guild channel(s)"


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(PollingCog(bot))
