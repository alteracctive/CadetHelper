"""Utility slash commands: /ping."""

from __future__ import annotations

import time

import discord
from discord import app_commands
from discord.ext import commands

from config import AGGIE_MAROON
from embeds import widen_embed


class UtilityCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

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


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(UtilityCog(bot))
