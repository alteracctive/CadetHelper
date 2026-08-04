"""Lifecycle events: ready, guild join/remove, slash-command sync."""

from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

import storage
from cogs.errors import guild_interaction_gate
from config import AGGIE_MAROON, log
from embeds import widen_embed
from ephemeral_ttl import install_ephemeral_idle_dismiss

# Synced globally (DM context only) so it appears in DMs with the bot, and
# also guild-synced (guild context only) so it appears instantly in servers
# without waiting on Discord's slow global command cache.
DM_GLOBAL_COMMAND_NAMES = frozenset(
    {
        "subscriptions",
    }
)


def _set_command_contexts(
    cmd: object | None,
    *,
    guilds: bool,
    dms: bool,
) -> None:
    """Set Discord interaction contexts on a top-level app command."""
    if cmd is None or not hasattr(cmd, "allowed_contexts"):
        return
    contexts = getattr(cmd, "allowed_contexts", None) or app_commands.AppCommandContext()
    contexts.guild = guilds
    contexts.dm_channel = dms
    contexts.private_channel = dms
    setattr(cmd, "allowed_contexts", contexts)
    if hasattr(cmd, "guild_only"):
        setattr(cmd, "guild_only", False)


async def _sync_global_dm_commands(tree: app_commands.CommandTree) -> None:
    """Publish DM-context personal commands as globals; restore the full tree.

    Global ``/subscriptions`` is registered with guild context off so it does
    not duplicate the guild-synced copy inside servers.
    """
    removed: list[object] = []
    for cmd in list(tree.get_commands()):
        if cmd.name in DM_GLOBAL_COMMAND_NAMES:
            continue
        removed_cmd = tree.remove_command(cmd.name)
        if removed_cmd is not None:
            removed.append(removed_cmd)

    subs = tree.get_command("subscriptions")
    _set_command_contexts(subs, guilds=False, dms=True)

    try:
        synced = await tree.sync()
        names = ", ".join(sorted(c.name for c in synced))
        log.info(
            "Synced %s global DM command(s): %s",
            len(synced),
            names or "(none)",
        )
    finally:
        for cmd in removed:
            tree.add_command(cmd)
        # Restore dual-context defaults on the in-memory command.
        _set_command_contexts(tree.get_command("subscriptions"), guilds=True, dms=True)


async def _sync_guild_commands(
    tree: app_commands.CommandTree,
    guild: discord.Guild,
) -> None:
    """Guild-sync all commands, including ``/subscriptions`` (guild context)."""
    subs = tree.get_command("subscriptions")
    _set_command_contexts(subs, guilds=True, dms=False)
    try:
        tree.copy_global_to(guild=guild)
        synced = await tree.sync(guild=guild)
        names = ", ".join(sorted(c.name for c in synced))
        log.info(
            "Synced %s command(s) to guild %s (%s): %s",
            len(synced),
            guild.name,
            guild.id,
            names,
        )
    finally:
        _set_command_contexts(subs, guilds=True, dms=True)


async def sync_app_commands(
    bot: commands.Bot,
    *,
    guild: discord.Guild | None = None,
) -> None:
    """Hybrid sync: ``/subscriptions`` for DMs (global) + all commands per-guild.

    Guild sync includes ``/subscriptions`` so it appears immediately in servers.
    Global sync uses DM-only contexts so Discord does not list it twice in guilds.
    """
    tree = bot.tree

    if guild is not None:
        await _sync_guild_commands(tree, guild)
        return

    await _sync_global_dm_commands(tree)

    for g in bot.guilds:
        await _sync_guild_commands(tree, g)


def _profile_activity_name() -> str:
    try:
        from admin_state import get_bot_profile

        return str(get_bot_profile().get("activity_name") or "/subscriptions")
    except Exception:
        return "/subscriptions"


class LifecycleCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        # Tree-level gate for setup / interactions_enabled (idempotent re-assign).
        bot.tree.interaction_check = guild_interaction_gate
        bot.tree.on_error = self.on_app_command_tree_error
        # on_ready can fire on every reconnect; re-syncing every time burns Discord
        # rate limits and can make slash commands hang on "Sending message…".
        self._commands_synced = False
        self._started_marked = False

    async def on_app_command_tree_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        """Log slash failures; acknowledge when nothing has answered yet."""
        cmd = (
            interaction.command.qualified_name
            if interaction.command is not None
            else "?"
        )
        # Gate returns False after sending its own reply → CheckFailure; ignore.
        if isinstance(error, app_commands.CheckFailure) and interaction.response.is_done():
            log.info("Command /%s blocked by check (already acknowledged)", cmd)
            return

        log.exception("App command error in /%s: %s", cmd, error)
        try:
            msg = "Something went wrong running that command."
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
        except discord.HTTPException:
            log.exception("Failed to send app command error reply for /%s", cmd)

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction) -> None:
        if interaction.type is not discord.InteractionType.application_command:
            return
        data = interaction.data if isinstance(interaction.data, dict) else {}
        name = data.get("name") if isinstance(data, dict) else None
        guild = interaction.guild
        log.info(
            "Slash interaction received: /%s guild=%s user=%s",
            name or "?",
            f"{guild.name} ({guild.id})" if guild else "DM",
            interaction.user.id,
        )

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
        if not self._commands_synced:
            try:
                await sync_app_commands(self.bot)
                self._commands_synced = True
            except Exception:
                log.exception("Failed to sync application commands")
        else:
            log.info("Skipping application command sync (already done this process)")

        try:
            await self.bot.change_presence(
                activity=discord.Activity(
                    type=discord.ActivityType.watching,
                    name=_profile_activity_name(),
                )
            )
        except discord.HTTPException:
            log.exception("Failed to set presence")

        try:
            from admin_state import get_bot_profile, mark_bot_started

            if not self._started_marked:
                mark_bot_started()
                self._started_marked = True
            profile = get_bot_profile()
            description = profile.get("description") or ""
            if isinstance(description, str) and description.strip():
                await self.bot.http.edit_application_info(
                    reason="CadetHelper admin dashboard",
                    payload={"description": description.strip()[:400]},
                )
        except Exception:
            log.exception("Failed to apply bot profile from admin state")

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
            # Keep global DM command registered when joining a new guild.
            await sync_app_commands(self.bot)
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
                    "CadetHelper will not respond to other **server** commands until "
                    "setup is finished. Personal DM subscriptions still work via "
                    "**`/subscriptions`** (also in a DM with the bot).\n\n"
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
