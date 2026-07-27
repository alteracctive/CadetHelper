"""Lifecycle events: ready, guild join/remove, slash-command sync."""

from __future__ import annotations

import discord
from discord.ext import commands

import storage
from cogs.errors import guild_interaction_gate
from config import AGGIE_MAROON, log
from embeds import widen_embed
from ephemeral_ttl import install_ephemeral_idle_dismiss


async def sync_app_commands(
    bot: commands.Bot,
    *,
    guild: discord.Guild | None = None,
) -> None:
    """Push slash commands to guilds only (instant). Clears globals to avoid duplicates."""
    if guild is not None:
        bot.tree.copy_global_to(guild=guild)
        synced = await bot.tree.sync(guild=guild)
        names = ", ".join(sorted(c.name for c in synced))
        log.info(
            "Synced %s command(s) to guild %s (%s): %s",
            len(synced),
            guild.name,
            guild.id,
            names,
        )
        return

    # Dual global+guild registration makes every command appear twice in Discord.
    # Keep guild sync only; wipe any previously published global commands.
    if bot.application_id is not None:
        await bot.http.bulk_upsert_global_commands(bot.application_id, [])
        log.info("Cleared global application commands (guild sync only)")

    for g in bot.guilds:
        bot.tree.copy_global_to(guild=g)
        synced = await bot.tree.sync(guild=g)
        names = ", ".join(sorted(c.name for c in synced))
        log.info(
            "Synced %s command(s) to guild %s (%s): %s",
            len(synced),
            g.name,
            g.id,
            names,
        )


class LifecycleCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        # Tree-level gate for setup / interactions_enabled (idempotent re-assign).
        bot.tree.interaction_check = guild_interaction_gate

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        log.info(
            "Logged in as %s (id=%s)",
            self.bot.user,
            self.bot.user.id if self.bot.user else "?",
        )
        for guild in self.bot.guilds:
            try:
                storage.touch_guild(guild.id, guild.name)
            except OSError:
                log.exception(
                    "Failed to refresh guild file for %s (%s)",
                    guild.name,
                    guild.id,
                )
        try:
            await sync_app_commands(self.bot)
        except Exception:
            log.exception("Failed to sync application commands")

        try:
            await self.bot.change_presence(
                activity=discord.Activity(
                    type=discord.ActivityType.watching,
                    name="/help",
                )
            )
        except discord.HTTPException:
            log.exception("Failed to set presence")

        polling = self.bot.get_cog("PollingCog")
        if polling is not None:
            polling.start_loops()

    @commands.Cog.listener()
    async def on_guild_join(self, guild: discord.Guild) -> None:
        log.info("Joined guild %s (%s)", guild.name, guild.id)
        try:
            storage.touch_guild(guild.id, guild.name)
        except OSError:
            log.exception("Failed to create guild file for %s", guild.id)
        try:
            await sync_app_commands(self.bot, guild=guild)
        except Exception:
            log.exception("Failed to sync commands for guild %s", guild.id)

        # Prefer system channel; otherwise first text channel the bot can message.
        target = guild.system_channel
        if target is None or not target.permissions_for(guild.me).send_messages:
            target = next(
                (
                    c
                    for c in guild.text_channels
                    if c.permissions_for(guild.me).send_messages
                ),
                None,
            )
        if target is None:
            return

        embed = widen_embed(
            discord.Embed(
                title="CadetHelper is ready",
                description=(
                    "Thanks for adding me!\n\n"
                    "An admin should run **`/setup`** and pick the channel where "
                    "Uniform of the Day alerts should be posted.\n\n"
                    "CadetHelper will not respond to other commands until setup "
                    "is finished.\n\n"
                    "Use **`/help`** after setup for a command list."
                ),
                color=AGGIE_MAROON,
            )
        )
        try:
            await target.send(embed=embed)
        except discord.HTTPException:
            log.warning("Could not send welcome message in guild %s", guild.id)

    @commands.Cog.listener()
    async def on_guild_remove(self, guild: discord.Guild) -> None:
        storage.remove_guild(guild.id)
        log.info("Removed config for guild %s (%s)", guild.name, guild.id)


async def setup(bot: commands.Bot) -> None:
    install_ephemeral_idle_dismiss(bot)
    await bot.add_cog(LifecycleCog(bot))
