"""Weather slash commands: change toggle, channel override, and show."""

from __future__ import annotations

from io import BytesIO

import discord
from discord import app_commands
from discord.ext import commands

import storage
from cogs.errors import bot_manager_check, send_manage_guild_error
from config import log
from posting import set_weather_alert_channel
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
        name="change",
        description="Turn campus rain/thunder alerts on or off for this server",
    )
    @app_commands.describe(enabled="True to enable weather alerts, false to disable")
    @bot_manager_check()
    async def weather_change(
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
            f"Weather alerts enabled. Rain/thunder in the next 2 hours "
            f"at Texas A&M main campus will be posted in {where}.",
            ephemeral=True,
        )

    @weather_change.error
    async def weather_change_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        await send_manage_guild_error(interaction, error, "weather change")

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
        if interaction.guild is None:
            await interaction.response.send_message(
                "This command can only be used in a server.",
                ephemeral=True,
            )
            return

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


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(WeatherCog(bot))
