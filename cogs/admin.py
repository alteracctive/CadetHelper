"""Admin slash commands: setup."""

from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from cogs.errors import send_manage_guild_error
from views import SetupPanelView, setup_embed


class AdminCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(
        name="setup",
        description="Open the CadetHelper setup panel to choose UOD and weather channels",
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def setup_command(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "This command can only be used in a server.",
                ephemeral=True,
            )
            return

        view = SetupPanelView(
            user_id=interaction.user.id,
            guild_id=interaction.guild.id,
        )
        await interaction.response.send_message(
            embed=setup_embed(interaction.guild),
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


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AdminCog(bot))
