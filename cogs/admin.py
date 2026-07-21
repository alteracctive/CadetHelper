"""Admin slash commands: setup and sleeptime."""

from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

import storage
from cogs.errors import bot_manager_check, send_manage_guild_error
from views import SetupPanelView, SleepTimeView, setup_embed, sleeptime_embed


class AdminCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(
        name="setup",
        description="Open the CadetHelper setup wizard (channels, UOD, weather, bot admins)",
    )
    @bot_manager_check()
    async def setup_command(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "This command can only be used in a server.",
                ephemeral=True,
            )
            return

        view = SetupPanelView.from_interaction(interaction, step="admins")
        await interaction.response.send_message(
            embed=setup_embed(interaction.guild, step="admins"),
            view=view,
            ephemeral=True,
        )

    @setup_command.error
    async def setup_command_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        await send_manage_guild_error(interaction, error, "setup")

    @app_commands.command(
        name="sleeptime",
        description=(
            "Set quiet hours when automatic UOD and weather alerts are skipped "
            "(Central Time)"
        ),
    )
    @bot_manager_check()
    async def sleeptime_command(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "This command can only be used in a server.",
                ephemeral=True,
            )
            return

        if storage.get_default_channel(interaction.guild.id) is None:
            await interaction.response.send_message(
                "Set a default alert channel with `/setup` before configuring sleeptime.",
                ephemeral=True,
            )
            return

        view = SleepTimeView(
            guild_id=interaction.guild.id,
            user_id=interaction.user.id,
        )
        await interaction.response.send_message(
            embed=sleeptime_embed(interaction.guild),
            view=view,
            ephemeral=True,
        )

    @sleeptime_command.error
    async def sleeptime_command_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        await send_manage_guild_error(interaction, error, "sleeptime")


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AdminCog(bot))
