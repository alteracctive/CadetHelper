"""Weather slash commands: enable toggle, channel override, show, daily, and auto."""

from __future__ import annotations

from io import BytesIO

import discord
from discord import app_commands
from discord.ext import commands

import storage
from admin_state import weather_alert_window_phrase
from cogs.errors import bot_manager_check, send_manage_guild_error
from config import log
from posting import (
    bot_can_post,
    can_dm_user,
    send_weather_to_channel,
    set_weather_alert_channel,
)
from views import AutoScheduleView, DailyDaysView, auto_schedules_embed, daily_days_embed
from weather import (
    build_weather_show_embed,
    fetch_radar_map_gif,
    fetch_weather_threat,
)


class WeatherCog(commands.Cog):
    weather = app_commands.Group(
        name="weather",
        description="Campus rain/thunder alert settings",
    )

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @weather.command(
        name="enable",
        description="Turn campus rain/thunder alerts on or off for this server",
    )
    @app_commands.describe(enabled="True to enable weather alerts, false to disable")
    @bot_manager_check()
    async def weather_enable(
        self,
        interaction: discord.Interaction,
        enabled: bool,
    ) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "This command can only be used in a server.",
                ephemeral=True,
            )
            return

        if not enabled:
            storage.set_weather_enabled(interaction.guild.id, False)
            log.info(
                "Guild %s disabled weather alerts by %s",
                interaction.guild.id,
                interaction.user,
            )
            await interaction.response.send_message(
                "Weather alerts disabled for this server.",
                ephemeral=True,
            )
            return

        channel_id = storage.get_weather_channel(interaction.guild.id)
        if channel_id is None:
            await interaction.response.send_message(
                "Set a default or weather alert channel with `/setup` first "
                "(or `/weather channel`).",
                ephemeral=True,
            )
            return

        storage.set_weather_enabled(interaction.guild.id, True)
        log.info(
            "Guild %s enabled weather alerts by %s",
            interaction.guild.id,
            interaction.user,
        )
        override = storage.get_weather_channel_override(interaction.guild.id)
        where = (
            f"<#{channel_id}> (weather override)"
            if override is not None
            else f"<#{channel_id}> (default channel)"
        )
        await interaction.response.send_message(
            f"Weather alerts enabled. Rain/thunder in the next {weather_alert_window_phrase()} "
            f"at Texas A&M main campus will be posted in {where}.",
            ephemeral=True,
        )

    @weather_enable.error
    async def weather_enable_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        await send_manage_guild_error(interaction, error, "weather enable")

    @weather.command(
        name="channel",
        description="Set a weather alert channel (overrides the UOD channel)",
    )
    @app_commands.describe(
        channel="Text channel where weather alerts will be posted"
    )
    @bot_manager_check()
    async def weather_channel(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
    ) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "This command can only be used in a server.",
                ephemeral=True,
            )
            return

        _ok, message = set_weather_alert_channel(
            interaction.guild, channel, interaction.user
        )
        await interaction.response.send_message(message, ephemeral=True)

    @weather_channel.error
    async def weather_channel_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        await send_manage_guild_error(interaction, error, "weather channel")

    @weather.command(
        name="show",
        description="Show campus weather outlook and a nearby rain/thunder radar loop",
    )
    async def weather_show(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)

        try:
            threat = await fetch_weather_threat()
        except Exception:
            log.exception("Failed to fetch weather for /weather show")
            await interaction.followup.send(
                "Could not reach the National Weather Service right now.",
                ephemeral=True,
            )
            return

        map_bytes: bytes | None = None
        try:
            map_bytes = await fetch_radar_map_gif()
        except Exception:
            log.exception("Failed to build radar GIF for /weather show")

        # Keep the embed text-only so widen_embed can set width. Discord sizes
        # embeds with set_image to the image (often ~400px), which made /weather
        # show narrower than other panels; attach the GIF as a normal file instead.
        embed = build_weather_show_embed(threat=threat, include_map_image=False)
        if map_bytes:
            file = discord.File(BytesIO(map_bytes), filename="radar.gif")
            await interaction.followup.send(
                ephemeral=True,
                embed=embed,
                file=file,
            )
            return

        await interaction.followup.send(
            "_Radar loop unavailable right now._",
            ephemeral=True,
            embed=embed,
        )

    @weather.command(
        name="subscribe",
        description="DM me when rain/thunder is forecast for campus (global across servers)",
    )
    @app_commands.describe(
        enabled="True to subscribe to weather alert DMs, false to unsubscribe"
    )
    async def weather_subscribe(
        self,
        interaction: discord.Interaction,
        enabled: bool,
    ) -> None:
        user = interaction.user
        if not enabled:
            was_subscribed = storage.is_weather_subscriber(user.id)
            storage.set_weather_subscriber(user.id, False)
            log.info("User %s unsubscribed from weather DMs", user)
            await interaction.response.send_message(
                "You will no longer receive weather alert DMs."
                if was_subscribed
                else "You were not subscribed to weather alert DMs.",
                ephemeral=True,
            )
            return

        if storage.is_weather_subscriber(user.id):
            await interaction.response.send_message(
                "You are already subscribed to weather alert DMs.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        if interaction.guild is not None and not await can_dm_user(user):
            await interaction.followup.send(
                "I can't DM you. Enable **Allow direct messages from server members** "
                "in Discord Privacy Settings (for a server we share), then try again.",
                ephemeral=True,
            )
            return

        storage.set_weather_subscriber(user.id, True)
        log.info("User %s subscribed to weather DMs", user)
        await interaction.followup.send(
            "Subscribed. When rain or thunder is forecast for Texas A&M main campus "
            f"in the next {weather_alert_window_phrase()}, I'll DM you an alert. "
            "This applies across all "
            "servers that use CadetHelper. Use `/weather subscribe false` or "
            "`/subscriptions` to stop.",
            ephemeral=True,
        )

    @weather.command(
        name="daily",
        description="Choose which weekdays allow automatic weather change alerts",
    )
    @bot_manager_check()
    async def weather_daily(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "This command can only be used in a server.",
                ephemeral=True,
            )
            return

        if storage.get_weather_channel(interaction.guild.id) is None:
            await interaction.response.send_message(
                "Set a default or weather alert channel with `/setup` before "
                "configuring daily days.",
                ephemeral=True,
            )
            return

        days = storage.get_weather_daily_days(interaction.guild.id)
        view = DailyDaysView(
            guild_id=interaction.guild.id,
            user_id=interaction.user.id,
            kind="weather",
        )
        await interaction.response.send_message(
            embed=daily_days_embed(interaction.guild, days, kind="weather"),
            view=view,
            ephemeral=True,
        )

    @weather_daily.error
    async def weather_daily_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        await send_manage_guild_error(interaction, error, "weather daily")

    @weather.command(
        name="auto",
        description="Schedule auto weather posts by day and time (Central Time)",
    )
    @bot_manager_check()
    async def weather_auto(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "This command can only be used in a server.",
                ephemeral=True,
            )
            return

        if storage.get_weather_channel(interaction.guild.id) is None:
            await interaction.response.send_message(
                "Set a default or weather alert channel with `/setup` before "
                "configuring auto schedules.",
                ephemeral=True,
            )
            return

        view = AutoScheduleView(
            guild_id=interaction.guild.id,
            user_id=interaction.user.id,
            kind="weather",
        )
        await interaction.response.send_message(
            embed=auto_schedules_embed(interaction.guild, kind="weather"),
            view=view,
            ephemeral=True,
        )

    @weather_auto.error
    async def weather_auto_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        await send_manage_guild_error(interaction, error, "weather auto")

    @app_commands.command(
        name="weather_alert",
        description="Post a campus weather alert to this server's alert channel (like auto)",
    )
    @app_commands.describe(
        channel=(
            "Optional text channel to post in (defaults to this server's "
            "weather/default channel)"
        ),
    )
    @bot_manager_check()
    async def weather_alert_command(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | None = None,
    ) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "This command can only be used in a server.",
                ephemeral=True,
            )
            return

        if channel is not None:
            if channel.guild.id != interaction.guild.id:
                await interaction.response.send_message(
                    "Please choose a text channel in this server.",
                    ephemeral=True,
                )
                return
            if not bot_can_post(interaction.guild, channel):
                await interaction.response.send_message(
                    f"I need **Send Messages** and **Embed Links** in "
                    f"{channel.mention}. Fix my permissions and try again.",
                    ephemeral=True,
                )
                return
            channel_id = channel.id
        else:
            channel_id = storage.get_weather_channel(interaction.guild.id)
            if channel_id is None:
                await interaction.response.send_message(
                    "Set a default or weather alert channel with `/setup` first "
                    "(or `/weather channel`), or pass a `channel` option.",
                    ephemeral=True,
                )
                return

        await interaction.response.defer(ephemeral=True)

        try:
            threat = await fetch_weather_threat()
        except Exception:
            log.exception("Failed to fetch weather for /weather_alert")
            await interaction.followup.send(
                "Could not reach weather sources right now. Try again later.",
                ephemeral=True,
            )
            return

        summary = str(threat.get("summary") or "Campus weather alert")

        gif_bytes: bytes | None = None
        try:
            gif_bytes = await fetch_radar_map_gif()
        except Exception:
            log.exception("Failed to build radar GIF for /weather_alert")

        posted = await send_weather_to_channel(
            channel_id,
            summary,
            retrieved_at=threat.get("retrieved_at"),
            flag=threat.get("flag"),
            temp_high=threat.get("temp_high"),
            temp_low=threat.get("temp_low"),
            pop_max=threat.get("pop_max"),
            pop_min=threat.get("pop_min"),
            expected_text=threat.get("expected_text"),
            gif_bytes=gif_bytes,
        )
        log.info(
            "Manual weather alert by %s in guild %s channel %s ok=%s kinds=%s",
            interaction.user,
            interaction.guild.id,
            channel_id,
            posted is not None,
            threat.get("kinds") or [],
        )
        if posted:
            await interaction.followup.send(
                f"Weather alert posted in <#{channel_id}>"
                + (" with radar GIF." if gif_bytes else " (radar GIF unavailable)."),
                ephemeral=True,
            )
        else:
            await interaction.followup.send(
                f"Failed to post in <#{channel_id}>. Check my Send Messages and "
                "Embed Links permissions there.",
                ephemeral=True,
            )

    @weather_alert_command.error
    async def weather_alert_command_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        await send_manage_guild_error(interaction, error, "weather_alert")


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(WeatherCog(bot))
