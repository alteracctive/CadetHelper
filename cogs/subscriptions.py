"""Personal subscription management (usable in DMs and servers)."""

from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from views import SubscriptionsPanelView, subscriptions_embed


class SubscriptionsCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(
        name="subscriptions",
        description="Manage your personal UOD, weather, and bus DM subscriptions",
    )
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    @app_commands.allowed_installs(guilds=True, users=True)
    async def subscriptions_command(self, interaction: discord.Interaction) -> None:
        view = SubscriptionsPanelView(user_id=interaction.user.id)
        await interaction.response.send_message(
            embed=subscriptions_embed(interaction.user.id),
            view=view,
            ephemeral=True,
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(SubscriptionsCog(bot))
