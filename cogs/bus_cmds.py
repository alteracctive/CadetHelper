"""Aggie Spirit bus DM subscription, live lookup, and /bus_forced."""

from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from bus import get_routes
from cogs.errors import bot_manager_check, send_manage_guild_error
from config import BUS_MAX_SUBSCRIPTIONS_PER_USER, log
from posting import can_dm_user
from views import (
    BusEtaView,
    BusMapView,
    BusSubscribeView,
    BusUnsubscribeView,
    bus_eta_panel_embed,
    bus_map_panel_embed,
    bus_subscribe_embed,
    bus_unsubscribe_embed,
)
import storage


class BusCog(commands.Cog):
    bus = app_commands.Group(
        name="bus",
        description="Aggie Spirit bus ETAs, live map, and DM subscriptions",
    )

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def _load_routes_ephemeral(
        self,
        interaction: discord.Interaction,
    ) -> list | None:
        await interaction.response.defer(ephemeral=True)
        try:
            routes = await get_routes()
        except Exception:
            log.exception("Failed to load Aggie Spirit routes")
            await interaction.followup.send(
                "Could not load Aggie Spirit routes right now. Try again later.",
                ephemeral=True,
            )
            return None
        if not routes:
            await interaction.followup.send(
                "No Aggie Spirit routes are available right now.",
                ephemeral=True,
            )
            return None
        return routes

    @bus.command(
        name="eta",
        description="Check the next 3 Aggie Spirit ETAs at a stop right now",
    )
    async def bus_eta(self, interaction: discord.Interaction) -> None:
        routes = await self._load_routes_ephemeral(interaction)
        if routes is None:
            return
        view = BusEtaView(user_id=interaction.user.id, routes=routes)
        await interaction.followup.send(
            embed=bus_eta_panel_embed(view),
            view=view,
            ephemeral=True,
        )

    @bus.command(
        name="map",
        description="See live Aggie Spirit bus positions on a route map",
    )
    async def bus_map(self, interaction: discord.Interaction) -> None:
        routes = await self._load_routes_ephemeral(interaction)
        if routes is None:
            return
        view = BusMapView(user_id=interaction.user.id, routes=routes)
        await interaction.followup.send(
            embed=bus_map_panel_embed(view),
            view=view,
            ephemeral=True,
        )

    @bus.command(
        name="subscribe",
        description="DM me Aggie Spirit ETAs at a chosen stop, days, and time",
    )
    async def bus_subscribe(self, interaction: discord.Interaction) -> None:
        existing = storage.get_bus_subscriptions_for_user(interaction.user.id)
        if len(existing) >= BUS_MAX_SUBSCRIPTIONS_PER_USER:
            await interaction.response.send_message(
                f"You already have {BUS_MAX_SUBSCRIPTIONS_PER_USER} bus "
                "subscriptions. Remove one with `/bus unsubscribe` first.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        if interaction.guild is not None and not await can_dm_user(interaction.user):
            await interaction.followup.send(
                "I can't DM you. Open your privacy settings so server members "
                "can message you, then try `/bus subscribe` again.",
                ephemeral=True,
            )
            return

        try:
            routes = await get_routes()
        except Exception:
            log.exception("Failed to load Aggie Spirit routes for subscribe")
            await interaction.followup.send(
                "Could not load Aggie Spirit routes right now. Try again later.",
                ephemeral=True,
            )
            return

        if not routes:
            await interaction.followup.send(
                "No Aggie Spirit routes are available right now.",
                ephemeral=True,
            )
            return

        view = BusSubscribeView(user_id=interaction.user.id, routes=routes)
        await interaction.followup.send(
            embed=bus_subscribe_embed(view),
            view=view,
            ephemeral=True,
        )

    @bus.command(
        name="unsubscribe",
        description="Remove an Aggie Spirit bus ETA DM subscription",
    )
    async def bus_unsubscribe(self, interaction: discord.Interaction) -> None:
        existing = storage.get_bus_subscriptions_for_user(interaction.user.id)
        if not existing:
            await interaction.response.send_message(
                "You have no bus subscriptions.",
                ephemeral=True,
            )
            return

        view = BusUnsubscribeView(user_id=interaction.user.id)
        await interaction.response.send_message(
            embed=bus_unsubscribe_embed(interaction.user.id),
            view=view,
            ephemeral=True,
        )

    @app_commands.command(
        name="bus_forced",
        description="Clear Aggie Spirit route/stop/map caches and re-fetch routes",
    )
    @bot_manager_check()
    async def bus_forced_command(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)

        cleared = storage.clear_bus_caches()
        try:
            routes = await get_routes(force_refresh=True)
        except Exception:
            log.exception("Failed to force-refresh Aggie Spirit routes")
            await interaction.followup.send(
                "Cleared bus caches, but could not re-fetch Aggie Spirit routes. "
                "Try again later; the next `/bus` command will retry.",
                ephemeral=True,
            )
            return

        log.info(
            "Bus caches refreshed by %s: routes=%s patterns_cleared=%s "
            "maps_removed=%s route_count=%s",
            interaction.user,
            cleared["routes_cleared"],
            cleared["patterns_cleared"],
            cleared["maps_removed"],
            len(routes),
        )
        maps = cleared["maps_removed"]
        map_bit = (
            ""
            if maps == 0
            else (
                f", {maps} map file"
                if maps == 1
                else f", {maps} map files"
            )
        )
        await interaction.followup.send(
            f"Cleared Aggie Spirit caches "
            f"(route list, stop/path data{map_bit}) and re-fetched "
            f"**{len(routes)}** route"
            f"{'' if len(routes) == 1 else 's'}. "
            "Stop and map caches refill the next time someone opens a route.",
            ephemeral=True,
        )

    @bus_forced_command.error
    async def bus_forced_command_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        await send_manage_guild_error(interaction, error, "bus_forced")


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(BusCog(bot))
