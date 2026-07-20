"""Ephemeral Discord UI views for setup and scheduling."""

from __future__ import annotations

import discord

import storage
from config import AGGIE_MAROON
from posting import set_alert_channel, set_weather_alert_channel


def setup_embed(guild: discord.Guild) -> discord.Embed:
    uod_id = storage.get_guild_channel(guild.id)
    weather_override = storage.get_weather_channel_override(guild.id)
    weather_enabled = storage.is_weather_enabled(guild.id)

    if uod_id is not None:
        uod_ch = guild.get_channel(uod_id)
        uod_line = (
            f"UOD alerts: {uod_ch.mention}"
            if uod_ch
            else f"UOD alerts: `#{uod_id}` (missing)"
        )
    else:
        uod_line = "UOD alerts: _not set_"

    if weather_override is not None:
        w_ch = guild.get_channel(weather_override)
        weather_line = (
            f"Weather alerts: {w_ch.mention} (custom)"
            if w_ch
            else f"Weather alerts: `#{weather_override}` (missing)"
        )
    elif uod_id is not None:
        weather_line = "Weather alerts: same as UOD channel"
    else:
        weather_line = "Weather alerts: _not set_ (will follow UOD channel)"

    enabled_line = f"Weather enabled: **{'yes' if weather_enabled else 'no'}**"

    return discord.Embed(
        title="CadetHelper setup",
        description=(
            f"{uod_line}\n"
            f"{weather_line}\n"
            f"{enabled_line}\n\n"
            "Pick channels below. Weather defaults to the UOD channel unless you "
            "choose a separate weather channel.\n\n"
            "I need **Send Messages** and **Embed Links** in those channels.\n\n"
            "Turn weather alerts on/off later with `/weather enable`."
        ),
        color=AGGIE_MAROON,
    )


class SetupPanelView(discord.ui.View):
    """Ephemeral setup panel: UOD + optional weather channel pickers."""

    def __init__(self, *, user_id: int, guild_id: int) -> None:
        super().__init__(timeout=300)
        self.user_id = user_id
        self.guild_id = guild_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "Only the person who ran the command can use these controls.",
                ephemeral=True,
            )
            return False
        return True

    async def on_timeout(self) -> None:
        self.stop()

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

    @discord.ui.select(
        cls=discord.ui.ChannelSelect,
        channel_types=[discord.ChannelType.text],
        placeholder="UOD alert channel…",
        min_values=1,
        max_values=1,
        row=0,
    )
    async def pick_uod_channel(
        self,
        interaction: discord.Interaction,
        select: discord.ui.ChannelSelect,
    ) -> None:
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

        await interaction.response.edit_message(
            content=None,
            embed=setup_embed(interaction.guild),
            view=self,
        )

    @discord.ui.select(
        cls=discord.ui.ChannelSelect,
        channel_types=[discord.ChannelType.text],
        placeholder="Weather alert channel (optional)…",
        min_values=1,
        max_values=1,
        row=1,
    )
    async def pick_weather_channel(
        self,
        interaction: discord.Interaction,
        select: discord.ui.ChannelSelect,
    ) -> None:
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

        await interaction.response.edit_message(
            content=None,
            embed=setup_embed(interaction.guild),
            view=self,
        )

    @discord.ui.button(
        label="Use UOD channel for weather",
        style=discord.ButtonStyle.secondary,
        row=2,
    )
    async def use_uod_for_weather(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        if interaction.guild is None:
            await interaction.response.edit_message(
                content="This can only be used in a server.",
                embed=None,
                view=None,
            )
            self.stop()
            return

        storage.set_weather_channel(interaction.guild.id, None)
        await interaction.response.edit_message(
            content=None,
            embed=setup_embed(interaction.guild),
            view=self,
        )

    @discord.ui.button(label="Done", style=discord.ButtonStyle.primary, row=2)
    async def done(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        if interaction.guild is None:
            await interaction.response.edit_message(
                content="Cancelled.",
                embed=None,
                view=None,
            )
            self.stop()
            return

        uod_id = storage.get_guild_channel(interaction.guild.id)
        weather_id = storage.get_weather_channel(interaction.guild.id)
        override = storage.get_weather_channel_override(interaction.guild.id)

        parts: list[str] = []
        if uod_id is not None:
            parts.append(f"UOD alerts → <#{uod_id}>")
        else:
            parts.append("UOD alerts → not set")

        if weather_id is None:
            parts.append("Weather channel → not set")
        elif override is not None:
            parts.append(f"Weather alerts → <#{weather_id}> (custom)")
        else:
            parts.append(f"Weather alerts → <#{weather_id}> (same as UOD)")

        await interaction.response.edit_message(
            content="Setup saved.\n" + "\n".join(parts),
            embed=None,
            view=None,
        )
        self.stop()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary, row=2)
    async def cancel(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button,
    ) -> None:
        await interaction.response.edit_message(
            content="Cancelled.",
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
    return discord.Embed(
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
    return discord.Embed(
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
