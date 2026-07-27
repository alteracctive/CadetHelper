"""Utility slash commands: /ping, /link, /uptime."""

from __future__ import annotations

import time
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands

from config import AGGIE_MAROON, CENTRAL_TZ
from embeds import widen_embed

_CADETS_PAGE_URL = "https://cadets.tamu.edu/"
_CADETS_APP_URL = "https://corpsapps.tamu.edu/"


def _format_uptime(seconds: float) -> str:
    total = max(0, int(seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days} day{'s' if days != 1 else ''}")
    if hours or days:
        parts.append(f"{hours} hour{'s' if hours != 1 else ''}")
    if minutes or hours or days:
        parts.append(f"{minutes} minute{'s' if minutes != 1 else ''}")
    parts.append(f"{secs} second{'s' if secs != 1 else ''}")
    return ", ".join(parts)


class UtilityCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._started_mono = time.monotonic()
        self._started_at = datetime.now(timezone.utc)

    @app_commands.command(
        name="ping",
        description="Check whether CadetHelper is online and measure latency",
    )
    async def ping_command(self, interaction: discord.Interaction) -> None:
        ws_ms = round(self.bot.latency * 1000)
        started = time.perf_counter()
        await interaction.response.send_message(
            "Pinging…",
            ephemeral=True,
        )
        rtt_ms = round((time.perf_counter() - started) * 1000)

        embed = widen_embed(
            discord.Embed(
                title="Pong",
                description=(
                    f"WebSocket: **{ws_ms} ms**\n"
                    f"Round-trip: **{rtt_ms} ms**"
                ),
                color=AGGIE_MAROON,
            )
        )
        await interaction.edit_original_response(content=None, embed=embed)

    @app_commands.command(
        name="link",
        description="Show Corps of Cadets website and apps links",
    )
    async def link_command(self, interaction: discord.Interaction) -> None:
        embed = widen_embed(
            discord.Embed(
                title="Corps Links",
                description=(
                    f"**Cadets page:** {_CADETS_PAGE_URL}\n"
                    f"**Cadets app:** {_CADETS_APP_URL}"
                ),
                color=AGGIE_MAROON,
            )
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(
        name="uptime",
        description="Show how long CadetHelper has been online",
    )
    async def uptime_command(self, interaction: discord.Interaction) -> None:
        elapsed = time.monotonic() - self._started_mono
        started = self._started_at.astimezone(CENTRAL_TZ).strftime("%Y-%m-%d %H:%M:%S")
        embed = widen_embed(
            discord.Embed(
                title="Uptime",
                description=(
                    f"Online for **{_format_uptime(elapsed)}**\n"
                    f"Started: **{started}**"
                ),
                color=AGGIE_MAROON,
            )
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(UtilityCog(bot))
