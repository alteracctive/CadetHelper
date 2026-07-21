"""Ephemeral Discord UI views for setup, scheduling, help, and calendar."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

import discord

import storage
from config import (
    AGGIE_MAROON,
    CALENDAR_MAX_MONTH,
    CALENDAR_MAX_YEAR,
    CALENDAR_MIN_MONTH,
    CALENDAR_MIN_YEAR,
    CENTRAL_TZ,
    log,
)
from embeds import widen_embed
from events import (
    CorpsEvent,
    build_calendar_day_embed,
    build_calendar_month_embed,
    day_button_label,
    day_buttons_for_month,
    display_emojis,
    get_guild_month_admin_events,
    get_guild_month_events,
    index_events_by_day,
)
from posting import set_alert_channel, set_uod_alert_channel, set_weather_alert_channel
from cogs.errors import member_has_manage_guild

HelpTab = Literal["general", "uod", "weather", "admin", "debug"]
SetupStep = Literal["admins", "channel", "uod", "weather", "sleeptime"]
_SETUP_STEPS: tuple[SetupStep, ...] = (
    "admins",
    "channel",
    "uod",
    "weather",
    "sleeptime",
)
_SETUP_STEP_TITLES: dict[SetupStep, str] = {
    "admins": "Bot Admins",
    "channel": "Channel",
    "uod": "UOD",
    "weather": "Weather",
    "sleeptime": "Sleeptime",
}

_HELP_TABS: dict[HelpTab, tuple[str, str]] = {
    "general": (
        "General",
        (
            "CadetHelper posts **Uniform of the Day** updates from the Corps site "
            "and optional **campus weather** alerts (rain/thunder).\n\n"
            "`/help` — this panel (use the buttons below for each topic)\n"
            "`/ping` — check whether the bot is online and measure latency\n"
            "`/calendar` — Corps events calendar (browse by month / day)"
        ),
    ),
    "uod": (
        "Uniform of the Day",
        (
            "**Anyone**\n"
            "`/uod show` — show the stored UOD privately (no live fetch)\n"
            "`/uod announce` — post the stored UOD in this channel\n\n"
            "**Manage Server** or **Bot Admin**\n"
            "`/uod channel` — set UOD channel (default if unset, else override)\n"
            "`/uod change` — turn UOD change alerts on or off\n"
            "`/uod daily` — choose which weekdays allow auto posts\n"
            "`/uod auto` — schedule auto UOD times (Central Time)"
        ),
    ),
    "weather": (
        "Weather",
        (
            "Opt-in rain/thunder alerts for Texas A&M main campus (NWS).\n\n"
            "**Anyone**\n"
            "`/weather show` — live 2-hour outlook, Corps flag, and radar GIF\n\n"
            "**Manage Server** or **Bot Admin**\n"
            "`/weather change` — turn campus weather alerts on or off\n"
            "`/weather channel` — set a weather channel override "
            "(otherwise uses the default Channel from `/setup`)"
        ),
    ),
    "admin": (
        "Admin",
        (
            "These require **Manage Server** or **Bot Admin**. The bot needs "
            "**Send Messages** and **Embed Links** in alert channels.\n\n"
            "`/setup` — step-by-step wizard: **Bot Admins**, **Channel** (default), "
            "**UOD** (optional override + change alerts), **Weather** "
            "(optional override + rain/thunder alerts), **Sleeptime** "
            "(quiet hours for automatic alerts)\n"
            "`/uod channel` / `/weather channel` — set channels quickly\n"
            "`/uod change` / `/weather change` — turn change alerts on or off\n"
            "`/uod daily` / `/uod auto` — UOD schedule controls\n"
            "`/sleeptime` — same quiet hours as the setup Sleeptime step "
            "(also available as a standalone command)\n"
            "`/calendar_admin` — add, edit, or remove events on **this server's** "
            "calendar (stored separately; does not change the Corps site)\n\n"
            "Only **Manage Server** can edit the Bot Admins list in `/setup`.\n\n"
            "See the **UOD** and **Weather** tabs for command details."
        ),
    ),
    "debug": (
        "Debug",
        (
            "Tools for verifying the bot and forcing a live refresh.\n\n"
            "`/ping` — WebSocket + round-trip latency\n"
            "`/uod_forced` — *(Manage Server or Bot Admin)* fetch live UOD from "
            "the Corps site, update storage, and alert guilds with change alerts "
            "enabled if the image URL changed\n"
            "`/calendar_forced` — *(Manage Server or Bot Admin)* mark all cached "
            "calendar months stale so the next `/calendar` view re-fetches from "
            "the Corps events site\n"
            "`/calendar_admin` — *(Manage Server or Bot Admin)* per-server calendar "
            "add / edit / remove panel"
        ),
    ),
}


def help_embed(tab: HelpTab = "general") -> discord.Embed:
    title_suffix, body = _HELP_TABS[tab]
    return widen_embed(
        discord.Embed(
            title=f"CadetHelper help — {title_suffix}",
            description=body,
            color=AGGIE_MAROON,
        )
    )


class HelpPanelView(discord.ui.View):
    """Ephemeral help panel with topic tabs as buttons."""

    def __init__(self, *, user_id: int, tab: HelpTab = "general") -> None:
        super().__init__(timeout=300)
        self.user_id = user_id
        self.tab: HelpTab = tab
        self._sync_button_styles()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "Only the person who ran `/help` can use these tabs.",
                ephemeral=True,
            )
            return False
        return True

    async def on_timeout(self) -> None:
        self.stop()

    def _sync_button_styles(self) -> None:
        for child in self.children:
            if not isinstance(child, discord.ui.Button) or child.custom_id is None:
                continue
            if not child.custom_id.startswith("help:"):
                continue
            tab = child.custom_id.removeprefix("help:")
            child.style = (
                discord.ButtonStyle.primary
                if tab == self.tab
                else discord.ButtonStyle.secondary
            )

    async def _switch(self, interaction: discord.Interaction, tab: HelpTab) -> None:
        self.tab = tab
        self._sync_button_styles()
        await interaction.response.edit_message(embed=help_embed(tab), view=self)

    @discord.ui.button(
        label="General",
        style=discord.ButtonStyle.primary,
        custom_id="help:general",
        row=0,
    )
    async def tab_general(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        await self._switch(interaction, "general")

    @discord.ui.button(
        label="UOD",
        style=discord.ButtonStyle.secondary,
        custom_id="help:uod",
        row=0,
    )
    async def tab_uod(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        await self._switch(interaction, "uod")

    @discord.ui.button(
        label="Weather",
        style=discord.ButtonStyle.secondary,
        custom_id="help:weather",
        row=0,
    )
    async def tab_weather(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        await self._switch(interaction, "weather")

    @discord.ui.button(
        label="Admin",
        style=discord.ButtonStyle.secondary,
        custom_id="help:admin",
        row=0,
    )
    async def tab_admin(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        await self._switch(interaction, "admin")

    @discord.ui.button(
        label="Debug",
        style=discord.ButtonStyle.secondary,
        custom_id="help:debug",
        row=0,
    )
    async def tab_debug(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        await self._switch(interaction, "debug")


def setup_embed(guild: discord.Guild, step: SetupStep = "admins") -> discord.Embed:
    step_num = _SETUP_STEPS.index(step) + 1
    total = len(_SETUP_STEPS)
    progress = f"Step **{step_num}** of **{total}** — {_SETUP_STEP_TITLES[step]}"

    if step == "admins":
        admins = storage.get_bot_admins(guild.id)
        if admins:
            listing = "\n".join(f"• <@{uid}>" for uid in admins)
        else:
            listing = "_No bot admins yet._"
        return widen_embed(
            discord.Embed(
                title="Setup — Bot Admins",
                description=(
                    f"{progress}\n\n"
                    "Bot admins can change CadetHelper settings **without** "
                    "Manage Server. People with Manage Server always can.\n\n"
                    "Only **Manage Server** can add or remove bot admins.\n\n"
                    f"**Bot admins**\n{listing}\n\n"
                    "Use **Next** when you are ready to continue."
                ),
                color=AGGIE_MAROON,
            )
        )

    if step == "channel":
        default_id = storage.get_default_channel(guild.id)
        if default_id is not None:
            ch = guild.get_channel(default_id)
            line = (
                f"Default channel: {ch.mention}"
                if ch
                else f"Default channel: `#{default_id}` (missing)"
            )
        else:
            line = "Default channel: _not set_"
        return widen_embed(
            discord.Embed(
                title="Setup — Channel",
                description=(
                    f"{progress}\n\n"
                    f"{line}\n\n"
                    "This is the default channel for **all automatic messages**. "
                    "UOD and Weather can optionally override it in later steps.\n\n"
                    "I need **Send Messages** and **Embed Links** in this channel.\n\n"
                    "Pick a channel, then tap **Next**."
                ),
                color=AGGIE_MAROON,
            )
        )

    if step == "uod":
        resolved = storage.get_uod_channel(guild.id)
        override = storage.get_uod_channel_override(guild.id)
        change_on = storage.is_uod_change_enabled(guild.id)
        if resolved is not None:
            ch = guild.get_channel(resolved)
            mention = ch.mention if ch else f"`#{resolved}` (missing)"
            if override is not None:
                channel_line = f"UOD channel: {mention} (override)"
            else:
                channel_line = f"UOD channel: {mention} (default)"
        else:
            channel_line = (
                "UOD channel: _not set_ (set a default in the Channel step)"
            )
        return widen_embed(
            discord.Embed(
                title="Setup — UOD",
                description=(
                    f"{progress}\n\n"
                    f"{channel_line}\n"
                    f"Send on UOD change: **{'on' if change_on else 'off'}**\n\n"
                    "Optional: pick a channel just for UOD auto messages. "
                    "Otherwise the default Channel is used.\n\n"
                    "Toggle whether the bot posts when the Corps UOD image changes, "
                    "then tap **Next**."
                ),
                color=AGGIE_MAROON,
            )
        )

    if step == "weather":
        resolved = storage.get_weather_channel(guild.id)
        override = storage.get_weather_channel_override(guild.id)
        enabled = storage.is_weather_enabled(guild.id)
        if resolved is not None:
            ch = guild.get_channel(resolved)
            mention = ch.mention if ch else f"`#{resolved}` (missing)"
            if override is not None:
                channel_line = f"Weather channel: {mention} (override)"
            else:
                channel_line = f"Weather channel: {mention} (default)"
        else:
            channel_line = (
                "Weather channel: _not set_ (set a default in the Channel step)"
            )
        return widen_embed(
            discord.Embed(
                title="Setup — Weather",
                description=(
                    f"{progress}\n\n"
                    f"{channel_line}\n"
                    f"Send on weather threat: **{'on' if enabled else 'off'}**\n\n"
                    "Optional: pick a channel just for rain/thunder alerts. "
                    "Otherwise the default Channel is used.\n\n"
                    "Toggle whether the bot posts when rain/thunder is forecast "
                    "for campus in the next ~2 hours, then tap **Next**."
                ),
                color=AGGIE_MAROON,
            )
        )

    # sleeptime
    periods = storage.get_sleeptime_periods(guild.id)
    if periods:
        listing = "\n".join(
            f"• {storage.format_sleeptime_period(p)}" for p in periods
        )
    else:
        listing = "_No sleeptime periods yet._"
    return widen_embed(
        discord.Embed(
            title="Setup — Sleeptime",
            description=(
                f"{progress}\n\n"
                "During sleeptime, **automatic** alerts are skipped "
                "(Central Time): scheduled UOD, UOD change broadcasts, and "
                "weather threats. Manual commands are **not** silenced.\n\n"
                "Choose a **start hour**, **end hour**, and **days**, then tap "
                "**Add**. Overnight windows work (e.g. 22 → 06).\n\n"
                f"**Quiet periods**\n{listing}\n\n"
                "This step is optional — tap **Finish** when you are done."
            ),
            color=AGGIE_MAROON,
        )
    )


class SetupPanelView(discord.ui.View):
    """Ephemeral setup wizard: Bot Admins → Channel → UOD → Weather → Sleeptime."""

    def __init__(
        self,
        *,
        user_id: int,
        guild_id: int,
        step: SetupStep = "admins",
        can_edit_admins: bool = False,
    ) -> None:
        super().__init__(timeout=300)
        self.user_id = user_id
        self.guild_id = guild_id
        self.step: SetupStep = step
        self.can_edit_admins = can_edit_admins
        self.selected_start_hour: int | None = None
        self.selected_end_hour: int | None = None
        self.selected_days: list[int] = list(range(7))
        self._rebuild()

    @classmethod
    def from_interaction(
        cls,
        interaction: discord.Interaction,
        *,
        step: SetupStep = "admins",
    ) -> SetupPanelView:
        assert interaction.guild is not None
        return cls(
            user_id=interaction.user.id,
            guild_id=interaction.guild.id,
            step=step,
            can_edit_admins=member_has_manage_guild(interaction),
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "Only the person who ran `/setup` can use these controls.",
                ephemeral=True,
            )
            return False
        return True

    async def on_timeout(self) -> None:
        self.stop()

    def _rebuild(self) -> None:
        self.clear_items()
        if self.step == "admins":
            self._build_admins_controls()
        elif self.step == "channel":
            self._build_channel_controls()
        elif self.step == "uod":
            self._build_uod_controls()
        elif self.step == "weather":
            self._build_weather_controls()
        else:
            self._build_sleeptime_controls()
        self._add_nav_buttons()

    def _step_index(self) -> int:
        return _SETUP_STEPS.index(self.step)

    def _add_nav_buttons(self) -> None:
        idx = self._step_index()
        is_first = idx == 0
        is_last = idx == len(_SETUP_STEPS) - 1

        back = discord.ui.Button(
            label="Back",
            style=discord.ButtonStyle.secondary,
            row=4,
            disabled=is_first,
        )

        async def _back(interaction: discord.Interaction) -> None:
            await self._go_step(interaction, _SETUP_STEPS[idx - 1])

        back.callback = _back  # type: ignore[method-assign]
        self.add_item(back)

        if self.step == "sleeptime":
            add_btn = discord.ui.Button(
                label="Add",
                style=discord.ButtonStyle.success,
                row=4,
            )
            add_btn.callback = self._on_sleeptime_add  # type: ignore[method-assign]
            self.add_item(add_btn)

        if is_last:
            finish = discord.ui.Button(
                label="Finish",
                style=discord.ButtonStyle.primary,
                row=4,
            )
            finish.callback = self._on_done  # type: ignore[method-assign]
            self.add_item(finish)
        else:
            nxt = discord.ui.Button(
                label="Next",
                style=discord.ButtonStyle.primary,
                row=4,
            )

            async def _next(interaction: discord.Interaction) -> None:
                if self.step == "channel":
                    if storage.get_default_channel(self.guild_id) is None:
                        await interaction.response.send_message(
                            "Pick a **default channel** before continuing.",
                            ephemeral=True,
                        )
                        return
                await self._go_step(interaction, _SETUP_STEPS[idx + 1])

            nxt.callback = _next  # type: ignore[method-assign]
            self.add_item(nxt)

        cancel = discord.ui.Button(
            label="Cancel",
            style=discord.ButtonStyle.danger,
            row=4,
        )

        async def _cancel(interaction: discord.Interaction) -> None:
            await interaction.response.edit_message(
                content="Setup cancelled. Settings already saved on this step are kept.",
                embed=None,
                view=None,
            )
            self.stop()

        cancel.callback = _cancel  # type: ignore[method-assign]
        self.add_item(cancel)

    async def _go_step(
        self,
        interaction: discord.Interaction,
        step: SetupStep,
    ) -> None:
        if interaction.guild is None:
            await interaction.response.edit_message(
                content="This can only be used in a server.",
                embed=None,
                view=None,
            )
            self.stop()
            return
        self.step = step
        self.can_edit_admins = member_has_manage_guild(interaction)
        self._rebuild()
        await interaction.response.edit_message(
            content=None,
            embed=setup_embed(interaction.guild, step),
            view=self,
        )

    async def _refresh(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.edit_message(
                content="This can only be used in a server.",
                embed=None,
                view=None,
            )
            self.stop()
            return
        self._rebuild()
        await interaction.response.edit_message(
            content=None,
            embed=setup_embed(interaction.guild, self.step),
            view=self,
        )

    async def _resolve_picked_channel(
        self,
        interaction: discord.Interaction,
        select: discord.ui.ChannelSelect,
    ) -> discord.abc.GuildChannel | None:
        if interaction.guild is None:
            await interaction.response.edit_message(
                content="This can only be used in a server.",
                embed=None,
                view=None,
            )
            self.stop()
            return None

        picked = select.values[0]
        channel = interaction.guild.get_channel(picked.id)
        if channel is None:
            try:
                channel = await interaction.guild.fetch_channel(picked.id)
            except discord.HTTPException:
                await interaction.response.send_message(
                    "Could not resolve that channel. Try again.",
                    ephemeral=True,
                )
                return None
        return channel

    def _build_admins_controls(self) -> None:
        if not self.can_edit_admins:
            return

        add_select = discord.ui.UserSelect(
            placeholder="Add a bot admin…",
            min_values=1,
            max_values=1,
            row=0,
        )

        async def _add(interaction: discord.Interaction) -> None:
            if not member_has_manage_guild(interaction):
                await interaction.response.send_message(
                    "Only people with **Manage Server** can edit bot admins.",
                    ephemeral=True,
                )
                return
            user = add_select.values[0]
            if user.bot:
                await interaction.response.send_message(
                    "Bots cannot be CadetHelper bot admins.",
                    ephemeral=True,
                )
                return
            added = storage.add_bot_admin(self.guild_id, user.id)
            if not added:
                await interaction.response.send_message(
                    f"{user.mention} is already a bot admin.",
                    ephemeral=True,
                )
                return
            await self._refresh(interaction)

        add_select.callback = _add  # type: ignore[method-assign]
        self.add_item(add_select)

        admins = storage.get_bot_admins(self.guild_id)
        if not admins:
            return

        options: list[discord.SelectOption] = []
        for uid in admins[:25]:
            options.append(
                discord.SelectOption(
                    label=f"User {uid}",
                    value=str(uid),
                    description="Remove bot admin",
                )
            )
        remove_select = discord.ui.Select(
            placeholder="Remove a bot admin…",
            options=options,
            min_values=1,
            max_values=1,
            row=1,
        )

        async def _remove(interaction: discord.Interaction) -> None:
            if not member_has_manage_guild(interaction):
                await interaction.response.send_message(
                    "Only people with **Manage Server** can edit bot admins.",
                    ephemeral=True,
                )
                return
            uid = int(remove_select.values[0])
            storage.remove_bot_admin(self.guild_id, uid)
            await self._refresh(interaction)

        remove_select.callback = _remove  # type: ignore[method-assign]
        self.add_item(remove_select)

    def _build_channel_controls(self) -> None:
        select = discord.ui.ChannelSelect(
            channel_types=[discord.ChannelType.text],
            placeholder="Default auto-message channel…",
            min_values=1,
            max_values=1,
            row=0,
        )

        async def _pick(interaction: discord.Interaction) -> None:
            channel = await self._resolve_picked_channel(interaction, select)
            if channel is None:
                return
            assert interaction.guild is not None
            ok, message = set_alert_channel(
                interaction.guild,
                channel,
                interaction.user,
            )
            if not ok:
                await interaction.response.send_message(message, ephemeral=True)
                return
            await self._refresh(interaction)

        select.callback = _pick  # type: ignore[method-assign]
        self.add_item(select)

    def _build_uod_controls(self) -> None:
        select = discord.ui.ChannelSelect(
            channel_types=[discord.ChannelType.text],
            placeholder="UOD channel override (optional)…",
            min_values=1,
            max_values=1,
            row=0,
        )

        async def _pick(interaction: discord.Interaction) -> None:
            channel = await self._resolve_picked_channel(interaction, select)
            if channel is None:
                return
            assert interaction.guild is not None
            ok, message = set_uod_alert_channel(
                interaction.guild,
                channel,
                interaction.user,
            )
            if not ok:
                await interaction.response.send_message(message, ephemeral=True)
                return
            await self._refresh(interaction)

        select.callback = _pick  # type: ignore[method-assign]
        self.add_item(select)

        use_default = discord.ui.Button(
            label="Use default channel",
            style=discord.ButtonStyle.secondary,
            row=1,
        )

        async def _use_default(interaction: discord.Interaction) -> None:
            storage.set_uod_channel(self.guild_id, None)
            await self._refresh(interaction)

        use_default.callback = _use_default  # type: ignore[method-assign]
        self.add_item(use_default)

        change_on = storage.is_uod_change_enabled(self.guild_id)
        toggle = discord.ui.Button(
            label="Change alerts: ON" if change_on else "Change alerts: OFF",
            style=(
                discord.ButtonStyle.success
                if change_on
                else discord.ButtonStyle.secondary
            ),
            row=1,
        )

        async def _toggle(interaction: discord.Interaction) -> None:
            if not change_on:
                if storage.get_uod_channel(self.guild_id) is None:
                    await interaction.response.send_message(
                        "Set a default or UOD channel before enabling change alerts.",
                        ephemeral=True,
                    )
                    return
                storage.set_uod_change_enabled(self.guild_id, True)
            else:
                storage.set_uod_change_enabled(self.guild_id, False)
            await self._refresh(interaction)

        toggle.callback = _toggle  # type: ignore[method-assign]
        self.add_item(toggle)

    def _build_weather_controls(self) -> None:
        select = discord.ui.ChannelSelect(
            channel_types=[discord.ChannelType.text],
            placeholder="Weather channel override (optional)…",
            min_values=1,
            max_values=1,
            row=0,
        )

        async def _pick(interaction: discord.Interaction) -> None:
            channel = await self._resolve_picked_channel(interaction, select)
            if channel is None:
                return
            assert interaction.guild is not None
            ok, message = set_weather_alert_channel(
                interaction.guild,
                channel,
                interaction.user,
            )
            if not ok:
                await interaction.response.send_message(message, ephemeral=True)
                return
            await self._refresh(interaction)

        select.callback = _pick  # type: ignore[method-assign]
        self.add_item(select)

        use_default = discord.ui.Button(
            label="Use default channel",
            style=discord.ButtonStyle.secondary,
            row=1,
        )

        async def _use_default(interaction: discord.Interaction) -> None:
            storage.set_weather_channel(self.guild_id, None)
            await self._refresh(interaction)

        use_default.callback = _use_default  # type: ignore[method-assign]
        self.add_item(use_default)

        enabled = storage.is_weather_enabled(self.guild_id)
        toggle = discord.ui.Button(
            label="Weather alerts: ON" if enabled else "Weather alerts: OFF",
            style=(
                discord.ButtonStyle.success
                if enabled
                else discord.ButtonStyle.secondary
            ),
            row=1,
        )

        async def _toggle(interaction: discord.Interaction) -> None:
            if not enabled:
                if storage.get_weather_channel(self.guild_id) is None:
                    await interaction.response.send_message(
                        "Set a default or weather channel before enabling alerts.",
                        ephemeral=True,
                    )
                    return
                storage.set_weather_enabled(self.guild_id, True)
            else:
                storage.set_weather_enabled(self.guild_id, False)
            await self._refresh(interaction)

        toggle.callback = _toggle  # type: ignore[method-assign]
        self.add_item(toggle)

    def _build_sleeptime_controls(self) -> None:
        start_select = discord.ui.Select(
            placeholder="Start hour (Central Time)…",
            options=[
                discord.SelectOption(
                    label=f"{h:02d}:00",
                    value=str(h),
                    default=self.selected_start_hour == h,
                )
                for h in range(24)
            ],
            min_values=1,
            max_values=1,
            row=0,
        )

        async def on_start(interaction: discord.Interaction) -> None:
            self.selected_start_hour = int(start_select.values[0])
            await self._refresh(interaction)

        start_select.callback = on_start  # type: ignore[method-assign]
        self.add_item(start_select)

        end_select = discord.ui.Select(
            placeholder="End hour (Central Time)…",
            options=[
                discord.SelectOption(
                    label=f"{h:02d}:00",
                    value=str(h),
                    default=self.selected_end_hour == h,
                )
                for h in range(24)
            ],
            min_values=1,
            max_values=1,
            row=1,
        )

        async def on_end(interaction: discord.Interaction) -> None:
            self.selected_end_hour = int(end_select.values[0])
            await self._refresh(interaction)

        end_select.callback = on_end  # type: ignore[method-assign]
        self.add_item(end_select)

        day_select = discord.ui.Select(
            placeholder="Days this window applies…",
            options=[
                discord.SelectOption(
                    label=name,
                    value=str(i),
                    default=i in self.selected_days,
                )
                for i, name in enumerate(storage.WEEKDAY_NAMES)
            ],
            min_values=1,
            max_values=7,
            row=2,
        )

        async def on_days(interaction: discord.Interaction) -> None:
            self.selected_days = sorted(int(v) for v in day_select.values)
            await self._refresh(interaction)

        day_select.callback = on_days  # type: ignore[method-assign]
        self.add_item(day_select)

        periods = storage.get_sleeptime_periods(self.guild_id)
        if periods:
            remove_select = discord.ui.Select(
                placeholder="Remove a sleeptime period…",
                options=[
                    discord.SelectOption(
                        label=storage.format_sleeptime_period(p)[:100],
                        value=SleepTimeView._period_value(p),
                        description="Remove this quiet window",
                    )
                    for p in periods[:25]
                ],
                min_values=1,
                max_values=1,
                row=3,
            )

            async def on_remove(interaction: discord.Interaction) -> None:
                parsed = SleepTimeView._parse_period_value(remove_select.values[0])
                if parsed is not None:
                    storage.remove_sleeptime_period(
                        self.guild_id,
                        start_hour=parsed["start_hour"],
                        start_minute=parsed["start_minute"],
                        end_hour=parsed["end_hour"],
                        end_minute=parsed["end_minute"],
                        days=parsed["days"],
                    )
                await self._refresh(interaction)

            remove_select.callback = on_remove  # type: ignore[method-assign]
            self.add_item(remove_select)

    async def _on_sleeptime_add(self, interaction: discord.Interaction) -> None:
        if self.selected_start_hour is None or self.selected_end_hour is None:
            await interaction.response.send_message(
                "Pick a **start hour** and **end hour** first, then tap Add.",
                ephemeral=True,
            )
            return

        if self.selected_start_hour == self.selected_end_hour:
            await interaction.response.send_message(
                "Start and end hour must be different "
                "(overnight windows like 22 → 06 are fine).",
                ephemeral=True,
            )
            return

        try:
            added = storage.add_sleeptime_period(
                self.guild_id,
                start_hour=self.selected_start_hour,
                start_minute=0,
                end_hour=self.selected_end_hour,
                end_minute=0,
                days=self.selected_days,
            )
        except ValueError:
            await interaction.response.send_message(
                "That sleeptime window is invalid.",
                ephemeral=True,
            )
            return

        if not added:
            await interaction.response.send_message(
                "That sleeptime period is already configured.",
                ephemeral=True,
            )
            return

        await self._refresh(interaction)

    async def _on_done(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.edit_message(
                content="Setup closed.",
                embed=None,
                view=None,
            )
            self.stop()
            return

        default_id = storage.get_default_channel(interaction.guild.id)
        uod_id = storage.get_uod_channel(interaction.guild.id)
        weather_id = storage.get_weather_channel(interaction.guild.id)
        uod_override = storage.get_uod_channel_override(interaction.guild.id)
        weather_override = storage.get_weather_channel_override(interaction.guild.id)

        parts: list[str] = []
        if default_id is not None:
            parts.append(f"Default → <#{default_id}>")
        else:
            parts.append("Default → not set")

        if uod_id is None:
            parts.append("UOD → not set")
        elif uod_override is not None:
            parts.append(f"UOD → <#{uod_id}> (override)")
        else:
            parts.append(f"UOD → <#{uod_id}> (default)")

        if weather_id is None:
            parts.append("Weather → not set")
        elif weather_override is not None:
            parts.append(f"Weather → <#{weather_id}> (override)")
        else:
            parts.append(f"Weather → <#{weather_id}> (default)")

        parts.append(
            f"UOD change alerts → "
            f"{'on' if storage.is_uod_change_enabled(interaction.guild.id) else 'off'}"
        )
        parts.append(
            f"Weather alerts → "
            f"{'on' if storage.is_weather_enabled(interaction.guild.id) else 'off'}"
        )

        periods = storage.get_sleeptime_periods(interaction.guild.id)
        if periods:
            listing = "; ".join(
                storage.format_sleeptime_period(p) for p in periods
            )
            parts.append(f"Sleeptime → {listing}")
        else:
            parts.append("Sleeptime → none")

        await interaction.response.edit_message(
            content="Setup complete.\n" + "\n".join(parts),
            embed=None,
            view=None,
        )
        self.stop()


def daily_days_embed(guild: discord.Guild, days: list[int]) -> discord.Embed:
    lines = []
    for weekday, name in enumerate(storage.WEEKDAY_NAMES):
        mark = "✅" if weekday in days else "⬜"
        lines.append(f"{mark} **{name}**")
    selected = ", ".join(storage.WEEKDAY_NAMES[d] for d in days) or "None"
    return widen_embed(
        discord.Embed(
            title="UOD daily days",
            description=(
                f"Toggle which days **{guild.name}** may receive scheduled auto UOD "
                "posts (Central Time).\n\n"
                + "\n".join(lines)
                + f"\n\nCurrently enabled: **{selected}**\n\n"
                "Also configure send times with `/uod auto`. A day only posts when it "
                "is enabled here **and** has a matching schedule."
            ),
            color=AGGIE_MAROON,
        )
    )


def auto_schedules_embed(guild: discord.Guild) -> discord.Embed:
    schedules = storage.get_auto_schedules(guild.id)
    days = storage.get_daily_days(guild.id)
    if schedules:
        listing = "\n".join(
            f"• {storage.format_schedule(s)} CT" for s in schedules
        )
    else:
        listing = "_No times scheduled yet._"

    enabled = ", ".join(storage.WEEKDAY_NAMES[d] for d in days) or "None"
    return widen_embed(
        discord.Embed(
            title="UOD auto schedule",
            description=(
                f"Choose a **day** and **time** (Central Time) for **{guild.name}**, "
                "then tap **Add**.\n\n"
                f"**Scheduled times**\n{listing}\n\n"
                f"Days enabled via `/uod daily`: **{enabled}**\n\n"
                "At each scheduled time the bot live-fetches UOD, updates storage, "
                "then posts to the alert channel."
            ),
            color=AGGIE_MAROON,
        )
    )


class DailyDaysView(discord.ui.View):
    """Toggle Mon–Sun for scheduled auto UOD posts."""

    def __init__(self, *, guild_id: int, user_id: int) -> None:
        super().__init__(timeout=300)
        self.guild_id = guild_id
        self.user_id = user_id
        self._rebuild_buttons()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "Only the person who ran the command can use these controls.",
                ephemeral=True,
            )
            return False
        return True

    def _rebuild_buttons(self) -> None:
        self.clear_items()
        days = set(storage.get_daily_days(self.guild_id))
        for weekday, name in enumerate(storage.WEEKDAY_NAMES):
            selected = weekday in days
            button = discord.ui.Button(
                label=name[:3],
                style=(
                    discord.ButtonStyle.success
                    if selected
                    else discord.ButtonStyle.secondary
                ),
                custom_id=f"uoddaily:{weekday}",
                row=0 if weekday < 5 else 1,
            )
            button.callback = self._make_toggle_callback(weekday)
            self.add_item(button)

        done = discord.ui.Button(
            label="Done",
            style=discord.ButtonStyle.primary,
            row=2,
        )
        done.callback = self._done
        self.add_item(done)

    def _make_toggle_callback(self, weekday: int):
        async def _callback(interaction: discord.Interaction) -> None:
            if interaction.guild is None:
                await interaction.response.edit_message(
                    content="This can only be used in a server.",
                    embed=None,
                    view=None,
                )
                self.stop()
                return
            days = storage.toggle_daily_day(self.guild_id, weekday)
            self._rebuild_buttons()
            await interaction.response.edit_message(
                embed=daily_days_embed(interaction.guild, days),
                view=self,
            )

        return _callback

    async def _done(self, interaction: discord.Interaction) -> None:
        days = storage.get_daily_days(self.guild_id)
        selected = ", ".join(storage.WEEKDAY_NAMES[d] for d in days) or "None"
        await interaction.response.edit_message(
            content=f"Saved daily days: **{selected}**.",
            embed=None,
            view=None,
        )
        self.stop()


class AutoScheduleView(discord.ui.View):
    """Add/remove Central Time day+time auto UOD schedules."""

    def __init__(self, *, guild_id: int, user_id: int) -> None:
        super().__init__(timeout=300)
        self.guild_id = guild_id
        self.user_id = user_id
        self.selected_weekday: int | None = None
        self.selected_hour: int | None = None
        self.selected_minute: int | None = None
        self._rebuild()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "Only the person who ran the command can use these controls.",
                ephemeral=True,
            )
            return False
        return True

    def _rebuild(self) -> None:
        self.clear_items()

        day_select = discord.ui.Select(
            placeholder="Day of week…",
            options=[
                discord.SelectOption(
                    label=name,
                    value=str(i),
                    default=self.selected_weekday == i,
                )
                for i, name in enumerate(storage.WEEKDAY_NAMES)
            ],
            min_values=1,
            max_values=1,
            row=0,
        )

        async def on_day(interaction: discord.Interaction) -> None:
            self.selected_weekday = int(day_select.values[0])
            await self._refresh(interaction)

        day_select.callback = on_day
        self.add_item(day_select)

        hour_select = discord.ui.Select(
            placeholder="Hour (Central Time)…",
            options=[
                discord.SelectOption(
                    label=f"{h:02d}",
                    value=str(h),
                    default=self.selected_hour == h,
                )
                for h in range(24)
            ],
            min_values=1,
            max_values=1,
            row=1,
        )

        async def on_hour(interaction: discord.Interaction) -> None:
            self.selected_hour = int(hour_select.values[0])
            await self._refresh(interaction)

        hour_select.callback = on_hour
        self.add_item(hour_select)

        minute_select = discord.ui.Select(
            placeholder="Minute…",
            options=[
                discord.SelectOption(
                    label=f":{m:02d}",
                    value=str(m),
                    default=self.selected_minute == m,
                )
                for m in range(0, 60, 5)
            ],
            min_values=1,
            max_values=1,
            row=2,
        )

        async def on_minute(interaction: discord.Interaction) -> None:
            self.selected_minute = int(minute_select.values[0])
            await self._refresh(interaction)

        minute_select.callback = on_minute
        self.add_item(minute_select)

        add_btn = discord.ui.Button(
            label="Add",
            style=discord.ButtonStyle.success,
            row=3,
        )
        add_btn.callback = self._on_add
        self.add_item(add_btn)

        done_btn = discord.ui.Button(
            label="Done",
            style=discord.ButtonStyle.primary,
            row=3,
        )
        done_btn.callback = self._on_done
        self.add_item(done_btn)

        schedules = storage.get_auto_schedules(self.guild_id)
        if schedules:
            remove_select = discord.ui.Select(
                placeholder="Remove a scheduled time…",
                options=[
                    discord.SelectOption(
                        label=f"{storage.format_schedule(s)} CT",
                        value=f"{s['weekday']}:{s['hour']}:{s['minute']}",
                        description="Remove this schedule",
                    )
                    for s in schedules[:25]
                ],
                min_values=1,
                max_values=1,
                row=4,
            )

            async def on_remove(interaction: discord.Interaction) -> None:
                weekday_s, hour_s, minute_s = remove_select.values[0].split(":")
                storage.remove_auto_schedule(
                    self.guild_id,
                    int(weekday_s),
                    int(hour_s),
                    int(minute_s),
                )
                await self._refresh(interaction)

            remove_select.callback = on_remove
            self.add_item(remove_select)

    async def _refresh(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        self._rebuild()
        await interaction.response.edit_message(
            embed=auto_schedules_embed(interaction.guild),
            view=self,
        )

    async def _on_add(self, interaction: discord.Interaction) -> None:
        if (
            self.selected_weekday is None
            or self.selected_hour is None
            or self.selected_minute is None
        ):
            await interaction.response.send_message(
                "Pick a **day**, **hour**, and **minute** first, then tap Add.",
                ephemeral=True,
            )
            return

        added = storage.add_auto_schedule(
            self.guild_id,
            self.selected_weekday,
            self.selected_hour,
            self.selected_minute,
        )
        if not added:
            await interaction.response.send_message(
                "That day/time is already scheduled.",
                ephemeral=True,
            )
            return

        # Ensure the scheduled day is enabled for daily auto posts.
        days = storage.get_daily_days(self.guild_id)
        if self.selected_weekday not in days:
            days.append(self.selected_weekday)
            storage.set_daily_days(self.guild_id, days)

        await self._refresh(interaction)

    async def _on_done(self, interaction: discord.Interaction) -> None:
        schedules = storage.get_auto_schedules(self.guild_id)
        if schedules:
            listing = ", ".join(storage.format_schedule(s) for s in schedules)
            content = f"Saved auto schedules (CT): **{listing}**."
        else:
            content = "No auto schedules saved."
        await interaction.response.edit_message(
            content=content,
            embed=None,
            view=None,
        )
        self.stop()


def sleeptime_embed(guild: discord.Guild) -> discord.Embed:
    periods = storage.get_sleeptime_periods(guild.id)
    if periods:
        listing = "\n".join(
            f"• {storage.format_sleeptime_period(p)}" for p in periods
        )
    else:
        listing = "_No sleeptime periods yet._"

    return widen_embed(
        discord.Embed(
            title="Sleeptime (quiet hours)",
            description=(
                f"During sleeptime, **automatic** alerts for **{guild.name}** are "
                "skipped (Central Time):\n"
                "• scheduled auto UOD posts\n"
                "• UOD change broadcasts\n"
                "• weather threat alerts\n\n"
                "Manual commands (`/uod show`, `/uod announce`, `/weather show`, "
                "`/calendar`, `/uod_forced`, etc.) are **not** silenced.\n\n"
                "Choose a **start hour**, **end hour**, and **days**, then tap **Add**. "
                "Overnight windows work (e.g. 22 → 06).\n\n"
                f"**Quiet periods**\n{listing}"
            ),
            color=AGGIE_MAROON,
        )
    )


class SleepTimeView(discord.ui.View):
    """Add/remove Central Time quiet-hour windows for automatic alerts."""

    def __init__(self, *, guild_id: int, user_id: int) -> None:
        super().__init__(timeout=300)
        self.guild_id = guild_id
        self.user_id = user_id
        self.selected_start_hour: int | None = None
        self.selected_end_hour: int | None = None
        self.selected_days: list[int] = list(range(7))
        self._rebuild()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "Only the person who ran the command can use these controls.",
                ephemeral=True,
            )
            return False
        return True

    def _rebuild(self) -> None:
        self.clear_items()

        start_select = discord.ui.Select(
            placeholder="Start hour (Central Time)…",
            options=[
                discord.SelectOption(
                    label=f"{h:02d}:00",
                    value=str(h),
                    default=self.selected_start_hour == h,
                )
                for h in range(24)
            ],
            min_values=1,
            max_values=1,
            row=0,
        )

        async def on_start(interaction: discord.Interaction) -> None:
            self.selected_start_hour = int(start_select.values[0])
            await self._refresh(interaction)

        start_select.callback = on_start
        self.add_item(start_select)

        end_select = discord.ui.Select(
            placeholder="End hour (Central Time)…",
            options=[
                discord.SelectOption(
                    label=f"{h:02d}:00",
                    value=str(h),
                    default=self.selected_end_hour == h,
                )
                for h in range(24)
            ],
            min_values=1,
            max_values=1,
            row=1,
        )

        async def on_end(interaction: discord.Interaction) -> None:
            self.selected_end_hour = int(end_select.values[0])
            await self._refresh(interaction)

        end_select.callback = on_end
        self.add_item(end_select)

        day_select = discord.ui.Select(
            placeholder="Days this window applies…",
            options=[
                discord.SelectOption(
                    label=name,
                    value=str(i),
                    default=i in self.selected_days,
                )
                for i, name in enumerate(storage.WEEKDAY_NAMES)
            ],
            min_values=1,
            max_values=7,
            row=2,
        )

        async def on_days(interaction: discord.Interaction) -> None:
            self.selected_days = sorted(int(v) for v in day_select.values)
            await self._refresh(interaction)

        day_select.callback = on_days
        self.add_item(day_select)

        add_btn = discord.ui.Button(
            label="Add",
            style=discord.ButtonStyle.success,
            row=3,
        )
        add_btn.callback = self._on_add
        self.add_item(add_btn)

        done_btn = discord.ui.Button(
            label="Done",
            style=discord.ButtonStyle.primary,
            row=3,
        )
        done_btn.callback = self._on_done
        self.add_item(done_btn)

        periods = storage.get_sleeptime_periods(self.guild_id)
        if periods:
            remove_select = discord.ui.Select(
                placeholder="Remove a sleeptime period…",
                options=[
                    discord.SelectOption(
                        label=storage.format_sleeptime_period(p)[:100],
                        value=self._period_value(p),
                        description="Remove this quiet window",
                    )
                    for p in periods[:25]
                ],
                min_values=1,
                max_values=1,
                row=4,
            )

            async def on_remove(interaction: discord.Interaction) -> None:
                parsed = self._parse_period_value(remove_select.values[0])
                if parsed is not None:
                    storage.remove_sleeptime_period(
                        self.guild_id,
                        start_hour=parsed["start_hour"],
                        start_minute=parsed["start_minute"],
                        end_hour=parsed["end_hour"],
                        end_minute=parsed["end_minute"],
                        days=parsed["days"],
                    )
                await self._refresh(interaction)

            remove_select.callback = on_remove
            self.add_item(remove_select)

    @staticmethod
    def _period_value(period: dict) -> str:
        days_csv = ",".join(str(d) for d in period["days"])
        return (
            f"{period['start_hour']}:{period['start_minute']}:"
            f"{period['end_hour']}:{period['end_minute']}:{days_csv}"
        )

    @staticmethod
    def _parse_period_value(value: str) -> dict | None:
        try:
            start_h, start_m, end_h, end_m, days_csv = value.split(":", 4)
            days = [int(d) for d in days_csv.split(",") if d != ""]
            return {
                "start_hour": int(start_h),
                "start_minute": int(start_m),
                "end_hour": int(end_h),
                "end_minute": int(end_m),
                "days": days,
            }
        except (TypeError, ValueError):
            return None

    async def _refresh(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        self._rebuild()
        await interaction.response.edit_message(
            embed=sleeptime_embed(interaction.guild),
            view=self,
        )

    async def _on_add(self, interaction: discord.Interaction) -> None:
        if self.selected_start_hour is None or self.selected_end_hour is None:
            await interaction.response.send_message(
                "Pick a **start hour** and **end hour** first, then tap Add.",
                ephemeral=True,
            )
            return

        if self.selected_start_hour == self.selected_end_hour:
            await interaction.response.send_message(
                "Start and end hour must be different "
                "(overnight windows like 22 → 06 are fine).",
                ephemeral=True,
            )
            return

        try:
            added = storage.add_sleeptime_period(
                self.guild_id,
                start_hour=self.selected_start_hour,
                start_minute=0,
                end_hour=self.selected_end_hour,
                end_minute=0,
                days=self.selected_days,
            )
        except ValueError:
            await interaction.response.send_message(
                "That sleeptime window is invalid.",
                ephemeral=True,
            )
            return

        if not added:
            await interaction.response.send_message(
                "That sleeptime period is already configured.",
                ephemeral=True,
            )
            return

        await self._refresh(interaction)

    async def _on_done(self, interaction: discord.Interaction) -> None:
        periods = storage.get_sleeptime_periods(self.guild_id)
        if periods:
            listing = "; ".join(
                storage.format_sleeptime_period(p) for p in periods
            )
            content = f"Saved sleeptime (CT): **{listing}**."
        else:
            content = "No sleeptime periods saved — automatic alerts are never silenced."
        await interaction.response.edit_message(
            content=content,
            embed=None,
            view=None,
        )
        self.stop()


def _shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    month += delta
    while month < 1:
        month += 12
        year -= 1
    while month > 12:
        month -= 12
        year += 1
    return year, month


def _month_in_calendar_range(year: int, month: int) -> bool:
    return (
        (year, month) >= (CALENDAR_MIN_YEAR, CALENDAR_MIN_MONTH)
        and (year, month) <= (CALENDAR_MAX_YEAR, CALENDAR_MAX_MONTH)
    )


def _clamp_calendar_month(year: int, month: int) -> tuple[int, int]:
    if (year, month) < (CALENDAR_MIN_YEAR, CALENDAR_MIN_MONTH):
        return CALENDAR_MIN_YEAR, CALENDAR_MIN_MONTH
    if (year, month) > (CALENDAR_MAX_YEAR, CALENDAR_MAX_MONTH):
        return CALENDAR_MAX_YEAR, CALENDAR_MAX_MONTH
    return year, month


class CalendarPanelView(discord.ui.View):
    """Ephemeral Corps calendar: month overview, event-day buttons, day detail."""

    def __init__(
        self,
        *,
        user_id: int,
        guild_id: int | None,
        year: int,
        month: int,
        by_day: dict[int, list[CorpsEvent]],
        retrieved_at: str,
        selected_day: int | None = None,
    ) -> None:
        super().__init__(timeout=300)
        self.user_id = user_id
        self.guild_id = guild_id
        self.year = year
        self.month = month
        self.by_day = by_day
        self.retrieved_at = retrieved_at
        self.selected_day = selected_day
        self._rebuild()

    @classmethod
    async def open_current_month(
        cls,
        *,
        user_id: int,
        guild_id: int | None,
    ) -> tuple[discord.Embed, CalendarPanelView]:
        now = datetime.now(CENTRAL_TZ)
        year, month = _clamp_calendar_month(now.year, now.month)
        return await cls.open_month(
            user_id=user_id, guild_id=guild_id, year=year, month=month
        )

    @classmethod
    async def open_month(
        cls,
        *,
        user_id: int,
        guild_id: int | None,
        year: int,
        month: int,
    ) -> tuple[discord.Embed, CalendarPanelView]:
        year, month = _clamp_calendar_month(year, month)
        events, retrieved_at = await get_guild_month_events(year, month, guild_id)
        by_day = index_events_by_day(events, year, month)
        view = cls(
            user_id=user_id,
            guild_id=guild_id,
            year=year,
            month=month,
            by_day=by_day,
            retrieved_at=retrieved_at,
        )
        return (
            build_calendar_month_embed(
                year, month, by_day, retrieved_at=retrieved_at
            ),
            view,
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "Only the person who ran `/calendar` can use these controls.",
                ephemeral=True,
            )
            return False
        return True

    async def on_timeout(self) -> None:
        self.stop()

    def _rebuild(self) -> None:
        self.clear_items()
        button_days = day_buttons_for_month(self.by_day)

        for index, day in enumerate(button_days):
            style = (
                discord.ButtonStyle.primary
                if self.selected_day == day
                else discord.ButtonStyle.success
            )
            button = discord.ui.Button(
                label=day_button_label(day, self.month, self.by_day.get(day, [])),
                style=style,
                custom_id=f"cal:day:{day}",
                row=index // 5,
            )
            button.callback = self._make_day_callback(day)
            self.add_item(button)

        nav_row = 4
        can_prev = _month_in_calendar_range(*_shift_month(self.year, self.month, -1))
        can_next = _month_in_calendar_range(*_shift_month(self.year, self.month, 1))

        prev_btn = discord.ui.Button(
            label="Previous",
            emoji="◀️",
            style=discord.ButtonStyle.secondary,
            custom_id="cal:prev",
            row=nav_row,
            disabled=not can_prev,
        )
        prev_btn.callback = self._prev_month
        self.add_item(prev_btn)

        next_btn = discord.ui.Button(
            label="Next",
            emoji="▶️",
            style=discord.ButtonStyle.secondary,
            custom_id="cal:next",
            row=nav_row,
            disabled=not can_next,
        )
        next_btn.callback = self._next_month
        self.add_item(next_btn)

        if self.selected_day is not None:
            back_btn = discord.ui.Button(
                label="Back",
                emoji="↩️",
                style=discord.ButtonStyle.primary,
                custom_id="cal:back",
                row=nav_row,
            )
            back_btn.callback = self._back_to_month
            self.add_item(back_btn)

        close_btn = discord.ui.Button(
            label="Close",
            emoji="✖️",
            style=discord.ButtonStyle.danger,
            custom_id="cal:close",
            row=nav_row,
        )
        close_btn.callback = self._close
        self.add_item(close_btn)

    def _make_day_callback(self, day: int):
        async def _callback(interaction: discord.Interaction) -> None:
            self.selected_day = day
            self._rebuild()
            await interaction.response.edit_message(
                embed=build_calendar_day_embed(
                    self.year,
                    self.month,
                    day,
                    self.by_day.get(day, []),
                    retrieved_at=self.retrieved_at,
                ),
                view=self,
            )

        return _callback

    async def _back_to_month(self, interaction: discord.Interaction) -> None:
        self.selected_day = None
        self._rebuild()
        await interaction.response.edit_message(
            embed=build_calendar_month_embed(
                self.year,
                self.month,
                self.by_day,
                retrieved_at=self.retrieved_at,
            ),
            view=self,
        )

    async def _load_month(
        self,
        interaction: discord.Interaction,
        year: int,
        month: int,
    ) -> None:
        year, month = _clamp_calendar_month(year, month)
        await interaction.response.defer()
        try:
            events, retrieved_at = await get_guild_month_events(
                year, month, self.guild_id
            )
        except Exception:
            log.exception("Failed to fetch Corps calendar for %04d-%02d", year, month)
            await interaction.followup.send(
                "Could not reach the Corps events calendar right now.",
                ephemeral=True,
            )
            return

        self.year = year
        self.month = month
        self.by_day = index_events_by_day(events, year, month)
        self.retrieved_at = retrieved_at
        self.selected_day = None
        self._rebuild()
        await interaction.edit_original_response(
            embed=build_calendar_month_embed(
                year, month, self.by_day, retrieved_at=retrieved_at
            ),
            view=self,
        )

    async def _prev_month(self, interaction: discord.Interaction) -> None:
        year, month = _shift_month(self.year, self.month, -1)
        if not _month_in_calendar_range(year, month):
            await interaction.response.send_message(
                "Calendar browsing starts at January 2025.",
                ephemeral=True,
            )
            return
        await self._load_month(interaction, year, month)

    async def _next_month(self, interaction: discord.Interaction) -> None:
        year, month = _shift_month(self.year, self.month, 1)
        if not _month_in_calendar_range(year, month):
            await interaction.response.send_message(
                "Calendar browsing ends at December 2028.",
                ephemeral=True,
            )
            return
        await self._load_month(interaction, year, month)

    async def _close(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(
            content="Calendar closed.",
            embed=None,
            view=None,
        )
        self.stop()


def calendar_admin_embed(
    year: int,
    month: int,
    events: list[CorpsEvent],
    hidden_ids: set[int],
) -> discord.Embed:
    month_name = datetime(year, month, 1).strftime("%B %Y")
    if not events:
        listing = "_No Corps or custom events in this month._"
    else:
        lines: list[str] = []
        for event in events:
            date_label = event.start.astimezone(CENTRAL_TZ).strftime("%m/%d")
            emojis = "".join(display_emojis(event))
            mid = f" {emojis}" if emojis else ""
            tags: list[str] = []
            if event.is_custom:
                tags.append("custom")
            elif event.id in hidden_ids:
                tags.append("hidden")
            tag = f" _({'/'.join(tags)})_" if tags else ""
            lines.append(f"• **{date_label}**{mid} — {event.title}{tag}")
        listing = "\n".join(lines)
    return widen_embed(
        discord.Embed(
            title=f"Calendar admin — {month_name}",
            description=(
                "Edits apply **only to this server**.\n"
                "Select an event to **Edit** or **Remove**, or **Add** a custom event.\n\n"
                f"**Events**\n{listing}"
            ),
            color=AGGIE_MAROON,
        )
    )


class CalendarAddEventModal(discord.ui.Modal, title="Add calendar event"):
    event_date = discord.ui.TextInput(
        label="Date (YYYY-MM-DD)",
        placeholder="2026-07-25",
        min_length=10,
        max_length=10,
        required=True,
    )
    event_name = discord.ui.TextInput(
        label="Event name",
        placeholder="Unit BBQ",
        min_length=1,
        max_length=100,
        required=True,
    )
    event_emoji = discord.ui.TextInput(
        label="Emoji (optional)",
        placeholder="🎉",
        required=False,
        max_length=16,
    )

    def __init__(self, panel: CalendarAdminPanelView) -> None:
        super().__init__()
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction) -> None:
        raw_date = str(self.event_date.value).strip()
        try:
            parsed = datetime.strptime(raw_date, "%Y-%m-%d").date()
        except ValueError:
            await interaction.response.send_message(
                "Date must be YYYY-MM-DD (example: 2026-07-25).",
                ephemeral=True,
            )
            return
        if not _month_in_calendar_range(parsed.year, parsed.month):
            await interaction.response.send_message(
                "Date must fall between January 2025 and December 2028.",
                ephemeral=True,
            )
            return
        title = str(self.event_name.value).strip()
        if not title:
            await interaction.response.send_message(
                "Event name is required.",
                ephemeral=True,
            )
            return
        emoji = str(self.event_emoji.value or "").strip()
        storage.add_guild_custom_event(
            self.panel.guild_id,
            title=title,
            year=parsed.year,
            month=parsed.month,
            day=parsed.day,
            emoji=emoji,
        )
        self.panel.year = parsed.year
        self.panel.month = parsed.month
        self.panel.selected_key = None
        await self.panel._reload(interaction)


class CalendarEditEventModal(discord.ui.Modal, title="Edit calendar event"):
    event_name = discord.ui.TextInput(
        label="Event name",
        min_length=1,
        max_length=100,
        required=True,
    )
    event_emoji = discord.ui.TextInput(
        label="Emoji (blank = none)",
        placeholder="Leave blank to show no emoji",
        required=False,
        max_length=16,
    )

    def __init__(self, panel: CalendarAdminPanelView, event: CorpsEvent) -> None:
        super().__init__()
        self.panel = panel
        self.event = event
        self.event_name.default = event.title
        current = ""
        if event.emoji_override is not None:
            current = event.emoji_override
        else:
            current = "".join(display_emojis(event))
        self.event_emoji.default = current

    async def on_submit(self, interaction: discord.Interaction) -> None:
        title = str(self.event_name.value).strip()
        if not title:
            await interaction.response.send_message(
                "Event name is required.",
                ephemeral=True,
            )
            return
        emoji = str(self.event_emoji.value or "").strip()
        if self.event.is_custom:
            ok = storage.update_guild_custom_event(
                self.panel.guild_id,
                self.event.id,
                title=title,
                emoji=emoji,
            )
            if not ok:
                await interaction.response.send_message(
                    "That custom event was not found.",
                    ephemeral=True,
                )
                return
        else:
            storage.set_guild_corps_override(
                self.panel.guild_id,
                self.event.id,
                title=title,
                emoji=emoji,
            )
        self.panel.selected_key = self.event.storage_key
        await self.panel._reload(interaction)


class CalendarAdminPanelView(discord.ui.View):
    """Per-guild calendar overlay editor (add / edit / remove)."""

    def __init__(
        self,
        *,
        guild_id: int,
        user_id: int,
        year: int,
        month: int,
        events: list[CorpsEvent],
        hidden_ids: set[int],
    ) -> None:
        super().__init__(timeout=300)
        self.guild_id = guild_id
        self.user_id = user_id
        self.year = year
        self.month = month
        self.events = events
        self.hidden_ids = hidden_ids
        self.selected_key: str | None = None
        self._rebuild()

    @classmethod
    async def open_current(
        cls,
        *,
        guild_id: int,
        user_id: int,
    ) -> tuple[discord.Embed, CalendarAdminPanelView]:
        now = datetime.now(CENTRAL_TZ)
        year, month = _clamp_calendar_month(now.year, now.month)
        return await cls.open_month(guild_id=guild_id, user_id=user_id, year=year, month=month)

    @classmethod
    async def open_month(
        cls,
        *,
        guild_id: int,
        user_id: int,
        year: int,
        month: int,
    ) -> tuple[discord.Embed, CalendarAdminPanelView]:
        year, month = _clamp_calendar_month(year, month)
        events, _retrieved, hidden = await get_guild_month_admin_events(
            year, month, guild_id
        )
        view = cls(
            guild_id=guild_id,
            user_id=user_id,
            year=year,
            month=month,
            events=events,
            hidden_ids=hidden,
        )
        return calendar_admin_embed(year, month, events, hidden), view

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "Only the person who ran `/calendar_admin` can use these controls.",
                ephemeral=True,
            )
            return False
        return True

    async def on_timeout(self) -> None:
        self.stop()

    def _selected_event(self) -> CorpsEvent | None:
        if not self.selected_key:
            return None
        for event in self.events:
            if event.storage_key == self.selected_key:
                return event
        return None

    def _rebuild(self) -> None:
        self.clear_items()

        options: list[discord.SelectOption] = []
        for event in self.events[:25]:
            date_label = event.start.astimezone(CENTRAL_TZ).strftime("%m/%d")
            emojis = "".join(display_emojis(event))
            prefix = f"{emojis} " if emojis else ""
            mark = ""
            if event.is_custom:
                mark = " [custom]"
            elif event.id in self.hidden_ids:
                mark = " [hidden]"
            label = f"{date_label} {prefix}{event.title}{mark}"
            options.append(
                discord.SelectOption(
                    label=label[:100],
                    value=event.storage_key,
                    default=self.selected_key == event.storage_key,
                )
            )
        if not options:
            options.append(
                discord.SelectOption(
                    label="No events this month",
                    value="none",
                    default=True,
                )
            )

        select = discord.ui.Select(
            placeholder="Select an event…",
            options=options,
            min_values=1,
            max_values=1,
            row=0,
            disabled=not self.events,
        )

        async def on_select(interaction: discord.Interaction) -> None:
            value = select.values[0]
            self.selected_key = None if value == "none" else value
            self._rebuild()
            await interaction.response.edit_message(
                embed=calendar_admin_embed(
                    self.year, self.month, self.events, self.hidden_ids
                ),
                view=self,
            )

        select.callback = on_select
        self.add_item(select)

        add_btn = discord.ui.Button(
            label="Add",
            emoji="➕",
            style=discord.ButtonStyle.success,
            row=1,
        )
        add_btn.callback = self._on_add
        self.add_item(add_btn)

        edit_btn = discord.ui.Button(
            label="Edit",
            emoji="✏️",
            style=discord.ButtonStyle.primary,
            row=1,
            disabled=self._selected_event() is None,
        )
        edit_btn.callback = self._on_edit
        self.add_item(edit_btn)

        remove_btn = discord.ui.Button(
            label="Remove",
            emoji="🗑️",
            style=discord.ButtonStyle.danger,
            row=1,
            disabled=self._selected_event() is None,
        )
        remove_btn.callback = self._on_remove
        self.add_item(remove_btn)

        can_prev = _month_in_calendar_range(*_shift_month(self.year, self.month, -1))
        can_next = _month_in_calendar_range(*_shift_month(self.year, self.month, 1))

        prev_btn = discord.ui.Button(
            label="Previous",
            emoji="◀️",
            style=discord.ButtonStyle.secondary,
            row=2,
            disabled=not can_prev,
        )
        prev_btn.callback = self._prev_month
        self.add_item(prev_btn)

        next_btn = discord.ui.Button(
            label="Next",
            emoji="▶️",
            style=discord.ButtonStyle.secondary,
            row=2,
            disabled=not can_next,
        )
        next_btn.callback = self._next_month
        self.add_item(next_btn)

        done_btn = discord.ui.Button(
            label="Done",
            style=discord.ButtonStyle.secondary,
            row=2,
        )
        done_btn.callback = self._on_done
        self.add_item(done_btn)

    async def _reload(self, interaction: discord.Interaction) -> None:
        events, _retrieved, hidden = await get_guild_month_admin_events(
            self.year, self.month, self.guild_id
        )
        self.events = events
        self.hidden_ids = hidden
        if self.selected_key and not any(
            e.storage_key == self.selected_key for e in events
        ):
            self.selected_key = None
        self._rebuild()
        embed = calendar_admin_embed(
            self.year, self.month, self.events, self.hidden_ids
        )
        if interaction.response.is_done():
            await interaction.edit_original_response(embed=embed, view=self)
        else:
            await interaction.response.edit_message(embed=embed, view=self)

    async def _on_add(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(CalendarAddEventModal(self))

    async def _on_edit(self, interaction: discord.Interaction) -> None:
        event = self._selected_event()
        if event is None:
            await interaction.response.send_message(
                "Select an event first.",
                ephemeral=True,
            )
            return
        await interaction.response.send_modal(CalendarEditEventModal(self, event))

    async def _on_remove(self, interaction: discord.Interaction) -> None:
        event = self._selected_event()
        if event is None:
            await interaction.response.send_message(
                "Select an event first.",
                ephemeral=True,
            )
            return
        if event.is_custom:
            storage.delete_guild_custom_event(self.guild_id, event.id)
        else:
            storage.hide_guild_corps_event(self.guild_id, event.id)
        self.selected_key = None
        await self._reload(interaction)

    async def _load_month(
        self,
        interaction: discord.Interaction,
        year: int,
        month: int,
    ) -> None:
        year, month = _clamp_calendar_month(year, month)
        await interaction.response.defer()
        try:
            events, _retrieved, hidden = await get_guild_month_admin_events(
                year, month, self.guild_id
            )
        except Exception:
            log.exception(
                "Failed to load calendar admin month %04d-%02d", year, month
            )
            await interaction.followup.send(
                "Could not load calendar events for that month.",
                ephemeral=True,
            )
            return
        self.year = year
        self.month = month
        self.events = events
        self.hidden_ids = hidden
        self.selected_key = None
        self._rebuild()
        await interaction.edit_original_response(
            embed=calendar_admin_embed(year, month, events, hidden),
            view=self,
        )

    async def _prev_month(self, interaction: discord.Interaction) -> None:
        year, month = _shift_month(self.year, self.month, -1)
        if not _month_in_calendar_range(year, month):
            await interaction.response.send_message(
                "Calendar browsing starts at January 2025.",
                ephemeral=True,
            )
            return
        await self._load_month(interaction, year, month)

    async def _next_month(self, interaction: discord.Interaction) -> None:
        year, month = _shift_month(self.year, self.month, 1)
        if not _month_in_calendar_range(year, month):
            await interaction.response.send_message(
                "Calendar browsing ends at December 2028.",
                ephemeral=True,
            )
            return
        await self._load_month(interaction, year, month)

    async def _on_done(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(
            content="Calendar admin closed. Server overrides are saved.",
            embed=None,
            view=None,
        )
        self.stop()
