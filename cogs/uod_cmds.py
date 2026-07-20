"""UOD slash commands: help, /uod subcommands, and /uod_forced."""

from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

import storage
from cogs.errors import send_manage_guild_error
from config import AGGIE_MAROON, log
from posting import broadcast_uod, set_alert_channel
from uod import build_uod_embed, fetch_uod
from views import (
    AutoScheduleView,
    DailyDaysView,
    auto_schedules_embed,
    daily_days_embed,
)


class UodCog(commands.Cog):
    uod = app_commands.Group(
        name="uod",
        description="Uniform of the Day commands",
    )

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(
        name="help",
        description="List CadetHelper commands",
    )
    async def help_command(self, interaction: discord.Interaction) -> None:
        embed = discord.Embed(
            title="CadetHelper help",
            color=AGGIE_MAROON,
        )
        embed.add_field(
            name="Anyone",
            value=(
                "`/help` — this message\n"
                "`/ping` — check bot latency\n"
                "`/uod show` — show current UOD (private to you)\n"
                "`/uod announce` — post current UOD in this channel\n"
                "`/weather show` — weather settings + radar map near campus"
            ),
            inline=False,
        )
        embed.add_field(
            name="Admins (Manage Server)",
            value=(
                "`/setup` — choose UOD and optional weather alert channels\n"
                "`/uod channel channel:` — quickly set the UOD alert channel\n"
                "`/uod daily` — choose which weekdays allow auto UOD posts\n"
                "`/uod auto` — schedule auto UOD times (Central Time)\n"
                "`/uod_forced` — fetch live UOD from the Corps site and update storage\n"
                "`/weather enable enabled:` — turn campus weather alerts on or off\n"
                "`/weather channel` — set a weather channel override"
            ),
            inline=False,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @uod.command(
        name="show",
        description="Show the currently stored Uniform of the Day (private; no live fetch)",
    )
    async def uod_show(self, interaction: discord.Interaction) -> None:
        stored = storage.get_last_uod()
        if stored is None:
            await interaction.response.send_message(
                "No UOD is stored yet. Wait for the next automatic check, "
                "or ask an admin to run `/uod_forced`.",
                ephemeral=True,
            )
            return

        embed = build_uod_embed(
            stored["title"],
            stored["src"],
            heading="🪖 Uniform of the Day",
            retrieved_at=stored.get("retrieved_at"),
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @uod.command(
        name="announce",
        description="Post the currently stored Uniform of the Day to this channel",
    )
    async def uod_announce(self, interaction: discord.Interaction) -> None:
        stored = storage.get_last_uod()
        if stored is None:
            await interaction.response.send_message(
                "No UOD is stored yet. Wait for the next automatic check, "
                "or ask an admin to run `/uod_forced`.",
                ephemeral=True,
            )
            return

        embed = build_uod_embed(
            stored["title"],
            stored["src"],
            heading="🪖 Uniform of the Day",
            retrieved_at=stored.get("retrieved_at"),
        )
        await interaction.response.send_message(embed=embed)

    @uod.command(
        name="channel",
        description="Quickly change the channel used for UOD change alerts",
    )
    @app_commands.describe(
        channel="Text channel where Uniform of the Day updates will be posted"
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def uod_channel(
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

        _ok, message = set_alert_channel(
            interaction.guild, channel, interaction.user
        )
        await interaction.response.send_message(message, ephemeral=True)

    @uod_channel.error
    async def uod_channel_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        await send_manage_guild_error(interaction, error, "uod channel")

    @uod.command(
        name="daily",
        description="Choose which days of the week can receive scheduled auto UOD posts",
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def uod_daily(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "This command can only be used in a server.",
                ephemeral=True,
            )
            return

        if storage.get_guild_channel(interaction.guild.id) is None:
            await interaction.response.send_message(
                "Set an alert channel with `/setup` before configuring daily days.",
                ephemeral=True,
            )
            return

        days = storage.get_daily_days(interaction.guild.id)
        view = DailyDaysView(
            guild_id=interaction.guild.id, user_id=interaction.user.id
        )
        await interaction.response.send_message(
            embed=daily_days_embed(interaction.guild, days),
            view=view,
            ephemeral=True,
        )

    @uod_daily.error
    async def uod_daily_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        await send_manage_guild_error(interaction, error, "uod daily")

    @uod.command(
        name="auto",
        description="Schedule auto UOD posts by day and time (Central Time)",
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def uod_auto(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "This command can only be used in a server.",
                ephemeral=True,
            )
            return

        if storage.get_guild_channel(interaction.guild.id) is None:
            await interaction.response.send_message(
                "Set an alert channel with `/setup` before configuring auto schedules.",
                ephemeral=True,
            )
            return

        view = AutoScheduleView(
            guild_id=interaction.guild.id,
            user_id=interaction.user.id,
        )
        await interaction.response.send_message(
            embed=auto_schedules_embed(interaction.guild),
            view=view,
            ephemeral=True,
        )

    @uod_auto.error
    async def uod_auto_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        await send_manage_guild_error(interaction, error, "uod auto")

    @app_commands.command(
        name="uod_forced",
        description="Fetch the live UOD from the Corps site and update stored value",
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def uod_forced_command(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)

        try:
            uod = await fetch_uod()
        except Exception:
            log.exception("Failed to force-fetch UOD")
            await interaction.followup.send(
                "Failed to fetch UOD from the Corps site. Try again later.",
                ephemeral=True,
            )
            return

        if not uod:
            await interaction.followup.send(
                "Could not find the UOD image on the Corps page.",
                ephemeral=True,
            )
            return

        src, title = uod["src"], uod["title"]
        previous = storage.get_last_uod()
        changed = previous is None or previous["src"] != src

        retrieved_at = storage.set_last_uod(src, title)
        log.info(
            "Force UOD update by %s: %s (%s) changed=%s",
            interaction.user,
            title,
            src,
            changed,
        )

        result_embed = build_uod_embed(
            title,
            src,
            heading="🪖 Uniform of the Day",
            retrieved_at=retrieved_at,
        )
        if changed:
            sent = await broadcast_uod(title, src, retrieved_at=retrieved_at)
            await interaction.followup.send(
                f"Updated stored UOD to **{title}** "
                f"(changed; posted to {sent} alert channel(s)).",
                ephemeral=True,
                embed=result_embed,
            )
        else:
            await interaction.followup.send(
                f"Fetched live UOD — still **{title}** (no change; alerts not re-sent).",
                ephemeral=True,
                embed=result_embed,
            )

    @uod_forced_command.error
    async def uod_forced_command_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        await send_manage_guild_error(interaction, error, "uod_forced")


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(UodCog(bot))
