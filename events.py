"""Corps calendar (Tribe Events) fetch + Discord embed builders."""

from __future__ import annotations

import calendar
import html
import re
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any

import aiohttp
import discord

import storage
from config import (
    AGGIE_MAROON,
    CALENDAR_CACHE_DAYS,
    CENTRAL_TZ,
    EVENTS_API,
    HTTP_HEADERS,
    log,
)
from embeds import widen_embed

# Discord: 5 rows × 5 buttons. Row 4 is always Prev/Next[/Back]/Close.
# Rows 0–3 hold up to 20 day buttons; when more event days exist, show 19 + a cycle button.
MAX_DAY_BUTTON_SLOTS = 20
DAY_BUTTONS_PER_PAGE = MAX_DAY_BUTTON_SLOTS - 1

_keyword_pattern_cache: dict[str, re.Pattern[str]] = {}


def _keyword_pattern(keyword: str) -> re.Pattern[str]:
    """Compile a case-insensitive matcher for one admin keyword."""
    key = keyword.strip()
    cached = _keyword_pattern_cache.get(key)
    if cached is not None:
        return cached
    if not key:
        pattern = re.compile(r"(?!)")  # never matches
    else:
        escaped = re.escape(key)
        # Loosen spaces and allow optional spaces around & (Texas A & M).
        body = re.sub(r"(?:\\ )+", r"\\s*", escaped)
        body = body.replace(r"\&", r"\s*&\s*")
        if re.search(r"\s", key):
            pattern = re.compile(body, re.IGNORECASE)
        elif key.lower() == "vs":
            pattern = re.compile(rf"\b{body}\.?\b", re.IGNORECASE)
        else:
            pattern = re.compile(rf"\b{body}\b", re.IGNORECASE)
    _keyword_pattern_cache[key] = pattern
    return pattern


def _title_matches_keyword(title: str, keyword: str) -> bool:
    return bool(_keyword_pattern(keyword).search(title))


def parse_calendar_keywords(raw: str | None) -> list[str]:
    """Split a `/calendar keywords` value on commas (phrases like Corps Run stay intact)."""
    if not raw:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for part in raw.split(","):
        keyword = part.strip()
        if not keyword:
            continue
        key = keyword.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(keyword)
    return out


def _title_matches_filter_keyword(title: str, keyword: str) -> bool:
    """Case-insensitive title match for `/calendar keywords`.

    Uses the same word-boundary rules as emoji keywords, and also allows a
    substring match when the term is at least 3 characters (so ``exam`` hits
    ``Exams``).
    """
    if _title_matches_keyword(title, keyword):
        return True
    key = keyword.strip().casefold()
    return len(key) >= 3 and key in title.casefold()


def filter_events_by_keywords(
    events: list[CorpsEvent],
    keywords: list[str] | None,
) -> list[CorpsEvent]:
    """Keep events whose titles match any keyword (case-insensitive)."""
    if not keywords:
        return list(events)
    return [
        event
        for event in events
        if any(
            _title_matches_filter_keyword(event.title, keyword) for keyword in keywords
        )
    ]


@dataclass(frozen=True)
class CorpsEvent:
    id: int
    title: str
    url: str
    all_day: bool
    start: datetime
    end: datetime
    # None = keyword emojis from title; "" = no emoji; otherwise forced emoji.
    emoji_override: str | None = None
    is_custom: bool = False

    def dates_in_month(self, year: int, month: int) -> list[date]:
        """Local (Central) calendar dates this event overlaps within the month."""
        start_d = self.start.astimezone(CENTRAL_TZ).date()
        end_local = self.end.astimezone(CENTRAL_TZ)
        end_d = end_local.date()
        # Exclusive midnight end → last active calendar day is the previous day.
        if (
            end_local.hour == 0
            and end_local.minute == 0
            and end_local.second == 0
            and end_d > start_d
        ):
            end_d = end_d - timedelta(days=1)

        first = date(year, month, 1)
        last = date(year, month, monthrange(year, month)[1])
        overlap_start = max(start_d, first)
        overlap_end = min(end_d, last)
        if overlap_start > overlap_end:
            return []
        days: list[date] = []
        cur = overlap_start
        while cur <= overlap_end:
            days.append(cur)
            cur += timedelta(days=1)
        return days

    def to_storage(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "url": self.url,
            "all_day": self.all_day,
            "start_date": self.start.astimezone(CENTRAL_TZ).strftime(
                "%Y-%m-%d %H:%M:%S"
            ),
            "end_date": self.end.astimezone(CENTRAL_TZ).strftime("%Y-%m-%d %H:%M:%S"),
        }

    @property
    def storage_key(self) -> str:
        if self.is_custom:
            return f"custom:{self.id}"
        return f"corps:{self.id}"


def _parse_local_dt(value: str) -> datetime:
    """Parse Tribe `start_date` / `end_date` (America/Chicago wall time)."""
    dt = datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
    return dt.replace(tzinfo=CENTRAL_TZ)


def _parse_retrieved_at(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _event_from_payload(raw: dict[str, Any]) -> CorpsEvent | None:
    try:
        event_id = int(raw["id"])
        title = html.unescape(str(raw.get("title") or "Untitled"))
        url = str(raw.get("url") or "")
        all_day = bool(raw.get("all_day"))
        start = _parse_local_dt(str(raw["start_date"]))
        end = _parse_local_dt(str(raw["end_date"]))
    except (KeyError, TypeError, ValueError) as exc:
        log.warning("Skipping malformed Tribe event: %s (%s)", raw.get("id"), exc)
        return None
    return CorpsEvent(
        id=event_id,
        title=title,
        url=url,
        all_day=all_day,
        start=start,
        end=end,
    )


def _events_from_storage(raw_events: list[Any]) -> list[CorpsEvent]:
    events: list[CorpsEvent] = []
    for raw in raw_events:
        if not isinstance(raw, dict):
            continue
        parsed = _event_from_payload(raw)
        if parsed is not None:
            events.append(parsed)
    events.sort(key=lambda e: (e.start, e.title.lower()))
    return events


def _cache_is_fresh(retrieved_at: str | None) -> bool:
    when = _parse_retrieved_at(retrieved_at)
    if when is None:
        return False
    age = datetime.now(timezone.utc) - when.astimezone(timezone.utc)
    return age < timedelta(days=CALENDAR_CACHE_DAYS)


def index_events_by_day(
    events: list[CorpsEvent],
    year: int,
    month: int,
) -> dict[int, list[CorpsEvent]]:
    """Map day-of-month → events (sorted by start, then title)."""
    by_day: dict[int, list[CorpsEvent]] = {}
    for event in events:
        for d in event.dates_in_month(year, month):
            by_day.setdefault(d.day, []).append(event)
    for day, day_events in by_day.items():
        by_day[day] = sorted(day_events, key=lambda e: (e.start, e.title.lower()))
    return by_day


async def fetch_month_events(year: int, month: int) -> list[CorpsEvent]:
    """Fetch all published Corps events overlapping the given calendar month."""
    last_day = monthrange(year, month)[1]
    params: dict[str, str | int] = {
        "start_date": f"{year:04d}-{month:02d}-01 00:00:00",
        "end_date": f"{year:04d}-{month:02d}-{last_day:02d} 23:59:59",
        "per_page": 50,
        "page": 1,
        "status": "publish",
    }

    events: list[CorpsEvent] = []
    seen_ids: set[int] = set()

    async with aiohttp.ClientSession(headers=HTTP_HEADERS) as session:
        while True:
            async with session.get(
                EVENTS_API,
                params=params,
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                resp.raise_for_status()
                data = await resp.json(content_type=None)

            for raw in data.get("events") or []:
                if not isinstance(raw, dict):
                    continue
                parsed = _event_from_payload(raw)
                if parsed is None or parsed.id in seen_ids:
                    continue
                seen_ids.add(parsed.id)
                events.append(parsed)

            total_pages = int(data.get("total_pages") or 1)
            page = int(params["page"])
            if page >= total_pages:
                break
            params["page"] = page + 1

    events.sort(key=lambda e: (e.start, e.title.lower()))
    log.info("Fetched %s Corps events for %04d-%02d", len(events), year, month)
    return events


async def get_month_events(year: int, month: int) -> tuple[list[CorpsEvent], str]:
    """Return events for a month, using a 4-day server-side cache.

    Fresh cached months are served from ``data/calendar.json``. Missing or stale
    (age ≥ ``CALENDAR_CACHE_DAYS``) months are fetched from Tribe and stored.
    Returns ``(events, retrieved_at_iso_utc)``.
    """
    cached = storage.get_calendar_month(year, month)
    if cached is not None and _cache_is_fresh(cached.get("retrieved_at")):
        events = _events_from_storage(cached["events"])
        retrieved_at = str(cached["retrieved_at"])
        log.info(
            "Using cached Corps calendar for %04d-%02d (%s events, retrieved %s)",
            year,
            month,
            len(events),
            retrieved_at,
        )
        return events, retrieved_at

    events = await fetch_month_events(year, month)
    retrieved_at = storage.set_calendar_month(
        year,
        month,
        [event.to_storage() for event in events],
    )
    return events, retrieved_at


def _custom_event_to_corps(entry: dict[str, Any]) -> CorpsEvent:
    year = int(entry["year"])
    month = int(entry["month"])
    day = int(entry["day"])
    start = datetime(year, month, day, 0, 0, 0, tzinfo=CENTRAL_TZ)
    end = datetime(year, month, day, 23, 59, 59, tzinfo=CENTRAL_TZ)
    emoji = entry.get("emoji")
    return CorpsEvent(
        id=int(entry["id"]),
        title=str(entry["title"]),
        url="",
        all_day=True,
        start=start,
        end=end,
        emoji_override="" if emoji is None else str(emoji),
        is_custom=True,
    )


def apply_guild_calendar(
    events: list[CorpsEvent],
    guild_id: int | None,
    year: int,
    month: int,
) -> list[CorpsEvent]:
    """Apply per-guild hides/edits/custom events. No-op when ``guild_id`` is None."""
    if guild_id is None:
        return list(events)

    data = storage.get_guild_calendar(guild_id)
    hidden = set(int(i) for i in data.get("hidden_ids") or [])
    overrides = data.get("overrides") or {}

    merged: list[CorpsEvent] = []
    for event in events:
        if event.id in hidden:
            continue
        override = overrides.get(str(event.id))
        if isinstance(override, dict):
            title = str(override.get("title") or event.title)
            emoji_override = (
                str(override["emoji"])
                if "emoji" in override
                else event.emoji_override
            )
            merged.append(
                CorpsEvent(
                    id=event.id,
                    title=title,
                    url=event.url,
                    all_day=event.all_day,
                    start=event.start,
                    end=event.end,
                    emoji_override=emoji_override,
                    is_custom=False,
                )
            )
        else:
            merged.append(event)

    for entry in data.get("custom") or []:
        if int(entry.get("year") or 0) != year or int(entry.get("month") or 0) != month:
            continue
        merged.append(_custom_event_to_corps(entry))

    merged.sort(key=lambda e: (e.start, e.title.lower(), e.id))
    return merged


async def get_guild_month_events(
    year: int,
    month: int,
    guild_id: int | None,
) -> tuple[list[CorpsEvent], str]:
    """Cached Corps month events with optional per-guild overlays applied."""
    events, retrieved_at = await get_month_events(year, month)
    return apply_guild_calendar(events, guild_id, year, month), retrieved_at


async def get_guild_month_admin_events(
    year: int,
    month: int,
    guild_id: int,
) -> tuple[list[CorpsEvent], str, set[int]]:
    """Events for admin picker: Corps (incl. hidden) + custom for the month.

    Returns ``(events, retrieved_at, hidden_corps_ids)``. Hidden Corps events are
    still listed so an admin can edit them back into view.
    """
    events, retrieved_at = await get_month_events(year, month)
    data = storage.get_guild_calendar(guild_id)
    hidden = set(int(i) for i in data.get("hidden_ids") or [])
    overrides = data.get("overrides") or {}

    listed: list[CorpsEvent] = []
    for event in events:
        override = overrides.get(str(event.id))
        if isinstance(override, dict):
            title = str(override.get("title") or event.title)
            emoji_override = (
                str(override["emoji"])
                if "emoji" in override
                else event.emoji_override
            )
            listed.append(
                CorpsEvent(
                    id=event.id,
                    title=title,
                    url=event.url,
                    all_day=event.all_day,
                    start=event.start,
                    end=event.end,
                    emoji_override=emoji_override,
                    is_custom=False,
                )
            )
        else:
            listed.append(event)

    for entry in data.get("custom") or []:
        if int(entry.get("year") or 0) != year or int(entry.get("month") or 0) != month:
            continue
        listed.append(_custom_event_to_corps(entry))

    listed.sort(key=lambda e: (e.start, e.title.lower(), e.id))
    return listed, retrieved_at, hidden


def event_emojis(title: str) -> list[str]:
    """Return keyword emojis for an event title (stable order, deduped).

    Rules come from ``data/calendar_keywords.json`` (admin Actions → Calendar).
    """
    emojis: list[str] = []
    seen: set[str] = set()
    for rule in storage.get_calendar_emoji_rules():
        emoji = str(rule.get("emoji") or "")
        if not emoji or emoji in seen:
            continue
        keywords = rule.get("keywords") if isinstance(rule.get("keywords"), list) else []
        if any(
            _title_matches_keyword(title, str(keyword))
            for keyword in keywords
            if str(keyword).strip()
        ):
            seen.add(emoji)
            emojis.append(emoji)
    return emojis


def display_emojis(event: CorpsEvent) -> list[str]:
    """Emojis shown for an event (override wins over keyword detection)."""
    if event.emoji_override is not None:
        return [event.emoji_override] if event.emoji_override else []
    return event_emojis(event.title)


def day_event_emojis(day_events: list[CorpsEvent]) -> list[str]:
    """Union of display emojis for all events on a day (stable order)."""
    seen: set[str] = set()
    ordered: list[str] = []
    for event in day_events:
        for emoji in display_emojis(event):
            if emoji not in seen:
                seen.add(emoji)
                ordered.append(emoji)
    return ordered


def day_button_label(day: int, month: int, day_events: list[CorpsEvent]) -> str:
    """MM/DD plus any keyword emojis for that day's events."""
    base = f"{month:02d}/{day:02d}"
    emojis = day_event_emojis(day_events)
    if not emojis:
        return base
    return f"{base} {''.join(emojis)}"


def _format_clock(dt: datetime) -> str:
    """12-hour clock without leading zero (Windows-safe)."""
    hour = dt.hour % 12 or 12
    return f"{hour}:{dt.strftime('%M %p')}"


def format_event_when(event: CorpsEvent) -> str:
    if event.all_day:
        return "All day"
    start = event.start.astimezone(CENTRAL_TZ)
    end = event.end.astimezone(CENTRAL_TZ)
    if start.date() == end.date():
        return f"{_format_clock(start)} – {_format_clock(end)} CT"
    return (
        f"{start.strftime('%b %d')} {_format_clock(start)} – "
        f"{end.strftime('%b %d')} {_format_clock(end)} CT"
    )


def _mini_calendar(
    year: int,
    month: int,
    event_days: set[int] | None = None,
) -> str:
    """Text calendar (weeks start Monday). Event days use ANSI bold in a code block."""
    event_days = event_days or set()
    cal = calendar.Calendar(firstweekday=0)
    month_name = calendar.month_name[month]
    # Match calendar.TextCalendar.formatmonth header width (20 chars for Mo-Su grid).
    header = f"{month_name} {year}".center(20).rstrip()
    lines = [header, "Mo Tu We Th Fr Sa Su"]
    for week in cal.monthdayscalendar(year, month):
        cells: list[str] = []
        for day in week:
            if day == 0:
                cells.append("  ")
            elif day in event_days:
                # Discord ```ansi``` supports bold; escape codes are zero-width.
                cells.append(f"\u001b[1m{day:2d}\u001b[0m")
            else:
                cells.append(f"{day:2d}")
        lines.append(" ".join(cells))
    return "```ansi\n" + "\n".join(lines) + "\n```"


def all_event_days(by_day: dict[int, list[CorpsEvent]]) -> list[int]:
    """Sorted calendar days that have at least one event."""
    return sorted(by_day)


def day_button_page_count(by_day: dict[int, list[CorpsEvent]]) -> int:
    """How many day-button pages are needed (1 when empty or all fit)."""
    n = len(by_day)
    if n <= MAX_DAY_BUTTON_SLOTS:
        return 1
    return (n + DAY_BUTTONS_PER_PAGE - 1) // DAY_BUTTONS_PER_PAGE


def day_buttons_for_month(
    by_day: dict[int, list[CorpsEvent]],
    *,
    page: int = 0,
) -> list[int]:
    """Event days for one button page (rows 0–3).

    Up to 20 days when they all fit. When there are more, one slot is reserved
    for a page-cycle button (19 days per page).
    """
    days = all_event_days(by_day)
    if len(days) <= MAX_DAY_BUTTON_SLOTS:
        return days
    page_count = day_button_page_count(by_day)
    page = page % page_count
    start = page * DAY_BUTTONS_PER_PAGE
    return days[start : start + DAY_BUTTONS_PER_PAGE]


def _format_keyword_filter(keywords: list[str]) -> str:
    return ", ".join(f"**{keyword}**" for keyword in keywords)


def _event_day_list(
    month: int,
    by_day: dict[int, list[CorpsEvent]],
    *,
    keywords: list[str] | None = None,
) -> str:
    if not by_day:
        if keywords:
            return f"_No events this month matching {_format_keyword_filter(keywords)}._"
        return "_No events this month._"
    lines: list[str] = []
    for day in sorted(by_day):
        date_label = f"{month:02d}/{day:02d}"
        for event in by_day[day]:
            prefix = "".join(display_emojis(event))
            mid = f" {prefix}" if prefix else ""
            lines.append(f"• **{date_label}**{mid} — {event.title}")
    return "\n".join(lines)


def _apply_retrieved(
    embed: discord.Embed,
    retrieved_at: str | datetime | None,
) -> discord.Embed:
    if isinstance(retrieved_at, datetime):
        when = retrieved_at
    else:
        when = _parse_retrieved_at(retrieved_at)
    if when is not None:
        embed.timestamp = when
        embed.set_footer(text="Retrieved")
    return embed


def build_calendar_month_embed(
    year: int,
    month: int,
    by_day: dict[int, list[CorpsEvent]],
    *,
    retrieved_at: str | datetime | None = None,
    keywords: list[str] | None = None,
) -> discord.Embed:
    month_name = calendar.month_name[month]
    filter_line = ""
    if keywords:
        filter_line = f"**Filtered by:** {_format_keyword_filter(keywords)}\n\n"
    description = (
        f"{filter_line}"
        f"{_mini_calendar(year, month, set(by_day))}\n"
        f"**Events** (tap a day button below for details)\n"
        f"{_event_day_list(month, by_day, keywords=keywords)}"
    )
    embed = widen_embed(
        discord.Embed(
            title=f"Corps Calendar — {month_name} {year}",
            description=description,
            color=AGGIE_MAROON,
        )
    )
    return _apply_retrieved(embed, retrieved_at)


def build_calendar_day_embed(
    year: int,
    month: int,
    day: int,
    day_events: list[CorpsEvent],
    *,
    retrieved_at: str | datetime | None = None,
) -> discord.Embed:
    heading = date(year, month, day).strftime("%b %d, %Y")
    if not day_events:
        body = "_No events on this day._"
    else:
        parts: list[str] = []
        for event in day_events:
            when_label = format_event_when(event)
            prefix = "".join(display_emojis(event))
            marker = f"{prefix} " if prefix else ""
            if event.url:
                parts.append(
                    f"• {marker}**[{event.title}]({event.url})** — {when_label}"
                )
            else:
                parts.append(f"• {marker}**{event.title}** — {when_label}")
        body = "\n".join(parts)
    embed = widen_embed(
        discord.Embed(
            title=f"Events on {heading}",
            description=body,
            color=AGGIE_MAROON,
        )
    )
    return _apply_retrieved(embed, retrieved_at)
