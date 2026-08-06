"""Background loops: UOD change polling, scheduled auto posts, and weather alerts."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import discord
from discord.ext import commands, tasks

import storage
from config import (
    AUTO_CHECK_SECONDS,
    BUS_CHECK_SECONDS,
    CENTRAL_TZ,
    CHECK_INTERVAL_MINUTES,
    POLLING_DAY_START_HOUR,
    WEATHER_CHECK_MINUTES,
    log,
)
from posting import (
    broadcast_uod,
    broadcast_weather,
    send_bus_to_user,
    send_uod_to_channel,
    send_weather_to_channel,
)
from bus import fetch_next_departures
from uod import fetch_uod
from weather import fetch_radar_map_gif, fetch_weather_threat


async def wait_until_polling_window() -> None:
    """Block until Central Time is at/after ``POLLING_DAY_START_HOUR`` (default 7 AM).

    Overnight iterations sleep until 7:00 AM CT so the first UOD/weather poll of
    the operational day runs at that boundary.
    """
    now = datetime.now(CENTRAL_TZ)
    if now.hour >= POLLING_DAY_START_HOUR:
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


class PollingCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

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

    @tasks.loop(minutes=CHECK_INTERVAL_MINUTES)
    async def check_uod(self) -> None:
        await wait_until_polling_window()

        try:
            uod = await fetch_uod()
        except Exception:
            log.exception("Failed to fetch UOD")
            return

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

    @tasks.loop(minutes=WEATHER_CHECK_MINUTES)
    async def check_weather(self) -> None:
        """Rising-edge rain/thunder alerts for the next 2 hours at TAMU."""
        await wait_until_polling_window()

        try:
            threat = await fetch_weather_threat()
        except Exception:
            log.exception("Failed to fetch weather threat")
            return

        previous = storage.get_last_weather_threat()
        was_active = bool(previous and previous.get("active"))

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
            storage.set_last_weather_threat(
                active=False,
                kinds=[],
                summary=threat["summary"],
                retrieved_at=threat["retrieved_at"],
                **weather_snapshot,
            )
            if was_active:
                log.info("Weather threat cleared for TAMU campus")
            else:
                log.info("Weather clear: %s", threat["summary"])
            return

        retrieved_at = storage.set_last_weather_threat(
            active=True,
            kinds=threat["kinds"],
            summary=threat["summary"],
            retrieved_at=threat["retrieved_at"],
            **weather_snapshot,
        )

        if was_active:
            log.info(
                "Weather threat ongoing: %s (%s)",
                threat["kinds"],
                threat["summary"],
            )
        else:
            log.info(
                "Weather threat onset: %s (%s)",
                threat["kinds"],
                threat["summary"],
            )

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

    @check_weather.before_loop
    async def before_check_weather(self) -> None:
        await self.bot.wait_until_ready()

    @tasks.loop(seconds=BUS_CHECK_SECONDS)
    async def check_bus(self) -> None:
        """DM scheduled Aggie Spirit ETA alerts (no overnight gate)."""
        # Monday 07:00 CT week roll: drop last week's route list so the next
        # /bus subscribe live-fetches and re-caches.
        storage.invalidate_stale_bus_routes_cache()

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
            pop_pending_admin_commands,
            record_admin_command_result,
            save_bot_profile,
        )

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
                    await self.bot.change_presence(
                        activity=discord.Activity(
                            type=discord.ActivityType.watching,
                            name=name,
                        )
                    )
                    record_admin_command_result(
                        cmd_id, ok=True, message=f"Activity set to Watching {name}"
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
        return f"UOD updated to {title}; alerted {sent} guild channel(s)"


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(PollingCog(bot))
