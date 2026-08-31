"""Ephemeral Discord UI views for setup, scheduling, help, and calendar."""

from __future__ import annotations

from datetime import date, datetime
from io import BytesIO
from typing import Literal

import discord

import storage
from config import (
    AGGIE_MAROON,
    BUS_MAX_SUBSCRIPTIONS_PER_USER,
    CALENDAR_MAX_MONTH,
    CALENDAR_MAX_YEAR,
    CALENDAR_MIN_MONTH,
    CALENDAR_MIN_YEAR,
    CENTRAL_TZ,
    log,
)
from admin_state import weather_alert_window_phrase
from embeds import widen_embed
from bus import (
    BusRoute,
    BusStop,
    build_bus_eta_embed,
    build_live_bus_map_embed,
    direction_label,
    fetch_next_departures,
    get_live_route_map,
    get_routes,
    get_stops_and_live_map,
    get_stops_and_map,
    route_label,
)
from events import (
    CorpsEvent,
    build_calendar_day_embed,
    build_calendar_month_embed,
    day_button_label,
    day_button_page_count,
    day_buttons_for_month,
    display_emojis,
    filter_events_by_keywords,
    get_guild_month_admin_events,
    get_guild_month_events,
    index_events_by_day,
)
from posting import (
    can_dm_user,
    set_alert_channel,
    set_uod_alert_channel,
    set_weather_alert_channel,
)
from ephemeral_ttl import dismiss_interaction_message
from cogs.errors import member_has_manage_guild

HelpTab = Literal["general", "uod", "weather", "bus", "calendar", "admin", "debug"]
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
_BUS_SELECT_PAGE = 24

_HELP_TABS: dict[HelpTab, tuple[str, str]] = {
    "general": (
        "General",
        (
            "CadetHelper posts **Uniform of the Day** updates from the Corps site, "
            "optional **campus weather** alerts (rain/thunder), and **Aggie Spirit** "
            "live bus ETAs / map plus optional ETA DMs.\n\n"
            "`/help` — this panel (use the buttons below for each topic)\n"
            "`/subscriptions` — manage your personal UOD, weather, and bus DM "
            "subscriptions (works in **server channels or DMs** with the bot)\n"
            "`/ping` — check whether the bot is online and measure latency\n"
            "`/link` — Corps website and apps links"
        ),
    ),
    "uod": (
        "Uniform of the Day",
        (
            "**Anyone**\n"
            "`/uod show` — show the stored UOD privately (no live fetch)\n"
            "`/uod announce` — post the stored UOD in this channel\n"
            "`/uod subscribe` — DM you when UOD differs from the first of the day "
            "(day starts 7 AM CT; global; requires `true`/`false`)\n"
            "`/subscriptions` — same UOD toggle plus weather/bus (also works in DMs)\n\n"
            "**Manage Server** or **Bot Admin**\n"
            "`/uod channel` — set UOD channel (default if unset, else override)\n"
            "`/uod enable` — turn UOD change alerts on or off\n"
            "`/uod daily` — choose which weekdays allow UOD change alerts\n"
            "`/uod auto` — schedule auto UOD times (Central Time; overrides daily)\n"
            "`/uod_forced` — fetch live UOD from the Corps site, update storage, "
            "and alert guilds with change alerts enabled if the image URL changed "
            "(optional `channel` overrides this server's post destination)"
        ),
    ),
    "weather": (
        "Weather",
        (
            "Opt-in rain/thunder alerts for Texas A&M main campus (NWS).\n\n"
            "**Anyone**\n"
            "`/weather show` — live campus outlook, Corps flag, and 3-hour radar GIF\n"
            "`/weather subscribe` — DM you on rain/thunder alerts "
            "(global across servers; requires `true`/`false`)\n"
            "`/subscriptions` — same weather toggle plus UOD/bus (also works in DMs)\n\n"
            "**Manage Server** or **Bot Admin**\n"
            "`/weather enable` — turn campus weather alerts on or off\n"
            "`/weather channel` — set a weather channel override "
            "(otherwise uses the default Channel from `/setup`)\n"
            "`/weather daily` — choose which weekdays allow weather change alerts\n"
            "`/weather auto` — schedule auto weather times (Central Time; overrides daily)\n"
            "`/weather_alert` — post a campus weather alert to this server's "
            "weather channel (same format as automatic alerts, including radar GIF; "
            "optional `channel` overrides the weather/default channel)"
        ),
    ),
    "bus": (
        "Bus",
        (
            "Aggie Spirit live ETAs / maps and personal ETA DMs "
            "(global across servers).\n\n"
            "**Anyone**\n"
            "`/bus eta` — pick a route and stop to see the next 3 ETAs plus a "
            "live route map with bus positions\n"
            "`/bus map` — pick a route to see live bus positions on the route map\n"
            "`/bus subscribe` — pick a route, direction, stop, weekdays, and time "
            "(Central Time); shows a live route map when picking stops; "
            "at that time the bot DMs the next 3 bus ETAs\n"
            "`/bus unsubscribe` — remove one of your bus DM subscriptions\n"
            "`/subscriptions` — manage bus (and UOD/weather) DMs from one panel "
            "(also works in DMs with the bot)\n\n"
            "**Manage Server** or **Bot Admin**\n"
            "`/bus_forced` — clear cached route maps and live-fetch the Aggie Spirit "
            "route list now\n\n"
            f"Limit: **{BUS_MAX_SUBSCRIPTIONS_PER_USER}** DM subscriptions per user. "
            "Closed DMs auto-remove all of your bus subscriptions."
        ),
    ),
    "calendar": (
        "Calendar",
        (
            "Corps events calendar (Central Time months; cached from the Tribe "
            "events API).\n\n"
            "**Anyone**\n"
            "`/calendar` — browse Corps events by month and day "
            "(optional `keywords` to show matching events only)\n\n"
            "**Manage Server** or **Bot Admin**\n"
            "`/calendar_admin` — add, edit, or remove events on **this server's** "
            "calendar (stored separately; does not change the Corps site)\n"
            "`/calendar_forced` — mark all cached calendar months stale so the "
            "next view re-fetches from the Corps events site"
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
            "`/sleeptime` — same quiet hours as the setup Sleeptime step "
            "(also available as a standalone command)\n\n"
            "Only **Manage Server** can edit the Bot Admins list in `/setup`.\n\n"
            "See the **UOD**, **Weather**, **Bus**, and **Calendar** tabs for those "
            "commands."
        ),
    ),
    "debug": (
        "Debug",
        (
            "Tools for verifying the bot.\n\n"
            "`/ping` — WebSocket + round-trip latency\n"
            "`/uptime` — how long the bot process has been online"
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
        label="Bus",
        style=discord.ButtonStyle.secondary,
        custom_id="help:bus",
        row=0,
    )
    async def tab_bus(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        await self._switch(interaction, "bus")

    @discord.ui.button(
        label="Calendar",
        style=discord.ButtonStyle.secondary,
        custom_id="help:calendar",
        row=0,
    )
    async def tab_calendar(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        await self._switch(interaction, "calendar")

    @discord.ui.button(
        label="Admin",
        style=discord.ButtonStyle.secondary,
        custom_id="help:admin",
        row=1,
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
        row=1,
    )
    async def tab_debug(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        await self._switch(interaction, "debug")


def subscriptions_embed(user_id: int) -> discord.Embed:
    """Status embed for personal UOD / weather / bus DM subscriptions."""
    uod_on = storage.is_uod_subscriber(user_id)
    weather_on = storage.is_weather_subscriber(user_id)
    bus_subs = storage.get_bus_subscriptions_for_user(user_id)

    uod_line = "On" if uod_on else "Off"
    weather_line = "On" if weather_on else "Off"
    if bus_subs:
        bus_listing = "\n".join(
            f"• {storage.format_bus_subscription(s)}" for s in bus_subs
        )
    else:
        bus_listing = "_None_"

    return widen_embed(
        discord.Embed(
            title="Your CadetHelper subscriptions",
            description=(
                "Personal DMs are **global** (same across every server). "
                "You can manage them here in a server or in a **DM with the bot**.\n\n"
                f"**UOD change DMs:** {uod_line}\n"
                "Alert when the Uniform of the Day differs from the first of the day "
                "(day starts 7:00 AM CT).\n\n"
                f"**Weather alert DMs:** {weather_line}\n"
                "Alert when rain/thunder is forecast for Texas A&M main campus "
                f"(next {weather_alert_window_phrase()}).\n\n"
                f"**Bus ETA DMs** ({len(bus_subs)}/"
                f"{BUS_MAX_SUBSCRIPTIONS_PER_USER})\n"
                f"{bus_listing}\n\n"
                "Use the buttons below to toggle UOD/weather or add/remove bus "
                "schedules."
            ),
            color=AGGIE_MAROON,
        )
    )


class SubscriptionsPanelView(discord.ui.View):
    """Ephemeral panel to manage personal UOD / weather / bus DM subscriptions."""

    def __init__(self, *, user_id: int) -> None:
        super().__init__(timeout=300)
        self.user_id = user_id
        self._sync_toggle_styles()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "Only the person who ran `/subscriptions` can use these controls.",
                ephemeral=True,
            )
            return False
        return True

    async def on_timeout(self) -> None:
        self.stop()

    def _sync_toggle_styles(self) -> None:
        uod_on = storage.is_uod_subscriber(self.user_id)
        weather_on = storage.is_weather_subscriber(self.user_id)
        for child in self.children:
            if not isinstance(child, discord.ui.Button) or child.custom_id is None:
                continue
            if child.custom_id == "subs:uod":
                child.label = f"UOD: {'On' if uod_on else 'Off'}"
                child.style = (
                    discord.ButtonStyle.success
                    if uod_on
                    else discord.ButtonStyle.secondary
                )
            elif child.custom_id == "subs:weather":
                child.label = f"Weather: {'On' if weather_on else 'Off'}"
                child.style = (
                    discord.ButtonStyle.success
                    if weather_on
                    else discord.ButtonStyle.secondary
                )

    async def _refresh(self, interaction: discord.Interaction) -> None:
        self._sync_toggle_styles()
        await interaction.response.edit_message(
            embed=subscriptions_embed(self.user_id),
            view=self,
        )

    async def _ensure_can_receive_dms(
        self,
        interaction: discord.Interaction,
    ) -> bool:
        """True if the bot can DM the user. Skips probe when already in a DM."""
        if interaction.guild is None:
            return True
        if await can_dm_user(interaction.user):
            return True
        await interaction.followup.send(
            "I can't DM you. Enable **Allow direct messages from server members** "
            "in Discord Privacy Settings (for a server we share), then try again.",
            ephemeral=True,
        )
        return False

    @discord.ui.button(
        label="UOD: Off",
        style=discord.ButtonStyle.secondary,
        custom_id="subs:uod",
        row=0,
    )
    async def toggle_uod(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        currently = storage.is_uod_subscriber(self.user_id)
        if currently:
            storage.set_uod_subscriber(self.user_id, False)
            log.info("User %s unsubscribed from UOD DMs via /subscriptions", self.user_id)
            await self._refresh(interaction)
            return

        await interaction.response.defer(ephemeral=True)
        if not await self._ensure_can_receive_dms(interaction):
            return
        storage.set_uod_subscriber(self.user_id, True)
        log.info("User %s subscribed to UOD DMs via /subscriptions", self.user_id)
        self._sync_toggle_styles()
        await interaction.edit_original_response(
            embed=subscriptions_embed(self.user_id),
            view=self,
        )

    @discord.ui.button(
        label="Weather: Off",
        style=discord.ButtonStyle.secondary,
        custom_id="subs:weather",
        row=0,
    )
    async def toggle_weather(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        currently = storage.is_weather_subscriber(self.user_id)
        if currently:
            storage.set_weather_subscriber(self.user_id, False)
            log.info(
                "User %s unsubscribed from weather DMs via /subscriptions",
                self.user_id,
            )
            await self._refresh(interaction)
            return

        await interaction.response.defer(ephemeral=True)
        if not await self._ensure_can_receive_dms(interaction):
            return
        storage.set_weather_subscriber(self.user_id, True)
        log.info("User %s subscribed to weather DMs via /subscriptions", self.user_id)
        self._sync_toggle_styles()
        await interaction.edit_original_response(
            embed=subscriptions_embed(self.user_id),
            view=self,
        )

    @discord.ui.button(
        label="Add bus",
        style=discord.ButtonStyle.primary,
        custom_id="subs:bus_add",
        row=1,
    )
    async def add_bus(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        existing = storage.get_bus_subscriptions_for_user(self.user_id)
        if len(existing) >= BUS_MAX_SUBSCRIPTIONS_PER_USER:
            await interaction.response.send_message(
                f"You already have {BUS_MAX_SUBSCRIPTIONS_PER_USER} bus "
                "subscriptions. Remove one with **Manage bus** first.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        if not await self._ensure_can_receive_dms(interaction):
            return

        try:
            routes = await get_routes()
        except Exception:
            log.exception("Failed to load Aggie Spirit routes for /subscriptions")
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

        view = BusSubscribeView(user_id=self.user_id, routes=routes)
        await interaction.followup.send(
            embed=bus_subscribe_embed(view),
            view=view,
            ephemeral=True,
        )

    @discord.ui.button(
        label="Manage bus",
        style=discord.ButtonStyle.secondary,
        custom_id="subs:bus_manage",
        row=1,
    )
    async def manage_bus(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        existing = storage.get_bus_subscriptions_for_user(self.user_id)
        if not existing:
            await interaction.response.send_message(
                "You have no bus subscriptions. Use **Add bus** to create one.",
                ephemeral=True,
            )
            return

        view = BusUnsubscribeView(user_id=self.user_id)
        await interaction.response.send_message(
            embed=bus_unsubscribe_embed(self.user_id),
            view=view,
            ephemeral=True,
        )

    @discord.ui.button(
        label="Refresh",
        style=discord.ButtonStyle.secondary,
        custom_id="subs:refresh",
        row=2,
    )
    async def refresh(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        await self._refresh(interaction)

    @discord.ui.button(
        label="Close",
        style=discord.ButtonStyle.danger,
        custom_id="subs:close",
        row=2,
    )
    async def close_panel(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        self.stop()
        await dismiss_interaction_message(interaction)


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
                    f"for campus in the next {weather_alert_window_phrase()}, "
                    "then tap **Next**."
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
            self.stop()
            await dismiss_interaction_message(interaction)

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
            self.stop()
            await dismiss_interaction_message(interaction)
            return

        default_id = storage.get_default_channel(interaction.guild.id)
        if default_id is None:
            await interaction.response.send_message(
                "Pick a **default channel** before finishing setup.",
                ephemeral=True,
            )
            return

        storage.set_setup_completed(interaction.guild.id, True)
        storage.touch_guild(interaction.guild.id, interaction.guild.name)

        uod_id = storage.get_uod_channel(interaction.guild.id)
        weather_id = storage.get_weather_channel(interaction.guild.id)
        uod_override = storage.get_uod_channel_override(interaction.guild.id)
        weather_override = storage.get_weather_channel_override(interaction.guild.id)

        parts: list[str] = [f"Default → <#{default_id}>"]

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


def daily_days_embed(
    guild: discord.Guild,
    days: list[int],
    *,
    kind: Literal["uod", "weather"] = "uod",
) -> discord.Embed:
    lines = []
    for weekday, name in enumerate(storage.WEEKDAY_NAMES):
        mark = "✅" if weekday in days else "⬜"
        lines.append(f"{mark} **{name}**")
    selected = ", ".join(storage.WEEKDAY_NAMES[d] for d in days) or "None"
    if kind == "weather":
        title = "Weather change days"
        topic = "weather threat / change alerts"
        auto_cmd = "`/weather auto`"
        auto_topic = "scheduled weather outlooks"
    else:
        title = "UOD change days"
        topic = "UOD change alerts"
        auto_cmd = "`/uod auto`"
        auto_topic = "scheduled UOD posts"
    return widen_embed(
        discord.Embed(
            title=title,
            description=(
                f"Toggle which days **{guild.name}** may receive automatic "
                f"**{topic}** (Central Time weekdays).\n\n"
                + "\n".join(lines)
                + f"\n\nCurrently enabled: **{selected}**\n\n"
                f"This does **not** control {auto_topic} — use {auto_cmd} for those. "
                "Personal DM subscriptions are also unaffected."
            ),
            color=AGGIE_MAROON,
        )
    )


def auto_schedules_embed(
    guild: discord.Guild,
    *,
    kind: Literal["uod", "weather"] = "uod",
) -> discord.Embed:
    if kind == "weather":
        schedules = storage.get_weather_auto_schedules(guild.id)
        title = "Weather auto schedule"
        fetch_blurb = (
            "At each scheduled time the bot live-fetches campus weather and posts "
            "an outlook (with radar GIF when available) to the weather channel. "
            "These times are independent of `/weather daily` (which only gates "
            "threat/change alerts)."
        )
    else:
        schedules = storage.get_auto_schedules(guild.id)
        title = "UOD auto schedule"
        fetch_blurb = (
            "At each scheduled time the bot live-fetches UOD, updates storage, "
            "then posts to the alert channel. These times are independent of "
            "`/uod daily` (which only gates change alerts)."
        )
    if schedules:
        listing = "\n".join(
            f"• {storage.format_schedule(s)} CT" for s in schedules
        )
    else:
        listing = "_No times scheduled yet._"

    return widen_embed(
        discord.Embed(
            title=title,
            description=(
                f"Choose a **day** and **time** (Central Time) for **{guild.name}**, "
                "then tap **Add**.\n\n"
                f"**Scheduled times**\n{listing}\n\n"
                f"{fetch_blurb}"
            ),
            color=AGGIE_MAROON,
        )
    )


class DailyDaysView(discord.ui.View):
    """Toggle Mon–Sun for automatic UOD or weather change alerts."""

    def __init__(
        self,
        *,
        guild_id: int,
        user_id: int,
        kind: Literal["uod", "weather"] = "uod",
    ) -> None:
        super().__init__(timeout=300)
        self.guild_id = guild_id
        self.user_id = user_id
        self.kind: Literal["uod", "weather"] = kind
        self._rebuild_buttons()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "Only the person who ran the command can use these controls.",
                ephemeral=True,
            )
            return False
        return True

    def _get_days(self) -> list[int]:
        if self.kind == "weather":
            return storage.get_weather_daily_days(self.guild_id)
        return storage.get_daily_days(self.guild_id)

    def _toggle_day(self, weekday: int) -> list[int]:
        if self.kind == "weather":
            return storage.toggle_weather_daily_day(self.guild_id, weekday)
        return storage.toggle_daily_day(self.guild_id, weekday)

    def _rebuild_buttons(self) -> None:
        self.clear_items()
        days = set(self._get_days())
        prefix = "wxdaily" if self.kind == "weather" else "uoddaily"
        for weekday, name in enumerate(storage.WEEKDAY_NAMES):
            selected = weekday in days
            button = discord.ui.Button(
                label=name[:3],
                style=(
                    discord.ButtonStyle.success
                    if selected
                    else discord.ButtonStyle.secondary
                ),
                custom_id=f"{prefix}:{weekday}",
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
            days = self._toggle_day(weekday)
            self._rebuild_buttons()
            await interaction.response.edit_message(
                embed=daily_days_embed(interaction.guild, days, kind=self.kind),
                view=self,
            )

        return _callback

    async def _done(self, interaction: discord.Interaction) -> None:
        days = self._get_days()
        selected = ", ".join(storage.WEEKDAY_NAMES[d] for d in days) or "None"
        await interaction.response.edit_message(
            content=f"Saved daily days: **{selected}**.",
            embed=None,
            view=None,
        )
        self.stop()


class AutoScheduleView(discord.ui.View):
    """Add/remove Central Time day+time auto UOD or weather schedules."""

    def __init__(
        self,
        *,
        guild_id: int,
        user_id: int,
        kind: Literal["uod", "weather"] = "uod",
    ) -> None:
        super().__init__(timeout=300)
        self.guild_id = guild_id
        self.user_id = user_id
        self.kind: Literal["uod", "weather"] = kind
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

    def _get_schedules(self) -> list[dict[str, int]]:
        if self.kind == "weather":
            return storage.get_weather_auto_schedules(self.guild_id)
        return storage.get_auto_schedules(self.guild_id)

    def _add_schedule(self, weekday: int, hour: int, minute: int) -> bool:
        if self.kind == "weather":
            return storage.add_weather_auto_schedule(
                self.guild_id, weekday, hour, minute
            )
        return storage.add_auto_schedule(self.guild_id, weekday, hour, minute)

    def _remove_schedule(self, weekday: int, hour: int, minute: int) -> bool:
        if self.kind == "weather":
            return storage.remove_weather_auto_schedule(
                self.guild_id, weekday, hour, minute
            )
        return storage.remove_auto_schedule(self.guild_id, weekday, hour, minute)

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

        schedules = self._get_schedules()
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
                self._remove_schedule(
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
            embed=auto_schedules_embed(interaction.guild, kind=self.kind),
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

        added = self._add_schedule(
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

        await self._refresh(interaction)

    async def _on_done(self, interaction: discord.Interaction) -> None:
        schedules = self._get_schedules()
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
                "• scheduled auto weather posts\n"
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
        day_page: int = 0,
        keywords: list[str] | None = None,
    ) -> None:
        super().__init__(timeout=300)
        self.user_id = user_id
        self.guild_id = guild_id
        self.year = year
        self.month = month
        self.by_day = by_day
        self.retrieved_at = retrieved_at
        self.selected_day = selected_day
        self.day_page = day_page
        self.keywords = list(keywords or [])
        self._rebuild()

    def _month_embed(self) -> discord.Embed:
        return build_calendar_month_embed(
            self.year,
            self.month,
            self.by_day,
            retrieved_at=self.retrieved_at,
            keywords=self.keywords,
        )

    @classmethod
    async def open_current_month(
        cls,
        *,
        user_id: int,
        guild_id: int | None,
        keywords: list[str] | None = None,
    ) -> tuple[discord.Embed, CalendarPanelView]:
        now = datetime.now(CENTRAL_TZ)
        year, month = _clamp_calendar_month(now.year, now.month)
        return await cls.open_month(
            user_id=user_id,
            guild_id=guild_id,
            year=year,
            month=month,
            keywords=keywords,
        )

    @classmethod
    async def open_month(
        cls,
        *,
        user_id: int,
        guild_id: int | None,
        year: int,
        month: int,
        keywords: list[str] | None = None,
    ) -> tuple[discord.Embed, CalendarPanelView]:
        year, month = _clamp_calendar_month(year, month)
        events, retrieved_at = await get_guild_month_events(year, month, guild_id)
        by_day = index_events_by_day(
            filter_events_by_keywords(events, keywords), year, month
        )
        view = cls(
            user_id=user_id,
            guild_id=guild_id,
            year=year,
            month=month,
            by_day=by_day,
            retrieved_at=retrieved_at,
            keywords=keywords,
        )
        return view._month_embed(), view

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
        page_count = day_button_page_count(self.by_day)
        self.day_page %= page_count
        button_days = day_buttons_for_month(self.by_day, page=self.day_page)
        needs_page_btn = page_count > 1

        today = datetime.now(CENTRAL_TZ).date()
        for index, day in enumerate(button_days):
            if self.selected_day == day:
                style = discord.ButtonStyle.primary
            elif date(self.year, self.month, day) < today:
                style = discord.ButtonStyle.secondary
            else:
                style = discord.ButtonStyle.success
            button = discord.ui.Button(
                label=day_button_label(day, self.month, self.by_day.get(day, [])),
                style=style,
                custom_id=f"cal:day:{day}",
                row=index // 5,
            )
            button.callback = self._make_day_callback(day)
            self.add_item(button)

        if needs_page_btn:
            page_btn = discord.ui.Button(
                label=f"More ({self.day_page + 1}/{page_count})",
                emoji="↪️",
                style=discord.ButtonStyle.secondary,
                custom_id="cal:daypage",
                row=len(button_days) // 5,
            )
            page_btn.callback = self._next_day_page
            self.add_item(page_btn)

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

    async def _next_day_page(self, interaction: discord.Interaction) -> None:
        page_count = day_button_page_count(self.by_day)
        self.day_page = (self.day_page + 1) % page_count
        self._rebuild()
        if self.selected_day is None:
            embed = self._month_embed()
        else:
            embed = build_calendar_day_embed(
                self.year,
                self.month,
                self.selected_day,
                self.by_day.get(self.selected_day, []),
                retrieved_at=self.retrieved_at,
            )
        await interaction.response.edit_message(embed=embed, view=self)

    async def _back_to_month(self, interaction: discord.Interaction) -> None:
        self.selected_day = None
        self._rebuild()
        await interaction.response.edit_message(
            embed=self._month_embed(),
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
        self.by_day = index_events_by_day(
            filter_events_by_keywords(events, self.keywords), year, month
        )
        self.retrieved_at = retrieved_at
        self.selected_day = None
        self.day_page = 0
        self._rebuild()
        await interaction.edit_original_response(
            embed=self._month_embed(),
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
        self.stop()
        await dismiss_interaction_message(interaction)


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
        self.stop()
        await dismiss_interaction_message(interaction)


def bus_subscribe_embed(view: "BusSubscribeView") -> discord.Embed:
    if view.step == "route":
        existing = storage.get_bus_subscriptions_for_user(view.user_id)
        listing = (
            "\n".join(f"• {storage.format_bus_subscription(s)}" for s in existing)
            if existing
            else "_None yet._"
        )
        body = (
            "CadetHelper can DM you the **next 3 Aggie Spirit bus ETAs** at a "
            "time you choose (Central Time).\n\n"
            "**1.** Choose a **bus route** below.\n"
            "**2.** Pick a **stop** (and switch inbound/outbound if needed).\n"
            "**3.** Choose **weekdays** + **time**, then tap **Subscribe**.\n\n"
            f"You can save up to **{BUS_MAX_SUBSCRIPTIONS_PER_USER}** "
            "subscriptions. Use `/bus unsubscribe` to remove one.\n\n"
            f"**Your subscriptions**\n{listing}"
        )
        title = "Bus subscribe — choose a route"
    elif view.step == "stop":
        route = view.selected_route
        assert route is not None
        _dkey, dname, dest = view.current_direction
        body = (
            f"Route: **{route_label(route)}**\n"
            f"Direction: **{direction_label(dname, dest)}**\n\n"
            "Choose a **stop**, or tap **Change direction** to switch "
            "inbound/outbound (or end destination). "
            "A route map is attached when available."
        )
        title = "Bus subscribe — choose a stop"
        embed = widen_embed(
            discord.Embed(title=title, description=body, color=AGGIE_MAROON)
        )
        if view.map_bytes:
            embed.set_image(url="attachment://route_map.png")
        return embed
    else:
        route = view.selected_route
        stop = view.selected_stop
        assert route is not None and stop is not None
        _dkey, dname, dest = view.current_direction
        days = view.selected_days
        if days:
            day_bit = ", ".join(storage.WEEKDAY_NAMES[d] for d in sorted(days))
        else:
            day_bit = "_none selected_"
        time_bit = (
            f"{view.selected_hour:02d}:{view.selected_minute:02d}"
            if view.selected_hour is not None and view.selected_minute is not None
            else "_not set_"
        )
        body = (
            f"Route: **{route_label(route)}**\n"
            f"Direction: **{direction_label(dname, dest)}**\n"
            f"Stop: **{stop.name}** (`{stop.code}`)\n\n"
            "Choose **weekdays**, **hour**, and **minute** (Central Time), "
            "then tap **Subscribe**.\n\n"
            f"**Days:** {day_bit}\n"
            f"**Time:** {time_bit} CT"
        )
        title = "Bus subscribe — choose days & time"

    return widen_embed(
        discord.Embed(title=title, description=body, color=AGGIE_MAROON)
    )


def bus_unsubscribe_embed(user_id: int) -> discord.Embed:
    existing = storage.get_bus_subscriptions_for_user(user_id)
    listing = (
        "\n".join(f"• {storage.format_bus_subscription(s)}" for s in existing)
        if existing
        else "_You have no bus subscriptions._"
    )
    return widen_embed(
        discord.Embed(
            title="Bus unsubscribe",
            description=(
                "Select a subscription to remove, then tap **Remove**.\n\n"
                f"**Your subscriptions**\n{listing}"
            ),
            color=AGGIE_MAROON,
        )
    )


class BusSubscribeView(discord.ui.View):
    """Multi-step ephemeral panel: route → stop/direction → days/time."""

    def __init__(self, *, user_id: int, routes: list[BusRoute]) -> None:
        super().__init__(timeout=300)
        self.user_id = user_id
        self.routes = routes
        self.step: Literal["route", "stop", "schedule"] = "route"
        self.route_page = 0
        self.stop_page = 0
        self.selected_route: BusRoute | None = None
        self.direction_index = 0
        self.stops: list[BusStop] = []
        self.map_bytes: bytes | None = None
        self.selected_stop: BusStop | None = None
        self.selected_days: set[int] = set(storage.DEFAULT_DAILY_DAYS)
        self.selected_hour: int | None = None
        self.selected_minute: int | None = None
        self._rebuild()

    @property
    def current_direction(self) -> tuple[str, str, str]:
        assert self.selected_route is not None
        dirs = self.selected_route.directions
        if not dirs:
            return ("", "Unknown", "")
        return dirs[self.direction_index % len(dirs)]

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "Only the person who ran `/bus subscribe` can use these controls.",
                ephemeral=True,
            )
            return False
        return True

    async def _load_current_direction(self) -> None:
        assert self.selected_route is not None
        dkey, _, _ = self.current_direction
        self.stops, self.map_bytes = await get_stops_and_map(
            self.selected_route.key,
            dkey,
        )

    def _stop_step_kwargs(self) -> dict:
        embed = bus_subscribe_embed(self)
        kwargs: dict = {"embed": embed, "view": self}
        if self.map_bytes:
            kwargs["attachments"] = [
                discord.File(BytesIO(self.map_bytes), filename="route_map.png")
            ]
        else:
            kwargs["attachments"] = []
        return kwargs

    async def on_timeout(self) -> None:
        self.stop()

    def _rebuild(self) -> None:
        self.clear_items()
        if self.step == "route":
            self._build_route_step()
        elif self.step == "stop":
            self._build_stop_step()
        else:
            self._build_schedule_step()

    def _build_route_step(self) -> None:
        start = self.route_page * _BUS_SELECT_PAGE
        page = self.routes[start : start + _BUS_SELECT_PAGE]
        if not page:
            return
        select = discord.ui.Select(
            placeholder="Bus route…",
            options=[
                discord.SelectOption(
                    label=route_label(r)[:100],
                    value=r.key,
                    description=(r.name[:100] if r.short_name else None),
                )
                for r in page
            ],
            min_values=1,
            max_values=1,
            row=0,
        )

        async def on_route(interaction: discord.Interaction) -> None:
            key = select.values[0]
            route = next((r for r in self.routes if r.key == key), None)
            if route is None:
                await interaction.response.send_message(
                    "That route is no longer available. Close and try again.",
                    ephemeral=True,
                )
                return
            if not route.directions:
                await interaction.response.send_message(
                    "That route has no directions right now. Pick another.",
                    ephemeral=True,
                )
                return
            await interaction.response.defer()
            self.selected_route = route
            self.direction_index = 0
            self.selected_stop = None
            self.stop_page = 0
            try:
                await self._load_current_direction()
            except Exception:
                log.exception("Failed to load stops for route %s", route.key)
                await interaction.followup.send(
                    "Could not load stops for that route. Try again later.",
                    ephemeral=True,
                )
                return
            self.step = "stop"
            self._rebuild()
            await interaction.edit_original_response(**self._stop_step_kwargs())

        select.callback = on_route
        self.add_item(select)

        if len(self.routes) > _BUS_SELECT_PAGE:
            prev_btn = discord.ui.Button(
                label="Prev routes",
                style=discord.ButtonStyle.secondary,
                row=1,
                disabled=self.route_page <= 0,
            )
            next_btn = discord.ui.Button(
                label="Next routes",
                style=discord.ButtonStyle.secondary,
                row=1,
                disabled=start + _BUS_SELECT_PAGE >= len(self.routes),
            )

            async def on_prev(interaction: discord.Interaction) -> None:
                self.route_page = max(0, self.route_page - 1)
                self._rebuild()
                await interaction.response.edit_message(
                    embed=bus_subscribe_embed(self),
                    view=self,
                )

            async def on_next(interaction: discord.Interaction) -> None:
                self.route_page += 1
                self._rebuild()
                await interaction.response.edit_message(
                    embed=bus_subscribe_embed(self),
                    view=self,
                )

            prev_btn.callback = on_prev
            next_btn.callback = on_next
            self.add_item(prev_btn)
            self.add_item(next_btn)

        cancel = discord.ui.Button(
            label="Cancel",
            style=discord.ButtonStyle.danger,
            row=2,
        )
        cancel.callback = self._on_cancel
        self.add_item(cancel)

    def _build_stop_step(self) -> None:
        start = self.stop_page * _BUS_SELECT_PAGE
        page = self.stops[start : start + _BUS_SELECT_PAGE]
        if page:
            select = discord.ui.Select(
                placeholder="Bus stop…",
                options=[
                    discord.SelectOption(
                        label=s.name[:100],
                        value=s.code,
                        description=f"Stop {s.code}"[:100],
                    )
                    for s in page
                ],
                min_values=1,
                max_values=1,
                row=0,
            )

            async def on_stop(interaction: discord.Interaction) -> None:
                code = select.values[0]
                stop = next((s for s in self.stops if s.code == code), None)
                if stop is None:
                    await interaction.response.send_message(
                        "That stop is no longer available.",
                        ephemeral=True,
                    )
                    return
                self.selected_stop = stop
                self.step = "schedule"
                self._rebuild()
                await interaction.response.edit_message(
                    embed=bus_subscribe_embed(self),
                    view=self,
                    attachments=[],
                )

            select.callback = on_stop
            self.add_item(select)
        elif self.selected_route is not None:
            # No stops — still allow direction change / back
            pass

        dir_btn = discord.ui.Button(
            label="Change direction",
            style=discord.ButtonStyle.primary,
            row=1,
            disabled=(
                self.selected_route is None
                or len(self.selected_route.directions) <= 1
            ),
        )
        dir_btn.callback = self._on_change_direction
        self.add_item(dir_btn)

        if len(self.stops) > _BUS_SELECT_PAGE:
            prev_btn = discord.ui.Button(
                label="Prev stops",
                style=discord.ButtonStyle.secondary,
                row=2,
                disabled=self.stop_page <= 0,
            )
            next_btn = discord.ui.Button(
                label="Next stops",
                style=discord.ButtonStyle.secondary,
                row=2,
                disabled=start + _BUS_SELECT_PAGE >= len(self.stops),
            )

            async def on_prev(interaction: discord.Interaction) -> None:
                self.stop_page = max(0, self.stop_page - 1)
                self._rebuild()
                await interaction.response.edit_message(**self._stop_step_kwargs())

            async def on_next(interaction: discord.Interaction) -> None:
                self.stop_page += 1
                self._rebuild()
                await interaction.response.edit_message(**self._stop_step_kwargs())

            prev_btn.callback = on_prev
            next_btn.callback = on_next
            self.add_item(prev_btn)
            self.add_item(next_btn)

        back = discord.ui.Button(
            label="Back",
            style=discord.ButtonStyle.secondary,
            row=3,
        )
        back.callback = self._on_back_to_route
        self.add_item(back)

        cancel = discord.ui.Button(
            label="Cancel",
            style=discord.ButtonStyle.danger,
            row=3,
        )
        cancel.callback = self._on_cancel
        self.add_item(cancel)

    def _build_schedule_step(self) -> None:
        day_select = discord.ui.Select(
            placeholder="Weekdays…",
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
            row=0,
        )

        async def on_days(interaction: discord.Interaction) -> None:
            self.selected_days = {int(v) for v in day_select.values}
            self._rebuild()
            await interaction.response.edit_message(
                embed=bus_subscribe_embed(self),
                view=self,
            )

        day_select.callback = on_days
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
            self._rebuild()
            await interaction.response.edit_message(
                embed=bus_subscribe_embed(self),
                view=self,
            )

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
            self._rebuild()
            await interaction.response.edit_message(
                embed=bus_subscribe_embed(self),
                view=self,
            )

        minute_select.callback = on_minute
        self.add_item(minute_select)

        save = discord.ui.Button(
            label="Subscribe",
            style=discord.ButtonStyle.success,
            row=3,
        )
        save.callback = self._on_subscribe
        self.add_item(save)

        back = discord.ui.Button(
            label="Back",
            style=discord.ButtonStyle.secondary,
            row=3,
        )
        back.callback = self._on_back_to_stop
        self.add_item(back)

        cancel = discord.ui.Button(
            label="Cancel",
            style=discord.ButtonStyle.danger,
            row=4,
        )
        cancel.callback = self._on_cancel
        self.add_item(cancel)

    async def _on_change_direction(self, interaction: discord.Interaction) -> None:
        if self.selected_route is None or len(self.selected_route.directions) <= 1:
            await interaction.response.send_message(
                "This route has only one direction.",
                ephemeral=True,
            )
            return
        await interaction.response.defer()
        self.direction_index = (self.direction_index + 1) % len(
            self.selected_route.directions
        )
        self.selected_stop = None
        self.stop_page = 0
        try:
            await self._load_current_direction()
        except Exception:
            log.exception(
                "Failed to load stops after direction change for %s",
                self.selected_route.key,
            )
            await interaction.followup.send(
                "Could not load stops for that direction. Try again later.",
                ephemeral=True,
            )
            return
        self._rebuild()
        await interaction.edit_original_response(**self._stop_step_kwargs())

    async def _on_back_to_route(self, interaction: discord.Interaction) -> None:
        self.step = "route"
        self.selected_route = None
        self.selected_stop = None
        self.stops = []
        self.map_bytes = None
        self._rebuild()
        await interaction.response.edit_message(
            embed=bus_subscribe_embed(self),
            view=self,
            attachments=[],
        )

    async def _on_back_to_stop(self, interaction: discord.Interaction) -> None:
        self.step = "stop"
        self.selected_stop = None
        self._rebuild()
        await interaction.response.edit_message(**self._stop_step_kwargs())

    async def _on_subscribe(self, interaction: discord.Interaction) -> None:
        if (
            self.selected_route is None
            or self.selected_stop is None
            or not self.selected_days
            or self.selected_hour is None
            or self.selected_minute is None
        ):
            await interaction.response.send_message(
                "Pick **weekdays**, **hour**, and **minute** first.",
                ephemeral=True,
            )
            return
        dkey, dname, dest = self.current_direction
        entry = storage.add_bus_subscription(
            self.user_id,
            route_key=self.selected_route.key,
            route_short_name=self.selected_route.short_name,
            route_name=self.selected_route.name,
            direction_key=dkey,
            direction_name=dname,
            destination=dest,
            stop_code=self.selected_stop.code,
            stop_name=self.selected_stop.name,
            hour=self.selected_hour,
            minute=self.selected_minute,
            days=sorted(self.selected_days),
        )
        if entry is None:
            await interaction.response.send_message(
                f"You already have {BUS_MAX_SUBSCRIPTIONS_PER_USER} bus "
                "subscriptions. Remove one with `/bus unsubscribe` first.",
                ephemeral=True,
            )
            return
        await interaction.response.edit_message(
            content=(
                "Subscribed. I'll DM you the next 3 bus ETAs at:\n"
                f"**{storage.format_bus_subscription(entry)}**\n\n"
                "Use `/bus unsubscribe` to remove it, or `/bus subscribe` again "
                "to add another."
            ),
            embed=None,
            view=None,
        )
        self.stop()

    async def _on_cancel(self, interaction: discord.Interaction) -> None:
        self.map_bytes = None
        self.stop()
        await dismiss_interaction_message(interaction)


class BusUnsubscribeView(discord.ui.View):
    """Ephemeral panel to remove one of the user's bus subscriptions."""

    def __init__(self, *, user_id: int) -> None:
        super().__init__(timeout=300)
        self.user_id = user_id
        self.selected_id: str | None = None
        self._rebuild()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "Only the person who ran `/bus unsubscribe` can use these controls.",
                ephemeral=True,
            )
            return False
        return True

    async def on_timeout(self) -> None:
        self.stop()

    def _rebuild(self) -> None:
        self.clear_items()
        subs = storage.get_bus_subscriptions_for_user(self.user_id)
        if not subs:
            done = discord.ui.Button(
                label="Done",
                style=discord.ButtonStyle.primary,
                row=0,
            )
            done.callback = self._on_done
            self.add_item(done)
            return

        select = discord.ui.Select(
            placeholder="Subscription to remove…",
            options=[
                discord.SelectOption(
                    label=storage.format_bus_subscription(s)[:100],
                    value=s["id"],
                    description=f"{s.get('stop_name') or s.get('stop_code')}"[:100],
                    default=self.selected_id == s["id"],
                )
                for s in subs[:25]
            ],
            min_values=1,
            max_values=1,
            row=0,
        )

        async def on_select(interaction: discord.Interaction) -> None:
            self.selected_id = select.values[0]
            self._rebuild()
            await interaction.response.edit_message(
                embed=bus_unsubscribe_embed(self.user_id),
                view=self,
            )

        select.callback = on_select
        self.add_item(select)

        remove = discord.ui.Button(
            label="Remove",
            style=discord.ButtonStyle.danger,
            row=1,
            disabled=self.selected_id is None,
        )
        remove.callback = self._on_remove
        self.add_item(remove)

        done = discord.ui.Button(
            label="Done",
            style=discord.ButtonStyle.primary,
            row=1,
        )
        done.callback = self._on_done
        self.add_item(done)

    async def _on_remove(self, interaction: discord.Interaction) -> None:
        if not self.selected_id:
            await interaction.response.send_message(
                "Select a subscription first.",
                ephemeral=True,
            )
            return
        removed = storage.remove_bus_subscription(self.user_id, self.selected_id)
        self.selected_id = None
        self._rebuild()
        note = "Removed." if removed else "That subscription was already gone."
        await interaction.response.edit_message(
            content=None,
            embed=bus_unsubscribe_embed(self.user_id).add_field(
                name="Status",
                value=note,
                inline=False,
            ),
            view=self,
        )

    async def _on_done(self, interaction: discord.Interaction) -> None:
        remaining = storage.get_bus_subscriptions_for_user(self.user_id)
        if remaining:
            content = (
                f"Done. You still have **{len(remaining)}** bus "
                "subscription(s)."
            )
        else:
            content = "Done. You have no bus subscriptions."
        await interaction.response.edit_message(
            content=content,
            embed=None,
            view=None,
        )
        self.stop()


def _bus_eta_pick_embed(view: "BusEtaView") -> discord.Embed:
    if view.step == "route":
        body = (
            "Check the **next 3 Aggie Spirit ETAs** at a stop right now.\n\n"
            "**1.** Choose a **bus route**.\n"
            "**2.** Pick a **stop** (switch direction if needed)."
        )
        title = "Bus ETA — choose a route"
    else:
        route = view.selected_route
        assert route is not None
        _dkey, dname, dest = view.current_direction
        if view.vehicle_count:
            buses = (
                f"**{view.vehicle_count}** live bus"
                f"{'es' if view.vehicle_count != 1 else ''} on this direction "
                "(blue markers)."
            )
        else:
            buses = "_No live buses reported for this direction right now._"
        body = (
            f"Route: **{route_label(route)}**\n"
            f"Direction: **{direction_label(dname, dest)}**\n\n"
            f"{buses}\n"
            "Choose a **stop**, or tap **Change direction**."
        )
        title = "Bus ETA — choose a stop"
        embed = widen_embed(
            discord.Embed(title=title, description=body, color=AGGIE_MAROON)
        )
        if view.map_bytes:
            embed.set_image(url="attachment://live_bus_map.png")
        return embed
    return widen_embed(
        discord.Embed(title=title, description=body, color=AGGIE_MAROON)
    )


def _bus_map_pick_embed(view: "BusMapView") -> discord.Embed:
    if view.step == "route":
        body = (
            "See **live bus positions** on an Aggie Spirit route map.\n\n"
            "Choose a **bus route** below."
        )
        title = "Bus map — choose a route"
        return widen_embed(
            discord.Embed(title=title, description=body, color=AGGIE_MAROON)
        )
    route = view.selected_route
    assert route is not None
    _dkey, dname, dest = view.current_direction
    embed = build_live_bus_map_embed(
        route=route,
        direction_name=dname,
        destination=dest,
        vehicle_count=view.vehicle_count,
    )
    if view.map_bytes:
        embed.set_image(url="attachment://live_bus_map.png")
    return embed


def bus_eta_panel_embed(view: "BusEtaView") -> discord.Embed:
    return _bus_eta_pick_embed(view)


def bus_map_panel_embed(view: "BusMapView") -> discord.Embed:
    return _bus_map_pick_embed(view)


class BusEtaView(discord.ui.View):
    """Ephemeral wizard: route → stop → live next-3 ETAs + live map."""

    def __init__(self, *, user_id: int, routes: list[BusRoute]) -> None:
        super().__init__(timeout=300)
        self.user_id = user_id
        self.routes = routes
        self.step: Literal["route", "stop", "result"] = "route"
        self.route_page = 0
        self.stop_page = 0
        self.selected_route: BusRoute | None = None
        self.direction_index = 0
        self.stops: list[BusStop] = []
        self.map_bytes: bytes | None = None
        self.vehicle_count = 0
        self.selected_stop: BusStop | None = None
        self.result_embed: discord.Embed | None = None
        self._rebuild()

    @property
    def current_direction(self) -> tuple[str, str, str]:
        assert self.selected_route is not None
        dirs = self.selected_route.directions
        if not dirs:
            return ("", "Unknown", "")
        return dirs[self.direction_index % len(dirs)]

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "Only the person who ran `/bus eta` can use these controls.",
                ephemeral=True,
            )
            return False
        return True

    async def on_timeout(self) -> None:
        self.stop()

    async def _load_current_direction(self) -> None:
        assert self.selected_route is not None
        dkey, _, _ = self.current_direction
        self.stops, self.map_bytes, vehicles = await get_stops_and_live_map(
            self.selected_route.key,
            dkey,
        )
        self.vehicle_count = len(vehicles)

    def _map_attachment(self) -> list[discord.File]:
        if not self.map_bytes:
            return []
        return [
            discord.File(BytesIO(self.map_bytes), filename="live_bus_map.png")
        ]

    def _stop_kwargs(self) -> dict:
        embed = _bus_eta_pick_embed(self)
        return {
            "embed": embed,
            "view": self,
            "content": None,
            "attachments": self._map_attachment(),
        }

    def _result_kwargs(self) -> dict:
        return {
            "embed": self.result_embed,
            "view": self,
            "content": None,
            "attachments": self._map_attachment(),
        }

    def _rebuild(self) -> None:
        self.clear_items()
        if self.step == "route":
            self._build_route_step()
        elif self.step == "stop":
            self._build_stop_step()
        else:
            self._build_result_step()

    def _build_route_step(self) -> None:
        start = self.route_page * _BUS_SELECT_PAGE
        page = self.routes[start : start + _BUS_SELECT_PAGE]
        if not page:
            return
        select = discord.ui.Select(
            placeholder="Bus route…",
            options=[
                discord.SelectOption(
                    label=route_label(r)[:100],
                    value=r.key,
                    description=(r.name[:100] if r.short_name else None),
                )
                for r in page
            ],
            min_values=1,
            max_values=1,
            row=0,
        )

        async def on_route(interaction: discord.Interaction) -> None:
            key = select.values[0]
            route = next((r for r in self.routes if r.key == key), None)
            if route is None or not route.directions:
                await interaction.response.send_message(
                    "That route is not available right now. Pick another.",
                    ephemeral=True,
                )
                return
            await interaction.response.defer()
            self.selected_route = route
            self.direction_index = 0
            self.selected_stop = None
            self.stop_page = 0
            try:
                await self._load_current_direction()
            except Exception:
                log.exception("Failed to load stops for /bus eta route %s", route.key)
                await interaction.followup.send(
                    "Could not load stops for that route. Try again later.",
                    ephemeral=True,
                )
                return
            self.step = "stop"
            self._rebuild()
            await interaction.edit_original_response(**self._stop_kwargs())

        select.callback = on_route
        self.add_item(select)

        if len(self.routes) > _BUS_SELECT_PAGE:
            prev_btn = discord.ui.Button(
                label="Prev routes",
                style=discord.ButtonStyle.secondary,
                row=1,
                disabled=self.route_page <= 0,
            )
            next_btn = discord.ui.Button(
                label="Next routes",
                style=discord.ButtonStyle.secondary,
                row=1,
                disabled=start + _BUS_SELECT_PAGE >= len(self.routes),
            )

            async def on_prev(interaction: discord.Interaction) -> None:
                self.route_page = max(0, self.route_page - 1)
                self._rebuild()
                await interaction.response.edit_message(
                    embed=_bus_eta_pick_embed(self),
                    view=self,
                )

            async def on_next(interaction: discord.Interaction) -> None:
                self.route_page += 1
                self._rebuild()
                await interaction.response.edit_message(
                    embed=_bus_eta_pick_embed(self),
                    view=self,
                )

            prev_btn.callback = on_prev
            next_btn.callback = on_next
            self.add_item(prev_btn)
            self.add_item(next_btn)

        cancel = discord.ui.Button(
            label="Cancel",
            style=discord.ButtonStyle.danger,
            row=2,
        )
        cancel.callback = self._on_cancel
        self.add_item(cancel)

    def _build_stop_step(self) -> None:
        start = self.stop_page * _BUS_SELECT_PAGE
        page = self.stops[start : start + _BUS_SELECT_PAGE]
        if page:
            select = discord.ui.Select(
                placeholder="Bus stop…",
                options=[
                    discord.SelectOption(
                        label=s.name[:100],
                        value=s.code,
                        description=f"Stop {s.code}"[:100],
                    )
                    for s in page
                ],
                min_values=1,
                max_values=1,
                row=0,
            )

            async def on_stop(interaction: discord.Interaction) -> None:
                code = select.values[0]
                stop = next((s for s in self.stops if s.code == code), None)
                if stop is None:
                    await interaction.response.send_message(
                        "That stop is no longer available.",
                        ephemeral=True,
                    )
                    return
                await interaction.response.defer()
                self.selected_stop = stop
                await self._show_etas(interaction)

            select.callback = on_stop
            self.add_item(select)

        row = 1
        dir_btn = discord.ui.Button(
            label="Change direction",
            style=discord.ButtonStyle.secondary,
            row=row,
            disabled=not (
                self.selected_route and len(self.selected_route.directions) > 1
            ),
        )

        async def on_dir(interaction: discord.Interaction) -> None:
            await interaction.response.defer()
            self.direction_index += 1
            self.selected_stop = None
            self.stop_page = 0
            try:
                await self._load_current_direction()
            except Exception:
                log.exception("Failed to change direction for /bus eta")
                await interaction.followup.send(
                    "Could not load that direction. Try again.",
                    ephemeral=True,
                )
                return
            self._rebuild()
            await interaction.edit_original_response(**self._stop_kwargs())

        dir_btn.callback = on_dir
        self.add_item(dir_btn)

        if len(self.stops) > _BUS_SELECT_PAGE:
            prev_btn = discord.ui.Button(
                label="Prev stops",
                style=discord.ButtonStyle.secondary,
                row=row,
                disabled=self.stop_page <= 0,
            )
            next_btn = discord.ui.Button(
                label="Next stops",
                style=discord.ButtonStyle.secondary,
                row=row,
                disabled=start + _BUS_SELECT_PAGE >= len(self.stops),
            )

            async def on_prev(interaction: discord.Interaction) -> None:
                self.stop_page = max(0, self.stop_page - 1)
                self._rebuild()
                await interaction.response.edit_message(**self._stop_kwargs())

            async def on_next(interaction: discord.Interaction) -> None:
                self.stop_page += 1
                self._rebuild()
                await interaction.response.edit_message(**self._stop_kwargs())

            prev_btn.callback = on_prev
            next_btn.callback = on_next
            self.add_item(prev_btn)
            self.add_item(next_btn)

        back = discord.ui.Button(
            label="Back",
            style=discord.ButtonStyle.secondary,
            row=2,
        )
        cancel = discord.ui.Button(
            label="Cancel",
            style=discord.ButtonStyle.danger,
            row=2,
        )
        back.callback = self._on_back_to_route
        cancel.callback = self._on_cancel
        self.add_item(back)
        self.add_item(cancel)

    def _build_result_step(self) -> None:
        refresh = discord.ui.Button(
            label="Refresh",
            style=discord.ButtonStyle.primary,
            row=0,
        )
        back = discord.ui.Button(
            label="Back",
            style=discord.ButtonStyle.secondary,
            row=0,
        )
        close = discord.ui.Button(
            label="Close",
            style=discord.ButtonStyle.danger,
            row=0,
        )
        refresh.callback = self._on_refresh
        back.callback = self._on_back_to_stop
        close.callback = self._on_cancel
        self.add_item(refresh)
        self.add_item(back)
        self.add_item(close)

    async def _show_etas(self, interaction: discord.Interaction) -> None:
        route = self.selected_route
        stop = self.selected_stop
        assert route is not None and stop is not None
        dkey, dname, dest = self.current_direction
        try:
            departures = await fetch_next_departures(
                route_key=route.key,
                direction_key=dkey,
                stop_code=stop.code,
                limit=3,
            )
        except Exception:
            log.exception("Failed to fetch ETAs for /bus eta")
            await interaction.followup.send(
                "Could not fetch ETAs right now. Try again later.",
                ephemeral=True,
            )
            return
        try:
            self.map_bytes, vehicles = await get_live_route_map(route.key, dkey)
            self.vehicle_count = len(vehicles)
        except Exception:
            log.exception("Failed to load live map for /bus eta")
            # Keep whatever map we already have (stop-step overlay).

        self.result_embed = build_bus_eta_embed(
            route_short_name=route.short_name,
            route_name=route.name,
            direction_name=dname,
            destination=dest,
            stop_name=stop.name,
            stop_code=stop.code,
            departures=departures,
            include_unsubscribe_hint=False,
            vehicle_count=self.vehicle_count,
            attach_map=bool(self.map_bytes),
        )
        self.step = "result"
        self._rebuild()
        await interaction.edit_original_response(**self._result_kwargs())

    async def _on_refresh(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        await self._show_etas(interaction)

    async def _on_back_to_route(self, interaction: discord.Interaction) -> None:
        self.step = "route"
        self.selected_route = None
        self.selected_stop = None
        self.stops = []
        self.map_bytes = None
        self.vehicle_count = 0
        self.result_embed = None
        self._rebuild()
        await interaction.response.edit_message(
            content=None,
            embed=_bus_eta_pick_embed(self),
            view=self,
            attachments=[],
        )

    async def _on_back_to_stop(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        self.step = "stop"
        self.selected_stop = None
        self.result_embed = None
        try:
            await self._load_current_direction()
        except Exception:
            log.exception("Failed to reload stops for /bus eta back")
            await interaction.followup.send(
                "Could not reload stops. Try `/bus eta` again.",
                ephemeral=True,
            )
            return
        self._rebuild()
        await interaction.edit_original_response(**self._stop_kwargs())

    async def _on_cancel(self, interaction: discord.Interaction) -> None:
        self.map_bytes = None
        self.stop()
        await dismiss_interaction_message(interaction)


class BusMapView(discord.ui.View):
    """Ephemeral wizard: route → live vehicle map."""

    def __init__(self, *, user_id: int, routes: list[BusRoute]) -> None:
        super().__init__(timeout=300)
        self.user_id = user_id
        self.routes = routes
        self.step: Literal["route", "map"] = "route"
        self.route_page = 0
        self.selected_route: BusRoute | None = None
        self.direction_index = 0
        self.map_bytes: bytes | None = None
        self.vehicle_count = 0
        self._rebuild()

    @property
    def current_direction(self) -> tuple[str, str, str]:
        assert self.selected_route is not None
        dirs = self.selected_route.directions
        if not dirs:
            return ("", "Unknown", "")
        return dirs[self.direction_index % len(dirs)]

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "Only the person who ran `/bus map` can use these controls.",
                ephemeral=True,
            )
            return False
        return True

    async def on_timeout(self) -> None:
        self.stop()

    async def _load_live_map(self) -> None:
        assert self.selected_route is not None
        dkey, _, _ = self.current_direction
        self.map_bytes, vehicles = await get_live_route_map(
            self.selected_route.key,
            dkey,
        )
        self.vehicle_count = len(vehicles)

    def _map_kwargs(self) -> dict:
        embed = _bus_map_pick_embed(self)
        kwargs: dict = {"embed": embed, "view": self, "content": None}
        if self.map_bytes:
            kwargs["attachments"] = [
                discord.File(BytesIO(self.map_bytes), filename="live_bus_map.png")
            ]
        else:
            kwargs["attachments"] = []
        return kwargs

    def _rebuild(self) -> None:
        self.clear_items()
        if self.step == "route":
            self._build_route_step()
        else:
            self._build_map_step()

    def _build_route_step(self) -> None:
        start = self.route_page * _BUS_SELECT_PAGE
        page = self.routes[start : start + _BUS_SELECT_PAGE]
        if not page:
            return
        select = discord.ui.Select(
            placeholder="Bus route…",
            options=[
                discord.SelectOption(
                    label=route_label(r)[:100],
                    value=r.key,
                    description=(r.name[:100] if r.short_name else None),
                )
                for r in page
            ],
            min_values=1,
            max_values=1,
            row=0,
        )

        async def on_route(interaction: discord.Interaction) -> None:
            key = select.values[0]
            route = next((r for r in self.routes if r.key == key), None)
            if route is None or not route.directions:
                await interaction.response.send_message(
                    "That route is not available right now. Pick another.",
                    ephemeral=True,
                )
                return
            await interaction.response.defer()
            self.selected_route = route
            self.direction_index = 0
            try:
                await self._load_live_map()
            except Exception:
                log.exception("Failed to load live map for route %s", route.key)
                await interaction.followup.send(
                    "Could not load the live map for that route. Try again later.",
                    ephemeral=True,
                )
                return
            self.step = "map"
            self._rebuild()
            await interaction.edit_original_response(**self._map_kwargs())

        select.callback = on_route
        self.add_item(select)

        if len(self.routes) > _BUS_SELECT_PAGE:
            prev_btn = discord.ui.Button(
                label="Prev routes",
                style=discord.ButtonStyle.secondary,
                row=1,
                disabled=self.route_page <= 0,
            )
            next_btn = discord.ui.Button(
                label="Next routes",
                style=discord.ButtonStyle.secondary,
                row=1,
                disabled=start + _BUS_SELECT_PAGE >= len(self.routes),
            )

            async def on_prev(interaction: discord.Interaction) -> None:
                self.route_page = max(0, self.route_page - 1)
                self._rebuild()
                await interaction.response.edit_message(
                    embed=_bus_map_pick_embed(self),
                    view=self,
                )

            async def on_next(interaction: discord.Interaction) -> None:
                self.route_page += 1
                self._rebuild()
                await interaction.response.edit_message(
                    embed=_bus_map_pick_embed(self),
                    view=self,
                )

            prev_btn.callback = on_prev
            next_btn.callback = on_next
            self.add_item(prev_btn)
            self.add_item(next_btn)

        cancel = discord.ui.Button(
            label="Cancel",
            style=discord.ButtonStyle.danger,
            row=2,
        )
        cancel.callback = self._on_cancel
        self.add_item(cancel)

    def _build_map_step(self) -> None:
        refresh = discord.ui.Button(
            label="Refresh",
            style=discord.ButtonStyle.primary,
            row=0,
        )
        dir_btn = discord.ui.Button(
            label="Change direction",
            style=discord.ButtonStyle.secondary,
            row=0,
            disabled=not (
                self.selected_route and len(self.selected_route.directions) > 1
            ),
        )
        back = discord.ui.Button(
            label="Back",
            style=discord.ButtonStyle.secondary,
            row=1,
        )
        close = discord.ui.Button(
            label="Close",
            style=discord.ButtonStyle.danger,
            row=1,
        )

        async def on_refresh(interaction: discord.Interaction) -> None:
            await interaction.response.defer()
            try:
                await self._load_live_map()
            except Exception:
                log.exception("Failed to refresh live bus map")
                await interaction.followup.send(
                    "Could not refresh the live map. Try again.",
                    ephemeral=True,
                )
                return
            self._rebuild()
            await interaction.edit_original_response(**self._map_kwargs())

        async def on_dir(interaction: discord.Interaction) -> None:
            await interaction.response.defer()
            self.direction_index += 1
            try:
                await self._load_live_map()
            except Exception:
                log.exception("Failed to change direction for /bus map")
                await interaction.followup.send(
                    "Could not load that direction. Try again.",
                    ephemeral=True,
                )
                return
            self._rebuild()
            await interaction.edit_original_response(**self._map_kwargs())

        refresh.callback = on_refresh
        dir_btn.callback = on_dir
        back.callback = self._on_back_to_route
        close.callback = self._on_cancel
        self.add_item(refresh)
        self.add_item(dir_btn)
        self.add_item(back)
        self.add_item(close)

    async def _on_back_to_route(self, interaction: discord.Interaction) -> None:
        self.step = "route"
        self.selected_route = None
        self.map_bytes = None
        self.vehicle_count = 0
        self._rebuild()
        await interaction.response.edit_message(
            content=None,
            embed=_bus_map_pick_embed(self),
            view=self,
            attachments=[],
        )

    async def _on_cancel(self, interaction: discord.Interaction) -> None:
        self.map_bytes = None
        self.stop()
        await dismiss_interaction_message(interaction)
