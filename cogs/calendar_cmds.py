"""Corps calendar slash commands."""

from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

import storage
from cogs.errors import bot_manager_check, send_manage_guild_error
from config import log
from events import parse_calendar_keywords
from views import CalendarAdminPanelView, CalendarPanelView

_KEYWORD_CHOICE_LIMIT = 25


def _calendar_keyword_choices(current: str) -> list[app_commands.Choice[str]]:
    """Suggest configured calendar keywords; comma lists keep earlier terms."""
    prefix = ""
    fragment = current
    if "," in current:
        head, tail = current.rsplit(",", 1)
        prefix = head.rstrip() + ", "
        fragment = tail.strip()

    selected = {part.casefold() for part in parse_calendar_keywords(prefix)}
    fragment_l = fragment.casefold()
    choices: list[app_commands.Choice[str]] = []
    seen: set[str] = set()
    for rule in storage.get_calendar_emoji_rules():
        emoji = str(rule.get("emoji") or "").strip()
        keywords = rule.get("keywords") if isinstance(rule.get("keywords"), list) else []
        for raw in keywords:
            text = str(raw).strip()
            key = text.casefold()
            if not text or key in seen or key in selected:
                continue
            if fragment_l and not (
                key.startswith(fragment_l)
                or any(word.startswith(fragment_l) for word in key.split())
            ):
                continue
            seen.add(key)
            value = f"{prefix}{text}"
            if len(value) > 100:
                continue
            label = f"{emoji} {text}".strip() if emoji else text
            choices.append(app_commands.Choice(name=label[:100], value=value))
            if len(choices) >= _KEYWORD_CHOICE_LIMIT:
                return choices
    return choices


class CalendarCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(
        name="calendar",
        description="Browse Corps of Cadets events by month and day",
    )
    @app_commands.describe(
        keywords=(
            "Optional: only show events matching these keywords "
            "(comma-separated; capitalization ignored)"
        ),
    )
    async def calendar_command(
        self,
        interaction: discord.Interaction,
        keywords: str | None = None,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild.id if interaction.guild else None
        parsed = parse_calendar_keywords(keywords)
        try:
            embed, view = await CalendarPanelView.open_current_month(
                user_id=interaction.user.id,
                guild_id=guild_id,
                keywords=parsed,
            )
        except Exception:
            log.exception("Failed to open /calendar")
            await interaction.followup.send(
                "Could not reach the Corps events calendar right now.",
                ephemeral=True,
            )
            return

        await interaction.followup.send(embed=embed, view=view, ephemeral=True)

    @calendar_command.autocomplete("keywords")
    async def calendar_keywords_autocomplete(
        self,
        interaction: discord.Interaction,
        current: str,
    ) -> list[app_commands.Choice[str]]:
        return _calendar_keyword_choices(current)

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
