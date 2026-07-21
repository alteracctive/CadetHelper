"""UOD slash commands: help, /uod subcommands, and /uod_forced."""

from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

import storage
from cogs.errors import bot_manager_check, send_manage_guild_error
from config import log
from posting import broadcast_uod, set_alert_channel, set_uod_alert_channel
from uod import build_uod_embed, fetch_uod
from views import (
    AutoScheduleView,
    DailyDaysView,
    HelpPanelView,
    auto_schedules_embed,
    daily_days_embed,
    help_embed,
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
        await interaction.response.send_message(
            embed=help_embed("general"),
            view=HelpPanelView(user_id=interaction.user.id),
            ephemeral=True,
        )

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
        description="Set a UOD alert channel override (or the default if none is set)",
    )
    @app_commands.describe(
        channel="Text channel where Uniform of the Day updates will be posted"
    )
    @bot_manager_check()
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

        # If no default channel yet, set default; otherwise set UOD override.
        if storage.get_default_channel(interaction.guild.id) is None:
            _ok, message = set_alert_channel(
                interaction.guild, channel, interaction.user
            )
        else:
            _ok, message = set_uod_alert_channel(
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
        name="change",
        description="Turn UOD change alerts on or off for this server",
    )
    @app_commands.describe(
        enabled="True to post when the Uniform of the Day changes, false to skip"
    )
    @bot_manager_check()
    async def uod_change(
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
            storage.set_uod_change_enabled(interaction.guild.id, False)
            log.info(
                "Guild %s disabled UOD change alerts by %s",
                interaction.guild.id,
                interaction.user,
            )
            await interaction.response.send_message(
                "UOD change alerts disabled for this server. "
                "Scheduled auto posts and manual commands are unchanged.",
                ephemeral=True,
            )
            return

        channel_id = storage.get_uod_channel(interaction.guild.id)
        if channel_id is None:
            await interaction.response.send_message(
                "Set a default or UOD alert channel with `/setup` first.",
                ephemeral=True,
            )
            return

        storage.set_uod_change_enabled(interaction.guild.id, True)
        log.info(
            "Guild %s enabled UOD change alerts by %s",
            interaction.guild.id,
            interaction.user,
        )
        await interaction.response.send_message(
            f"UOD change alerts enabled. When the Corps Uniform of the Day "
            f"image changes, it will be posted in <#{channel_id}>.",
            ephemeral=True,
        )

    @uod_change.error
    async def uod_change_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        await send_manage_guild_error(interaction, error, "uod change")

    @uod.command(
        name="daily",
        description="Choose which days of the week can receive scheduled auto UOD posts",
    )
    @bot_manager_check()
    async def uod_daily(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "This command can only be used in a server.",
                ephemeral=True,
            )
            return

        if storage.get_uod_channel(interaction.guild.id) is None:
            await interaction.response.send_message(
                "Set a default or UOD alert channel with `/setup` before configuring daily days.",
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
    @bot_manager_check()
    async def uod_auto(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "This command can only be used in a server.",
                ephemeral=True,
            )
            return

        if storage.get_uod_channel(interaction.guild.id) is None:
            await interaction.response.send_message(
                "Set a default or UOD alert channel with `/setup` before configuring auto schedules.",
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
    @bot_manager_check()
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
