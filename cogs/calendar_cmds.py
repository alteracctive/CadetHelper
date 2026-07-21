"""Corps calendar slash commands."""

from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

import storage
from cogs.errors import bot_manager_check, send_manage_guild_error
from config import log
from views import CalendarAdminPanelView, CalendarPanelView


class CalendarCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(
        name="calendar",
        description="Browse Corps of Cadets events by month and day",
    )
    async def calendar_command(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild.id if interaction.guild else None
        try:
            embed, view = await CalendarPanelView.open_current_month(
                user_id=interaction.user.id,
                guild_id=guild_id,
            )
        except Exception:
            log.exception("Failed to open /calendar")
            await interaction.followup.send(
                "Could not reach the Corps events calendar right now.",
                ephemeral=True,
            )
            return

        await interaction.followup.send(embed=embed, view=view, ephemeral=True)

    @app_commands.command(
        name="calendar_forced",
        description="Invalidate cached Corps calendar months so the next view re-fetches",
    )
    @bot_manager_check()
    async def calendar_forced_command(self, interaction: discord.Interaction) -> None:
        count = storage.invalidate_calendar_cache()
        log.info(
            "Calendar cache invalidated (%s month(s)) by %s",
            count,
            interaction.user,
        )
        if count == 0:
            message = (
                "No cached calendar months to invalidate. "
                "The next `/calendar` view will fetch from the Corps site."
            )
        else:
            message = (
                f"Marked **{count}** cached calendar month"
                f"{'' if count == 1 else 's'} stale. "
                "The next `/calendar` request for those months will refresh "
                "from the Corps events site."
            )
        await interaction.response.send_message(message, ephemeral=True)

    @calendar_forced_command.error
    async def calendar_forced_command_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        await send_manage_guild_error(interaction, error, "calendar_forced")

    @app_commands.command(
        name="calendar_admin",
        description="Add, edit, or remove events on this server's calendar",
    )
    @bot_manager_check()
    async def calendar_admin_command(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "This command can only be used in a server.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        try:
            embed, view = await CalendarAdminPanelView.open_current(
                guild_id=interaction.guild.id,
                user_id=interaction.user.id,
            )
        except Exception:
            log.exception("Failed to open /calendar_admin")
            await interaction.followup.send(
                "Could not load the calendar admin panel right now.",
                ephemeral=True,
            )
            return

        await interaction.followup.send(embed=embed, view=view, ephemeral=True)

    @calendar_admin_command.error
    async def calendar_admin_command_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        await send_manage_guild_error(interaction, error, "calendar_admin")


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(CalendarCog(bot))
