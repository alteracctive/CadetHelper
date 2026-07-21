"""Background loops: UOD change polling, scheduled auto posts, and weather alerts."""

from __future__ import annotations

from datetime import datetime

from discord.ext import commands, tasks

import storage
from config import (
    AUTO_CHECK_SECONDS,
    CENTRAL_TZ,
    CHECK_INTERVAL_MINUTES,
    WEATHER_CHECK_MINUTES,
    log,
)
from posting import broadcast_uod, broadcast_weather, send_uod_to_channel
from uod import fetch_uod
from weather import fetch_weather_threat


class PollingCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    def start_loops(self) -> None:
        if not self.check_uod.is_running():
            self.check_uod.start()
        if not self.check_auto_uod.is_running():
            self.check_auto_uod.start()
        if not self.check_weather.is_running():
            self.check_weather.start()

    def cog_unload(self) -> None:
        self.check_uod.cancel()
        self.check_auto_uod.cancel()
        self.check_weather.cancel()

    @tasks.loop(minutes=CHECK_INTERVAL_MINUTES)
    async def check_uod(self) -> None:
        try:
            uod = await fetch_uod()
        except Exception:
            log.exception("Failed to fetch UOD")
            return

        if not uod:
            return

        src, title = uod["src"], uod["title"]
        last = storage.get_last_uod()

        # First successful check ever: seed state only (no spam)
        if last is None:
            storage.set_last_uod(src, title)
            log.info("Initial UOD recorded: %s (%s)", title, src)
            return

        if src == last["src"]:
            # Refresh stored title / retrieval time even when the image URL is unchanged
            storage.set_last_uod(src, title)
            log.info("UOD unchanged: %s", title)
            return

        retrieved_at = storage.set_last_uod(src, title)
        log.info("UOD changed to: %s (%s)", title, src)
        await broadcast_uod(
            title,
            src,
            retrieved_at=retrieved_at,
            respect_sleeptime=True,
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
            if weekday not in target["daily_days"]:
                continue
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

    @tasks.loop(minutes=WEATHER_CHECK_MINUTES)
    async def check_weather(self) -> None:
        """Rising-edge rain/thunder alerts for the next 2 hours at TAMU."""
        try:
            threat = await fetch_weather_threat()
        except Exception:
            log.exception("Failed to fetch weather threat")
            return

        previous = storage.get_last_weather_threat()
        was_active = bool(previous and previous.get("active"))

        if not threat["active"]:
            storage.set_last_weather_threat(
                active=False,
                kinds=[],
                summary=threat["summary"],
                retrieved_at=threat["retrieved_at"],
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
            threat["kinds"],
            threat["summary"],
            retrieved_at=retrieved_at,
            flag=threat.get("flag"),
            temp_high=threat.get("temp_high"),
            temp_low=threat.get("temp_low"),
            respect_sleeptime=True,
        )
        if sent:
            log.info("Weather alert posted to %s channel(s)", sent)

    @check_weather.before_loop
    async def before_check_weather(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(PollingCog(bot))
