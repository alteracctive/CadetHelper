"""UOD slash commands: help, /uod subcommands, and /uod_forced."""

from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

import storage
from cogs.errors import bot_manager_check, send_manage_guild_error
from config import log
from posting import (
    bot_can_post,
    broadcast_uod,
    can_dm_user,
    send_uod_to_channel,
    set_alert_channel,
    set_uod_alert_channel,
)
from uod import build_uod_embed, fetch_uod
from cogs.polling import apply_uod_activity_override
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
        name="subscribe",
        description="DM me when UOD differs from the first of the day (7 AM CT; global)",
    )
    @app_commands.describe(
        enabled="True to subscribe to UOD change DMs, false to unsubscribe"
    )
    async def uod_subscribe(
        self,
        interaction: discord.Interaction,
        enabled: bool,
    ) -> None:
        user = interaction.user
        if not enabled:
            was_subscribed = storage.is_uod_subscriber(user.id)
            storage.set_uod_subscriber(user.id, False)
            log.info("User %s unsubscribed from UOD DMs", user)
            await interaction.response.send_message(
                "You will no longer receive UOD change DMs."
                if was_subscribed
                else "You were not subscribed to UOD change DMs.",
                ephemeral=True,
            )
            return

        if storage.is_uod_subscriber(user.id):
            await interaction.response.send_message(
                "You are already subscribed to UOD change DMs.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        # Already chatting in a DM with the bot — no probe needed.
        if interaction.guild is not None and not await can_dm_user(user):
            await interaction.followup.send(
                "I can't DM you. Enable **Allow direct messages from server members** "
                "in Discord Privacy Settings (for a server we share), then try again.",
                ephemeral=True,
            )
            return

        storage.set_uod_subscriber(user.id, True)
        log.info("User %s subscribed to UOD DMs", user)
        await interaction.followup.send(
            "Subscribed. When the Corps Uniform of the Day **changes from the "
            "first UOD of the day** (day starts 7:00 AM CT), I'll DM you. "
            "This applies across all servers that use CadetHelper. "
            "Use `/uod subscribe false` or `/subscriptions` to stop.",
            ephemeral=True,
        )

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
        description="Choose which weekdays allow automatic UOD change alerts",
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
    @app_commands.describe(
        channel=(
            "Optional text channel for this server's change alert "
            "(defaults to this server's UOD/default channel; other servers still fan out)"
        ),
    )
    @bot_manager_check()
    async def uod_forced_command(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | None = None,
    ) -> None:
        await interaction.response.defer(ephemeral=True)

        if channel is not None:
            if interaction.guild is None:
                await interaction.followup.send(
                    "Choose a channel while running this command in a server.",
                    ephemeral=True,
                )
                return
            if channel.guild.id != interaction.guild.id:
                await interaction.followup.send(
                    "Please choose a text channel in this server.",
                    ephemeral=True,
                )
                return
            if not bot_can_post(interaction.guild, channel):
                await interaction.followup.send(
                    f"I need **Send Messages** and **Embed Links** in "
                    f"{channel.mention}. Fix my permissions and try again.",
                    ephemeral=True,
                )
                return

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

        storage.ensure_first_uod_of_day(src, title)
        retrieved_at = storage.set_last_uod(src, title)
        log.info(
            "Force UOD update by %s: %s (%s) changed=%s channel=%s",
            interaction.user,
            title,
            src,
            changed,
            channel.id if channel is not None else None,
        )

        result_embed = build_uod_embed(
            title,
            src,
            heading="🪖 Uniform of the Day",
            retrieved_at=retrieved_at,
        )
        if changed:
            await apply_uod_activity_override(self.bot, title)
            if channel is not None:
                ok = await send_uod_to_channel(
                    channel.id,
                    title,
                    src,
                    retrieved_at=retrieved_at,
                )
                sent = await broadcast_uod(
                    title,
                    src,
                    retrieved_at=retrieved_at,
                    exclude_guild_id=interaction.guild.id,
                )
                if ok:
                    sent += 1
                    await interaction.followup.send(
                        f"Updated stored UOD to **{title}** "
                        f"(changed; posted in {channel.mention}"
                        f"{f' and {sent - 1} other alert channel(s)' if sent > 1 else ''}).",
                        ephemeral=True,
                        embed=result_embed,
                    )
                else:
                    await interaction.followup.send(
                        f"Updated stored UOD to **{title}** "
                        f"(changed; failed to post in {channel.mention}"
                        f"{f'; posted to {sent} other alert channel(s)' if sent else ''}). "
                        "Check my permissions there.",
                        ephemeral=True,
                        embed=result_embed,
                    )
            else:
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
