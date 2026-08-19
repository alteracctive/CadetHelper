"""Persistent multi-guild config for CadetHelper.

Layout (under ``data/``):

- ``global.json`` — shared state (``last_known_uod``, ``last_weather_threat``, ``first_uod_of_day``, last UOD/weather poll stamps)
- ``calendar.json`` — cached Corps calendar months (``months`` map)
- ``calendar_keywords.json`` — system title→emoji keyword rules for calendar events
- ``subscribers.json`` — global DM opt-ins (``uod`` / ``weather`` user id lists)
- ``bus_subscriptions.json`` — global Aggie Spirit DM schedules (route/stop/time per user)
- ``bus_routes.json`` — cached Aggie Spirit route list for the current week (Monday 07:00 CT)
- ``bus_patterns.json`` — cached per-route stops/paths for the current week (lazy-filled)
- ``bus_maps/`` — cached route-map PNGs for the current week (lazy-filled)
- ``guild_calendars/<guild_id>.json`` — per-server calendar overlays (hides / edits / custom events)
- ``guilds/<guild_id>.json`` — per-server channel/schedule/toggles

Legacy ``data/config.json`` (all guilds in one file) is migrated automatically
on first access, then renamed to ``config.json.bak``.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import RLock
from typing import Any

from config import BUS_MAX_SUBSCRIPTIONS_PER_USER, CENTRAL_TZ, POLLING_DAY_START_HOUR

log = logging.getLogger("cadethelper.storage")

DATA_DIR = Path(__file__).resolve().parent / "data"
GLOBAL_PATH = DATA_DIR / "global.json"
CALENDAR_PATH = DATA_DIR / "calendar.json"
CALENDAR_KEYWORDS_PATH = DATA_DIR / "calendar_keywords.json"
SUBSCRIBERS_PATH = DATA_DIR / "subscribers.json"
BUS_SUBSCRIPTIONS_PATH = DATA_DIR / "bus_subscriptions.json"
BUS_ROUTES_PATH = DATA_DIR / "bus_routes.json"
BUS_PATTERNS_PATH = DATA_DIR / "bus_patterns.json"
BUS_MAPS_DIR = DATA_DIR / "bus_maps"
GUILD_CALENDARS_DIR = DATA_DIR / "guild_calendars"
GUILDS_DIR = DATA_DIR / "guilds"
LEGACY_PATH = DATA_DIR / "config.json"
_lock = RLock()
_migrated = False

# Monday=0 … Sunday=6 (matches datetime.weekday())
WEEKDAY_NAMES = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)
DEFAULT_DAILY_DAYS = [0, 1, 2, 3, 4]  # Mon–Fri


def _empty_global() -> dict[str, Any]:
    return {
        "last_known_uod": None,
        "last_weather_threat": None,
        "first_uod_of_day": None,
        "last_uod_poll_at": None,
        "last_weather_poll_at": None,
    }


def _empty_calendar() -> dict[str, Any]:
    return {"months": {}}


def _empty_subscribers() -> dict[str, Any]:
    return {"uod": [], "weather": [], "blocked": []}


def _empty_bus_subscriptions() -> dict[str, Any]:
    return {"subscriptions": []}


def _empty_bus_routes() -> dict[str, Any]:
    return {"week_key": None, "retrieved_at": None, "routes": []}


def _empty_bus_patterns() -> dict[str, Any]:
    return {"week_key": None, "routes": {}}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _atomic_write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
        f.write("\n")
    tmp.replace(path)


def _read_json(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        with path.open(encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        log.exception("Failed to read %s", path)
        return None
    if not isinstance(data, dict):
        log.error("%s is not a JSON object; ignoring", path)
        return None
    return data


def _guild_path(guild_id: int) -> Path:
    return GUILDS_DIR / f"{int(guild_id)}.json"


def _migrate_legacy_locked() -> None:
    """Split legacy ``config.json`` into ``global.json`` + ``guilds/*.json``."""
    global _migrated
    if _migrated:
        return
    _migrated = True

    if not LEGACY_PATH.exists():
        return
    if GLOBAL_PATH.exists() or any(GUILDS_DIR.glob("*.json")):
        log.warning(
            "Legacy %s found but new layout already exists; leaving legacy file in place",
            LEGACY_PATH,
        )
        return

    raw = _read_json(LEGACY_PATH)
    if raw is None:
        return

    guilds = raw.pop("guilds", {})
    if not isinstance(guilds, dict):
        guilds = {}

    global_data = _empty_global()
    if "last_known_uod" in raw:
        global_data["last_known_uod"] = raw.pop("last_known_uod")
    if "last_weather_threat" in raw:
        global_data["last_weather_threat"] = raw.pop("last_weather_threat")
    # Preserve any other top-level keys (e.g. unused report_history)
    for key, value in raw.items():
        global_data[key] = value

    try:
        _atomic_write(GLOBAL_PATH, global_data)
        for guild_key, entry in guilds.items():
            try:
                gid = int(guild_key)
            except (TypeError, ValueError):
                log.warning("Skipping non-integer guild key %r during migration", guild_key)
                continue
            if isinstance(entry, dict):
                _atomic_write(_guild_path(gid), _normalize_guild_entry(entry))
        bak = LEGACY_PATH.with_suffix(".json.bak")
        LEGACY_PATH.replace(bak)
        log.info(
            "Migrated legacy %s → %s + %s (%d guilds); backup at %s",
            LEGACY_PATH.name,
            GLOBAL_PATH.name,
            GUILDS_DIR.name,
            len(guilds),
            bak.name,
        )
    except OSError:
        log.exception("Failed to migrate legacy %s", LEGACY_PATH)


def _load_global() -> dict[str, Any]:
    with _lock:
        _migrate_legacy_locked()
        data = _read_json(GLOBAL_PATH)
        if data is None:
            return _empty_global()
        data.setdefault("last_known_uod", None)
        data.setdefault("last_weather_threat", None)
        data.setdefault("first_uod_of_day", None)
        data.setdefault("last_uod_poll_at", None)
        data.setdefault("last_weather_poll_at", None)
        return data


def _save_global(data: dict[str, Any]) -> None:
    with _lock:
        _atomic_write(GLOBAL_PATH, data)


def _load_calendar() -> dict[str, Any]:
    """Load ``calendar.json``, migrating legacy ``calendar_months`` from global if needed."""
    with _lock:
        _migrate_legacy_locked()
        data = _read_json(CALENDAR_PATH)
        if data is None:
            data = _empty_calendar()
        if not isinstance(data.get("months"), dict):
            data["months"] = {}

        # One-time move from older global.json embedding.
        global_data = _read_json(GLOBAL_PATH)
        if isinstance(global_data, dict) and "calendar_months" in global_data:
            legacy = global_data.pop("calendar_months")
            if isinstance(legacy, dict) and legacy:
                for key, entry in legacy.items():
                    if key not in data["months"] and isinstance(entry, dict):
                        data["months"][key] = entry
                log.info(
                    "Migrated %s calendar month(s) from global.json to calendar.json",
                    len(legacy),
                )
            _atomic_write(GLOBAL_PATH, global_data)
            _atomic_write(CALENDAR_PATH, data)
        elif not CALENDAR_PATH.exists():
            _atomic_write(CALENDAR_PATH, data)

        return data


def _save_calendar(data: dict[str, Any]) -> None:
    with _lock:
        if not isinstance(data.get("months"), dict):
            data["months"] = {}
        _atomic_write(CALENDAR_PATH, data)


def _parse_user_id_list(raw: Any) -> list[int]:
    if not isinstance(raw, list):
        return []
    out: list[int] = []
    for item in raw:
        try:
            uid = int(item)
        except (TypeError, ValueError):
            continue
        if uid not in out:
            out.append(uid)
    return out


def _load_subscribers() -> dict[str, Any]:
    with _lock:
        data = _read_json(SUBSCRIBERS_PATH)
        if data is None:
            data = _empty_subscribers()
        data["uod"] = _parse_user_id_list(data.get("uod"))
        data["weather"] = _parse_user_id_list(data.get("weather"))
        data["blocked"] = _parse_user_id_list(data.get("blocked"))
        if not SUBSCRIBERS_PATH.exists():
            _atomic_write(SUBSCRIBERS_PATH, data)
        return data


def _save_subscribers(data: dict[str, Any]) -> None:
    with _lock:
        payload = {
            "uod": _parse_user_id_list(data.get("uod")),
            "weather": _parse_user_id_list(data.get("weather")),
            "blocked": _parse_user_id_list(data.get("blocked")),
        }
        _atomic_write(SUBSCRIBERS_PATH, payload)


def _load_guild_raw(guild_id: int) -> dict[str, Any] | None:
    with _lock:
        _migrate_legacy_locked()
        return _read_json(_guild_path(guild_id))


def _save_guild(guild_id: int, entry: dict[str, Any]) -> None:
    with _lock:
        _atomic_write(_guild_path(guild_id), _normalize_guild_entry(entry))


def _delete_guild_file(guild_id: int) -> bool:
    path = _guild_path(guild_id)
    with _lock:
        _migrate_legacy_locked()
        if not path.exists():
            return False
        try:
            path.unlink()
            return True
        except OSError:
            log.exception("Failed to delete guild file %s", path)
            return False


def _iter_guild_ids() -> list[int]:
    with _lock:
        _migrate_legacy_locked()
        GUILDS_DIR.mkdir(parents=True, exist_ok=True)
        ids: list[int] = []
        for path in GUILDS_DIR.glob("*.json"):
            try:
                ids.append(int(path.stem))
            except ValueError:
                continue
        ids.sort()
        return ids


def _load_all_guilds() -> dict[int, dict[str, Any]]:
    """Return {guild_id: normalized entry} for every guild file."""
    result: dict[int, dict[str, Any]] = {}
    for guild_id in _iter_guild_ids():
        raw = _load_guild_raw(guild_id)
        result[guild_id] = _normalize_guild_entry(raw)
    return result


def list_guild_ids() -> list[int]:
    """Return sorted Discord guild IDs that have a ``data/guilds/<id>.json`` file."""
    return _iter_guild_ids()


def get_guild_config(guild_id: int) -> dict[str, Any] | None:
    """Return normalized guild config, or ``None`` if no guild file exists."""
    raw = _load_guild_raw(guild_id)
    if raw is None:
        return None
    return _normalize_guild_entry(raw)


def get_global_state() -> dict[str, Any]:
    """Return a shallow copy of ``data/global.json`` (admin / diagnostics)."""
    return dict(_load_global())


def list_calendar_month_summaries() -> list[dict[str, Any]]:
    """Summaries of cached Corps calendar months (no full event payloads)."""
    raw_months = _load_calendar().get("months")
    if not isinstance(raw_months, dict):
        return []
    out: list[dict[str, Any]] = []
    for key in sorted(raw_months.keys()):
        entry = raw_months.get(key)
        if not isinstance(entry, dict):
            continue
        events = entry.get("events")
        event_count = len(events) if isinstance(events, list) else 0
        retrieved_at = entry.get("retrieved_at")
        out.append(
            {
                "key": str(key),
                "retrieved_at": str(retrieved_at) if retrieved_at else None,
                "event_count": event_count,
            }
        )
    return out


def list_guild_calendar_ids() -> list[int]:
    """Guild IDs that have a ``data/guild_calendars/<id>.json`` overlay file."""
    with _lock:
        GUILD_CALENDARS_DIR.mkdir(parents=True, exist_ok=True)
        ids: list[int] = []
        for path in GUILD_CALENDARS_DIR.glob("*.json"):
            try:
                ids.append(int(path.stem))
            except ValueError:
                continue
        ids.sort()
        return ids


def _default_guild_entry() -> dict[str, Any]:
    return {
        "guild_name": None,
        "setup_completed": False,
        "interactions_enabled": True,
        "channel_id": None,
        "uod_channel_id": None,
        "daily_days": list(DEFAULT_DAILY_DAYS),
        "auto_schedules": [],
        "last_auto_fire": None,
        "weather_daily_days": list(DEFAULT_DAILY_DAYS),
        "weather_auto_schedules": [],
        "last_weather_auto_fire": None,
        "sleeptime_periods": [],
        "uod_change_enabled": True,
        "weather_enabled": False,
        "weather_channel_id": None,
        "bot_admin_ids": [],
    }


def _normalize_guild_entry(entry: dict[str, Any] | None) -> dict[str, Any]:
    base = _default_guild_entry()
    if not isinstance(entry, dict):
        return base

    name = entry.get("guild_name")
    if isinstance(name, str) and name.strip():
        base["guild_name"] = name.strip()
    else:
        base["guild_name"] = None

    if "channel_id" in entry and entry["channel_id"] is not None:
        try:
            base["channel_id"] = int(entry["channel_id"])
        except (TypeError, ValueError):
            base["channel_id"] = None

    if "uod_channel_id" in entry and entry["uod_channel_id"] is not None:
        try:
            base["uod_channel_id"] = int(entry["uod_channel_id"])
        except (TypeError, ValueError):
            base["uod_channel_id"] = None
    else:
        base["uod_channel_id"] = None

    days = entry.get("daily_days")
    if isinstance(days, list):
        cleaned: list[int] = []
        for d in days:
            try:
                di = int(d)
            except (TypeError, ValueError):
                continue
            if 0 <= di <= 6 and di not in cleaned:
                cleaned.append(di)
        cleaned.sort()
        base["daily_days"] = cleaned
    else:
        base["daily_days"] = list(DEFAULT_DAILY_DAYS)

    schedules = entry.get("auto_schedules")
    if isinstance(schedules, list):
        normalized: list[dict[str, int]] = []
        seen: set[tuple[int, int, int]] = set()
        for item in schedules:
            parsed = _normalize_schedule(item)
            if parsed is None:
                continue
            key = (parsed["weekday"], parsed["hour"], parsed["minute"])
            if key in seen:
                continue
            seen.add(key)
            normalized.append(parsed)
        normalized.sort(key=lambda s: (s["weekday"], s["hour"], s["minute"]))
        base["auto_schedules"] = normalized

    last_fire = entry.get("last_auto_fire")
    if isinstance(last_fire, str) and last_fire:
        base["last_auto_fire"] = last_fire
    else:
        base["last_auto_fire"] = None

    weather_days = entry.get("weather_daily_days")
    if isinstance(weather_days, list):
        weather_cleaned: list[int] = []
        for d in weather_days:
            try:
                di = int(d)
            except (TypeError, ValueError):
                continue
            if 0 <= di <= 6 and di not in weather_cleaned:
                weather_cleaned.append(di)
        weather_cleaned.sort()
        base["weather_daily_days"] = weather_cleaned
    else:
        base["weather_daily_days"] = list(DEFAULT_DAILY_DAYS)

    weather_schedules = entry.get("weather_auto_schedules")
    if isinstance(weather_schedules, list):
        weather_normalized: list[dict[str, int]] = []
        weather_seen: set[tuple[int, int, int]] = set()
        for item in weather_schedules:
            parsed = _normalize_schedule(item)
            if parsed is None:
                continue
            key = (parsed["weekday"], parsed["hour"], parsed["minute"])
            if key in weather_seen:
                continue
            weather_seen.add(key)
            weather_normalized.append(parsed)
        weather_normalized.sort(
            key=lambda s: (s["weekday"], s["hour"], s["minute"])
        )
        base["weather_auto_schedules"] = weather_normalized

    weather_last_fire = entry.get("last_weather_auto_fire")
    if isinstance(weather_last_fire, str) and weather_last_fire:
        base["last_weather_auto_fire"] = weather_last_fire
    else:
        base["last_weather_auto_fire"] = None

    periods = entry.get("sleeptime_periods")
    if isinstance(periods, list):
        normalized_periods: list[dict[str, Any]] = []
        seen_periods: set[tuple[Any, ...]] = set()
        for item in periods:
            parsed = _normalize_sleeptime_period(item)
            if parsed is None:
                continue
            key = (
                parsed["start_hour"],
                parsed["start_minute"],
                parsed["end_hour"],
                parsed["end_minute"],
                tuple(parsed["days"]),
            )
            if key in seen_periods:
                continue
            seen_periods.add(key)
            normalized_periods.append(parsed)
        normalized_periods.sort(
            key=lambda p: (
                p["start_hour"],
                p["start_minute"],
                p["end_hour"],
                p["end_minute"],
                tuple(p["days"]),
            )
        )
        base["sleeptime_periods"] = normalized_periods

    # Missing key → True so existing guilds keep receiving UOD change alerts
    if "uod_change_enabled" in entry:
        base["uod_change_enabled"] = bool(entry["uod_change_enabled"])
    else:
        base["uod_change_enabled"] = True

    base["weather_enabled"] = bool(entry.get("weather_enabled", False))

    if "weather_channel_id" in entry and entry["weather_channel_id"] is not None:
        try:
            base["weather_channel_id"] = int(entry["weather_channel_id"])
        except (TypeError, ValueError):
            base["weather_channel_id"] = None
    else:
        base["weather_channel_id"] = None

    admins_raw = entry.get("bot_admin_ids")
    if isinstance(admins_raw, list):
        admins: list[int] = []
        for item in admins_raw:
            try:
                uid = int(item)
            except (TypeError, ValueError):
                continue
            if uid not in admins:
                admins.append(uid)
        base["bot_admin_ids"] = admins
    else:
        base["bot_admin_ids"] = []

    # Missing key → True when a default channel already exists (pre-field guilds)
    if "setup_completed" in entry:
        base["setup_completed"] = bool(entry["setup_completed"])
    else:
        base["setup_completed"] = base["channel_id"] is not None

    # Missing key → True so existing guilds keep receiving interactions
    if "interactions_enabled" in entry:
        base["interactions_enabled"] = bool(entry["interactions_enabled"])
    else:
        base["interactions_enabled"] = True

    return base


def _guild_allows_automation(entry: dict[str, Any]) -> bool:
    """True when the guild may receive automatic posts/alerts."""
    return bool(entry.get("setup_completed")) and bool(
        entry.get("interactions_enabled", True)
    )


def _normalize_schedule(item: Any) -> dict[str, int] | None:
    if not isinstance(item, dict):
        return None
    try:
        weekday = int(item["weekday"])
        hour = int(item["hour"])
        minute = int(item["minute"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (0 <= weekday <= 6 and 0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return {"weekday": weekday, "hour": hour, "minute": minute}


def _normalize_sleeptime_period(item: Any) -> dict[str, Any] | None:
    """Normalize a quiet-hours window. Overnight (start >= end) is allowed."""
    if not isinstance(item, dict):
        return None
    try:
        start_hour = int(item["start_hour"])
        start_minute = int(item.get("start_minute", 0))
        end_hour = int(item["end_hour"])
        end_minute = int(item.get("end_minute", 0))
    except (KeyError, TypeError, ValueError):
        return None
    if not (
        0 <= start_hour <= 23
        and 0 <= end_hour <= 23
        and 0 <= start_minute <= 59
        and 0 <= end_minute <= 59
    ):
        return None
    if (start_hour, start_minute) == (end_hour, end_minute):
        return None

    days_raw = item.get("days")
    days: list[int] = []
    if isinstance(days_raw, list):
        for d in days_raw:
            try:
                di = int(d)
            except (TypeError, ValueError):
                continue
            if 0 <= di <= 6 and di not in days:
                days.append(di)
        days.sort()
    if not days:
        days = list(range(7))

    return {
        "start_hour": start_hour,
        "start_minute": start_minute,
        "end_hour": end_hour,
        "end_minute": end_minute,
        "days": days,
    }


def _sleeptime_period_covers(
    period: dict[str, Any],
    weekday: int,
    hour: int,
    minute: int,
) -> bool:
    """Return True if CT weekday+time falls inside a sleeptime period."""
    start = (period["start_hour"], period["start_minute"])
    end = (period["end_hour"], period["end_minute"])
    now = (hour, minute)
    days: list[int] = period["days"]

    if start < end:
        # Same-calendar-day window [start, end)
        return weekday in days and start <= now < end

    # Overnight: [start, midnight) on listed days, then [midnight, end) next morning
    if now >= start:
        return weekday in days
    yesterday = (weekday - 1) % 7
    return yesterday in days and now < end


def _guild_entry(guild_id: int) -> dict[str, Any]:
    """Load (or create) a normalized guild entry. Does not write until caller saves."""
    return _normalize_guild_entry(_load_guild_raw(guild_id))


def get_guild_channel(guild_id: int) -> int | None:
    """Default auto-message channel (`channel_id`)."""
    raw = _load_guild_raw(guild_id)
    if not raw:
        return None
    channel_id = _normalize_guild_entry(raw).get("channel_id")
    return int(channel_id) if channel_id is not None else None


get_default_channel = get_guild_channel


def set_guild_channel(guild_id: int, channel_id: int) -> None:
    """Set the default auto-message channel."""
    entry = _guild_entry(guild_id)
    entry["channel_id"] = int(channel_id)
    _save_guild(guild_id, entry)


def get_uod_channel_override(guild_id: int) -> int | None:
    """Explicit UOD override only (None means fall back to default channel)."""
    raw = _load_guild_raw(guild_id)
    if not raw:
        return None
    override = _normalize_guild_entry(raw).get("uod_channel_id")
    return int(override) if override is not None else None


def get_uod_channel(guild_id: int) -> int | None:
    """Resolved UOD alert channel: override if set, else default channel."""
    raw = _load_guild_raw(guild_id)
    if not raw:
        return None
    normalized = _normalize_guild_entry(raw)
    override = normalized.get("uod_channel_id")
    if override is not None:
        return int(override)
    channel_id = normalized.get("channel_id")
    return int(channel_id) if channel_id is not None else None


def set_uod_channel(guild_id: int, channel_id: int | None) -> None:
    entry = _guild_entry(guild_id)
    entry["uod_channel_id"] = int(channel_id) if channel_id is not None else None
    _save_guild(guild_id, entry)


def remove_guild(guild_id: int) -> None:
    _delete_guild_file(guild_id)
    delete_guild_calendar(guild_id)


def touch_guild(guild_id: int, guild_name: str) -> None:
    """Create or refresh a guild file with the current Discord server name.

    Called on guild join and on bot ready (restart/reconnect).
    """
    entry = _guild_entry(guild_id)
    entry["guild_name"] = str(guild_name).strip() or None
    _save_guild(guild_id, entry)


def get_guild_name(guild_id: int) -> str | None:
    raw = _load_guild_raw(guild_id)
    if not raw:
        return None
    name = _normalize_guild_entry(raw).get("guild_name")
    return str(name) if isinstance(name, str) and name else None


def is_setup_completed(guild_id: int) -> bool:
    raw = _load_guild_raw(guild_id)
    if not raw:
        return False
    return bool(_normalize_guild_entry(raw)["setup_completed"])


def set_setup_completed(guild_id: int, completed: bool = True) -> None:
    entry = _guild_entry(guild_id)
    entry["setup_completed"] = bool(completed)
    _save_guild(guild_id, entry)


def is_interactions_enabled(guild_id: int) -> bool:
    """Developer kill-switch; default True when unset or no guild file yet."""
    raw = _load_guild_raw(guild_id)
    if not raw:
        return True
    return bool(_normalize_guild_entry(raw)["interactions_enabled"])


def set_interactions_enabled(guild_id: int, enabled: bool) -> None:
    entry = _guild_entry(guild_id)
    entry["interactions_enabled"] = bool(enabled)
    _save_guild(guild_id, entry)


def _resolved_uod_channel(entry: dict[str, Any]) -> int | None:
    override = entry.get("uod_channel_id")
    if override is not None:
        return int(override)
    channel_id = entry.get("channel_id")
    return int(channel_id) if channel_id is not None else None


def iter_alert_channels() -> list[tuple[int, int]]:
    """Return (guild_id, channel_id) for guilds with UOD change alerts enabled."""
    results: list[tuple[int, int]] = []
    for guild_id, entry in _load_all_guilds().items():
        try:
            if not _guild_allows_automation(entry):
                continue
            if not entry.get("uod_change_enabled", True):
                continue
            channel_id = _resolved_uod_channel(entry)
            if channel_id is None:
                continue
            results.append((guild_id, int(channel_id)))
        except (TypeError, ValueError):
            continue
    return results


def get_bot_admins(guild_id: int) -> list[int]:
    raw = _load_guild_raw(guild_id)
    return list(_normalize_guild_entry(raw)["bot_admin_ids"])


def is_bot_admin(guild_id: int, user_id: int) -> bool:
    return int(user_id) in get_bot_admins(guild_id)


def add_bot_admin(guild_id: int, user_id: int) -> bool:
    """Add a bot admin. Returns False if already present."""
    entry = _guild_entry(guild_id)
    admins: list[int] = entry["bot_admin_ids"]
    uid = int(user_id)
    if uid in admins:
        return False
    admins.append(uid)
    entry["bot_admin_ids"] = admins
    _save_guild(guild_id, entry)
    return True


def remove_bot_admin(guild_id: int, user_id: int) -> bool:
    """Remove a bot admin. Returns False if not present."""
    entry = _guild_entry(guild_id)
    uid = int(user_id)
    before = len(entry["bot_admin_ids"])
    entry["bot_admin_ids"] = [a for a in entry["bot_admin_ids"] if a != uid]
    if len(entry["bot_admin_ids"]) == before:
        return False
    _save_guild(guild_id, entry)
    return True


def is_uod_change_enabled(guild_id: int) -> bool:
    raw = _load_guild_raw(guild_id)
    return bool(_normalize_guild_entry(raw)["uod_change_enabled"])


def set_uod_change_enabled(guild_id: int, enabled: bool) -> None:
    entry = _guild_entry(guild_id)
    entry["uod_change_enabled"] = bool(enabled)
    _save_guild(guild_id, entry)


def get_daily_days(guild_id: int) -> list[int]:
    raw = _load_guild_raw(guild_id)
    return list(_normalize_guild_entry(raw)["daily_days"])


def set_daily_days(guild_id: int, days: list[int]) -> list[int]:
    cleaned: list[int] = []
    for d in days:
        di = int(d)
        if 0 <= di <= 6 and di not in cleaned:
            cleaned.append(di)
    cleaned.sort()
    entry = _guild_entry(guild_id)
    entry["daily_days"] = cleaned
    _save_guild(guild_id, entry)
    return cleaned


def toggle_daily_day(guild_id: int, weekday: int) -> list[int]:
    if not 0 <= weekday <= 6:
        raise ValueError("weekday must be 0–6")
    days = get_daily_days(guild_id)
    if weekday in days:
        days = [d for d in days if d != weekday]
    else:
        days.append(weekday)
        days.sort()
    return set_daily_days(guild_id, days)


def get_auto_schedules(guild_id: int) -> list[dict[str, int]]:
    raw = _load_guild_raw(guild_id)
    return list(_normalize_guild_entry(raw)["auto_schedules"])


def add_auto_schedule(guild_id: int, weekday: int, hour: int, minute: int) -> bool:
    """Add a schedule. Returns False if it already exists."""
    parsed = _normalize_schedule(
        {"weekday": weekday, "hour": hour, "minute": minute}
    )
    if parsed is None:
        raise ValueError("invalid schedule")
    entry = _guild_entry(guild_id)
    schedules: list[dict[str, int]] = entry["auto_schedules"]
    key = (parsed["weekday"], parsed["hour"], parsed["minute"])
    for existing in schedules:
        if (existing["weekday"], existing["hour"], existing["minute"]) == key:
            return False
    schedules.append(parsed)
    schedules.sort(key=lambda s: (s["weekday"], s["hour"], s["minute"]))
    entry["auto_schedules"] = schedules
    _save_guild(guild_id, entry)
    return True


def remove_auto_schedule(guild_id: int, weekday: int, hour: int, minute: int) -> bool:
    entry = _guild_entry(guild_id)
    before = len(entry["auto_schedules"])
    entry["auto_schedules"] = [
        s
        for s in entry["auto_schedules"]
        if not (
            s["weekday"] == weekday
            and s["hour"] == hour
            and s["minute"] == minute
        )
    ]
    if len(entry["auto_schedules"]) == before:
        return False
    _save_guild(guild_id, entry)
    return True


def get_last_auto_fire(guild_id: int) -> str | None:
    raw = _load_guild_raw(guild_id)
    return _normalize_guild_entry(raw).get("last_auto_fire")


def set_last_auto_fire(guild_id: int, fire_key: str) -> None:
    entry = _guild_entry(guild_id)
    entry["last_auto_fire"] = fire_key
    _save_guild(guild_id, entry)


def get_weather_daily_days(guild_id: int) -> list[int]:
    raw = _load_guild_raw(guild_id)
    return list(_normalize_guild_entry(raw)["weather_daily_days"])


def set_weather_daily_days(guild_id: int, days: list[int]) -> list[int]:
    cleaned: list[int] = []
    for d in days:
        di = int(d)
        if 0 <= di <= 6 and di not in cleaned:
            cleaned.append(di)
    cleaned.sort()
    entry = _guild_entry(guild_id)
    entry["weather_daily_days"] = cleaned
    _save_guild(guild_id, entry)
    return cleaned


def toggle_weather_daily_day(guild_id: int, weekday: int) -> list[int]:
    if not 0 <= weekday <= 6:
        raise ValueError("weekday must be 0–6")
    days = get_weather_daily_days(guild_id)
    if weekday in days:
        days = [d for d in days if d != weekday]
    else:
        days.append(weekday)
        days.sort()
    return set_weather_daily_days(guild_id, days)


def get_weather_auto_schedules(guild_id: int) -> list[dict[str, int]]:
    raw = _load_guild_raw(guild_id)
    return list(_normalize_guild_entry(raw)["weather_auto_schedules"])


def add_weather_auto_schedule(
    guild_id: int, weekday: int, hour: int, minute: int
) -> bool:
    """Add a weather schedule. Returns False if it already exists."""
    parsed = _normalize_schedule(
        {"weekday": weekday, "hour": hour, "minute": minute}
    )
    if parsed is None:
        raise ValueError("invalid schedule")
    entry = _guild_entry(guild_id)
    schedules: list[dict[str, int]] = entry["weather_auto_schedules"]
    key = (parsed["weekday"], parsed["hour"], parsed["minute"])
    for existing in schedules:
        if (existing["weekday"], existing["hour"], existing["minute"]) == key:
            return False
    schedules.append(parsed)
    schedules.sort(key=lambda s: (s["weekday"], s["hour"], s["minute"]))
    entry["weather_auto_schedules"] = schedules
    _save_guild(guild_id, entry)
    return True


def remove_weather_auto_schedule(
    guild_id: int, weekday: int, hour: int, minute: int
) -> bool:
    entry = _guild_entry(guild_id)
    before = len(entry["weather_auto_schedules"])
    entry["weather_auto_schedules"] = [
        s
        for s in entry["weather_auto_schedules"]
        if not (
            s["weekday"] == weekday
            and s["hour"] == hour
            and s["minute"] == minute
        )
    ]
    if len(entry["weather_auto_schedules"]) == before:
        return False
    _save_guild(guild_id, entry)
    return True


def get_last_weather_auto_fire(guild_id: int) -> str | None:
    raw = _load_guild_raw(guild_id)
    return _normalize_guild_entry(raw).get("last_weather_auto_fire")


def set_last_weather_auto_fire(guild_id: int, fire_key: str) -> None:
    entry = _guild_entry(guild_id)
    entry["last_weather_auto_fire"] = fire_key
    _save_guild(guild_id, entry)


def get_sleeptime_periods(guild_id: int) -> list[dict[str, Any]]:
    raw = _load_guild_raw(guild_id)
    return list(_normalize_guild_entry(raw)["sleeptime_periods"])


def add_sleeptime_period(
    guild_id: int,
    *,
    start_hour: int,
    start_minute: int,
    end_hour: int,
    end_minute: int,
    days: list[int] | None = None,
) -> bool:
    """Add a quiet-hours window. Returns False if it already exists."""
    parsed = _normalize_sleeptime_period(
        {
            "start_hour": start_hour,
            "start_minute": start_minute,
            "end_hour": end_hour,
            "end_minute": end_minute,
            "days": list(range(7)) if days is None else days,
        }
    )
    if parsed is None:
        raise ValueError("invalid sleeptime period")
    entry = _guild_entry(guild_id)
    periods: list[dict[str, Any]] = entry["sleeptime_periods"]
    key = (
        parsed["start_hour"],
        parsed["start_minute"],
        parsed["end_hour"],
        parsed["end_minute"],
        tuple(parsed["days"]),
    )
    for existing in periods:
        existing_key = (
            existing["start_hour"],
            existing["start_minute"],
            existing["end_hour"],
            existing["end_minute"],
            tuple(existing["days"]),
        )
        if existing_key == key:
            return False
    periods.append(parsed)
    periods.sort(
        key=lambda p: (
            p["start_hour"],
            p["start_minute"],
            p["end_hour"],
            p["end_minute"],
            tuple(p["days"]),
        )
    )
    entry["sleeptime_periods"] = periods
    _save_guild(guild_id, entry)
    return True


def remove_sleeptime_period(
    guild_id: int,
    *,
    start_hour: int,
    start_minute: int,
    end_hour: int,
    end_minute: int,
    days: list[int],
) -> bool:
    entry = _guild_entry(guild_id)
    target_days = tuple(sorted(days))
    before = len(entry["sleeptime_periods"])
    entry["sleeptime_periods"] = [
        p
        for p in entry["sleeptime_periods"]
        if not (
            p["start_hour"] == start_hour
            and p["start_minute"] == start_minute
            and p["end_hour"] == end_hour
            and p["end_minute"] == end_minute
            and tuple(p["days"]) == target_days
        )
    ]
    if len(entry["sleeptime_periods"]) == before:
        return False
    _save_guild(guild_id, entry)
    return True


def is_in_sleeptime(
    guild_id: int,
    when: datetime | None = None,
    *,
    periods: list[dict[str, Any]] | None = None,
) -> bool:
    """True if Central Time ``when`` falls in any sleeptime period for the guild."""
    moment = when if when is not None else datetime.now(CENTRAL_TZ)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=CENTRAL_TZ)
    else:
        moment = moment.astimezone(CENTRAL_TZ)

    if periods is None:
        periods = get_sleeptime_periods(guild_id)
    weekday = moment.weekday()
    hour = moment.hour
    minute = moment.minute
    return any(
        _sleeptime_period_covers(p, weekday, hour, minute) for p in periods
    )


def is_uod_change_day_allowed(
    guild_id: int,
    when: datetime | None = None,
) -> bool:
    """True if Central Time ``when``'s weekday is enabled for UOD change alerts."""
    moment = when if when is not None else datetime.now(CENTRAL_TZ)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=CENTRAL_TZ)
    else:
        moment = moment.astimezone(CENTRAL_TZ)
    return moment.weekday() in get_daily_days(guild_id)


def is_weather_change_day_allowed(
    guild_id: int,
    when: datetime | None = None,
) -> bool:
    """True if Central Time ``when``'s weekday is enabled for weather change alerts."""
    moment = when if when is not None else datetime.now(CENTRAL_TZ)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=CENTRAL_TZ)
    else:
        moment = moment.astimezone(CENTRAL_TZ)
    return moment.weekday() in get_weather_daily_days(guild_id)


def format_sleeptime_period(period: dict[str, Any]) -> str:
    start = f"{period['start_hour']:02d}:{period['start_minute']:02d}"
    end = f"{period['end_hour']:02d}:{period['end_minute']:02d}"
    days = period.get("days") or list(range(7))
    if list(days) == list(range(7)):
        days_label = "Every day"
    else:
        days_label = ", ".join(WEEKDAY_NAMES[d][:3] for d in days)
    return f"{start}-{end} CT ({days_label})"


def iter_auto_targets() -> list[dict[str, Any]]:
    """Guilds that can receive scheduled auto UOD posts."""
    results: list[dict[str, Any]] = []
    for guild_id, entry in _load_all_guilds().items():
        if not _guild_allows_automation(entry):
            continue
        channel_id = _resolved_uod_channel(entry)
        if channel_id is None:
            continue
        results.append(
            {
                "guild_id": guild_id,
                "channel_id": int(channel_id),
                "auto_schedules": list(entry["auto_schedules"]),
                "last_auto_fire": entry.get("last_auto_fire"),
                "sleeptime_periods": list(entry["sleeptime_periods"]),
            }
        )
    return results


def _resolved_weather_channel(entry: dict[str, Any]) -> int | None:
    override = entry.get("weather_channel_id")
    if override is not None:
        return int(override)
    channel_id = entry.get("channel_id")
    return int(channel_id) if channel_id is not None else None


def iter_weather_auto_targets() -> list[dict[str, Any]]:
    """Guilds that can receive scheduled auto weather posts."""
    results: list[dict[str, Any]] = []
    for guild_id, entry in _load_all_guilds().items():
        if not _guild_allows_automation(entry):
            continue
        channel_id = _resolved_weather_channel(entry)
        if channel_id is None:
            continue
        results.append(
            {
                "guild_id": guild_id,
                "channel_id": int(channel_id),
                "auto_schedules": list(entry["weather_auto_schedules"]),
                "last_auto_fire": entry.get("last_weather_auto_fire"),
                "sleeptime_periods": list(entry["sleeptime_periods"]),
            }
        )
    return results


def format_schedule(schedule: dict[str, int]) -> str:
    name = WEEKDAY_NAMES[schedule["weekday"]]
    return f"{name} {schedule['hour']:02d}:{schedule['minute']:02d}"


def get_last_uod() -> dict[str, str] | None:
    """Return stored UOD as {src, title, retrieved_at?}, or None if unset.

    Older configs may store only a URL string; those are normalized to
    {src, title: "Unknown"}. ``retrieved_at`` is an ISO-8601 UTC string when
    present (omitted for legacy entries that never recorded a fetch time).
    """
    raw = _load_global().get("last_known_uod")
    if raw is None:
        return None
    if isinstance(raw, str):
        if not raw:
            return None
        return {"src": raw, "title": "Unknown"}
    if isinstance(raw, dict):
        src = raw.get("src")
        if not src:
            return None
        out: dict[str, str] = {
            "src": str(src),
            "title": str(raw.get("title") or "Unknown"),
        }
        retrieved_at = raw.get("retrieved_at")
        if retrieved_at:
            out["retrieved_at"] = str(retrieved_at)
        return out
    return None


def set_last_uod(src: str, title: str, *, retrieved_at: str | None = None) -> str:
    """Persist UOD. Returns the ISO-8601 UTC ``retrieved_at`` that was stored."""
    when = retrieved_at or _utc_now_iso()
    data = _load_global()
    data["last_known_uod"] = {
        "src": src,
        "title": title,
        "retrieved_at": when,
    }
    _save_global(data)
    return when


def operational_day_key(now: datetime | None = None) -> str:
    """Return ``YYYY-MM-DD`` for the operational day starting at ``POLLING_DAY_START_HOUR`` CT.

    Times before that hour belong to the previous calendar day's operational day.
    """
    current = now.astimezone(CENTRAL_TZ) if now is not None else datetime.now(CENTRAL_TZ)
    if current.hour < POLLING_DAY_START_HOUR:
        current = current - timedelta(days=1)
    return current.strftime("%Y-%m-%d")


def get_first_uod_of_day() -> dict[str, str] | None:
    """Return ``{src, title, day_key, retrieved_at?}`` for today's first UOD, or None."""
    raw = _load_global().get("first_uod_of_day")
    if not isinstance(raw, dict):
        return None
    src = raw.get("src")
    day_key = raw.get("day_key")
    if not src or not day_key:
        return None
    out: dict[str, str] = {
        "src": str(src),
        "title": str(raw.get("title") or "Unknown"),
        "day_key": str(day_key),
    }
    retrieved_at = raw.get("retrieved_at")
    if retrieved_at:
        out["retrieved_at"] = str(retrieved_at)
    return out


def ensure_first_uod_of_day(src: str, title: str) -> bool:
    """Seed first UOD for the current operational day if missing/stale.

    Returns True when a new first-of-day entry was written.
    """
    day_key = operational_day_key()
    existing = get_first_uod_of_day()
    if existing is not None and existing.get("day_key") == day_key:
        return False
    when = _utc_now_iso()
    data = _load_global()
    data["first_uod_of_day"] = {
        "src": src,
        "title": title,
        "day_key": day_key,
        "retrieved_at": when,
    }
    _save_global(data)
    log.info("First UOD of day %s recorded: %s (%s)", day_key, title, src)
    return True


def uod_differs_from_first_of_day(src: str) -> bool:
    """True when ``src`` differs from the seeded first UOD of the current day."""
    first = get_first_uod_of_day()
    day_key = operational_day_key()
    if first is None or first.get("day_key") != day_key:
        return False
    return first["src"] != src


def is_weather_enabled(guild_id: int) -> bool:
    raw = _load_guild_raw(guild_id)
    return bool(_normalize_guild_entry(raw)["weather_enabled"])


def set_weather_enabled(guild_id: int, enabled: bool) -> None:
    entry = _guild_entry(guild_id)
    entry["weather_enabled"] = bool(enabled)
    _save_guild(guild_id, entry)


def get_weather_channel(guild_id: int) -> int | None:
    """Resolved weather alert channel: override if set, else default channel."""
    raw = _load_guild_raw(guild_id)
    if not raw:
        return None
    normalized = _normalize_guild_entry(raw)
    override = normalized.get("weather_channel_id")
    if override is not None:
        return int(override)
    channel_id = normalized.get("channel_id")
    return int(channel_id) if channel_id is not None else None


def get_weather_channel_override(guild_id: int) -> int | None:
    """Explicit weather override only (None means fall back to default channel)."""
    raw = _load_guild_raw(guild_id)
    if not raw:
        return None
    override = _normalize_guild_entry(raw).get("weather_channel_id")
    return int(override) if override is not None else None


def set_weather_channel(guild_id: int, channel_id: int | None) -> None:
    entry = _guild_entry(guild_id)
    entry["weather_channel_id"] = int(channel_id) if channel_id is not None else None
    _save_guild(guild_id, entry)


def iter_weather_targets() -> list[tuple[int, int]]:
    """Return (guild_id, channel_id) for weather-enabled guilds with a channel."""
    results: list[tuple[int, int]] = []
    for guild_id, entry in _load_all_guilds().items():
        if not _guild_allows_automation(entry):
            continue
        if not entry.get("weather_enabled"):
            continue
        override = entry.get("weather_channel_id")
        channel_id = override if override is not None else entry.get("channel_id")
        if channel_id is None:
            continue
        try:
            results.append((guild_id, int(channel_id)))
        except (TypeError, ValueError):
            continue
    return results


def _parse_notified_guild_ids(raw: Any) -> list[int]:
    if not isinstance(raw, list):
        return []
    out: list[int] = []
    for item in raw:
        try:
            gid = int(item)
        except (TypeError, ValueError):
            continue
        if gid not in out:
            out.append(gid)
    return out


def _parse_notified_user_ids(raw: Any) -> list[int]:
    return _parse_user_id_list(raw)


def _parse_poll_timestamp(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def get_last_poll_at(kind: str) -> datetime | None:
    """UTC time of the last UOD or weather poll loop fetch, or None if unset."""
    key = "last_uod_poll_at" if kind == "uod" else "last_weather_poll_at"
    return _parse_poll_timestamp(_load_global().get(key))


def set_last_poll_at(kind: str, when: datetime | None) -> None:
    """Persist the last UOD or weather poll stamp (``None`` = due on next tick)."""
    key = "last_uod_poll_at" if kind == "uod" else "last_weather_poll_at"
    data = _load_global()
    if when is None:
        data[key] = None
    else:
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        data[key] = when.astimezone(timezone.utc).replace(microsecond=0).isoformat()
    _save_global(data)


def get_last_weather_threat() -> dict[str, Any] | None:
    """Return stored weather threat state, or None if unset/inactive."""
    raw = _load_global().get("last_weather_threat")
    if not isinstance(raw, dict):
        return None
    active = bool(raw.get("active", False))
    kinds_raw = raw.get("kinds")
    kinds: list[str] = []
    if isinstance(kinds_raw, list):
        for kind in kinds_raw:
            if kind in ("rain", "thunder") and kind not in kinds:
                kinds.append(str(kind))
    summary = str(raw.get("summary") or "")
    out: dict[str, Any] = {
        "active": active,
        "kinds": kinds,
        "summary": summary,
        "notified_guild_ids": _parse_notified_guild_ids(raw.get("notified_guild_ids")),
        "notified_user_ids": _parse_notified_user_ids(raw.get("notified_user_ids")),
    }
    retrieved_at = raw.get("retrieved_at")
    if retrieved_at:
        out["retrieved_at"] = str(retrieved_at)
    for key in ("temp_high", "temp_low", "pop_max", "pop_min"):
        value = raw.get(key)
        if isinstance(value, (int, float)):
            out[key] = int(value)
    flag = raw.get("flag")
    if isinstance(flag, dict):
        out["flag"] = flag
    expected_at = raw.get("expected_at")
    if expected_at:
        out["expected_at"] = str(expected_at)
    expected_text = raw.get("expected_text")
    if isinstance(expected_text, str) and expected_text.strip():
        out["expected_text"] = expected_text.strip()
    if raw.get("confirm_pending"):
        out["confirm_pending"] = True
        first_seen = raw.get("confirm_first_seen_at")
        if first_seen:
            out["confirm_first_seen_at"] = str(first_seen)
    return out


def get_weather_notified_guild_ids() -> set[int]:
    """Guilds that already received an automatic alert for the current threat."""
    threat = get_last_weather_threat()
    if threat is None or not threat.get("active"):
        return set()
    return set(threat.get("notified_guild_ids") or [])


def get_weather_notified_user_ids() -> set[int]:
    """Users already DM'd for the current weather threat episode."""
    threat = get_last_weather_threat()
    if threat is None or not threat.get("active"):
        return set()
    return set(threat.get("notified_user_ids") or [])


def mark_weather_guilds_notified(guild_ids: list[int]) -> None:
    """Record guilds notified for the current active weather threat episode."""
    if not guild_ids:
        return
    data = _load_global()
    raw = data.get("last_weather_threat")
    if not isinstance(raw, dict) or not raw.get("active"):
        return
    notified = _parse_notified_guild_ids(raw.get("notified_guild_ids"))
    for gid in guild_ids:
        try:
            value = int(gid)
        except (TypeError, ValueError):
            continue
        if value not in notified:
            notified.append(value)
    raw["notified_guild_ids"] = notified
    data["last_weather_threat"] = raw
    _save_global(data)


def mark_weather_users_notified(user_ids: list[int]) -> None:
    """Record users DM'd for the current active weather threat episode."""
    if not user_ids:
        return
    data = _load_global()
    raw = data.get("last_weather_threat")
    if not isinstance(raw, dict) or not raw.get("active"):
        return
    notified = _parse_notified_user_ids(raw.get("notified_user_ids"))
    for uid in user_ids:
        try:
            value = int(uid)
        except (TypeError, ValueError):
            continue
        if value not in notified:
            notified.append(value)
    raw["notified_user_ids"] = notified
    data["last_weather_threat"] = raw
    _save_global(data)


def set_last_weather_threat(
    *,
    active: bool,
    kinds: list[str] | None = None,
    summary: str = "",
    retrieved_at: str | None = None,
    temp_high: int | None = None,
    temp_low: int | None = None,
    pop_max: int | None = None,
    pop_min: int | None = None,
    flag: dict[str, Any] | None = None,
    expected_at: str | None = None,
    expected_text: str | None = None,
    confirm_pending: bool = False,
    confirm_first_seen_at: str | None = None,
) -> str:
    """Persist weather threat state. Returns the ISO-8601 UTC ``retrieved_at``.

    Clears ``notified_guild_ids`` and ``notified_user_ids`` when the threat is
    inactive or when a new onset begins (inactive → active). Preserves both
    lists while a threat stays active so sleeptime catch-up / DM dedupe can
    avoid re-alerting. Optional NWS temp/PoP, Corps flag, and precip onset
    timing are kept for the admin dashboard snapshot.

    ``confirm_pending`` holds a first HRRR hit while waiting for a second
    independent check (Actions → Weather double-check). ``active`` stays
    False until that confirmation so automatic alerts do not fire yet.
    """
    when = retrieved_at or _utc_now_iso()
    cleaned_kinds: list[str] = []
    for kind in kinds or []:
        if kind in ("rain", "thunder") and kind not in cleaned_kinds:
            cleaned_kinds.append(kind)
    data = _load_global()
    prev = data.get("last_weather_threat")
    prev_active = isinstance(prev, dict) and bool(prev.get("active"))
    if active and prev_active and isinstance(prev, dict):
        notified = _parse_notified_guild_ids(prev.get("notified_guild_ids"))
        notified_users = _parse_notified_user_ids(prev.get("notified_user_ids"))
    else:
        notified = []
        notified_users = []
    entry: dict[str, Any] = {
        "active": bool(active),
        "kinds": cleaned_kinds,
        "summary": summary,
        "retrieved_at": when,
        "notified_guild_ids": notified,
        "notified_user_ids": notified_users,
    }
    if temp_high is not None:
        entry["temp_high"] = int(temp_high)
    if temp_low is not None:
        entry["temp_low"] = int(temp_low)
    if pop_max is not None:
        entry["pop_max"] = int(pop_max)
    if pop_min is not None:
        entry["pop_min"] = int(pop_min)
    if isinstance(flag, dict):
        entry["flag"] = flag
    store_timing = bool(active or confirm_pending)
    if store_timing and expected_at:
        entry["expected_at"] = str(expected_at)
    if store_timing and isinstance(expected_text, str) and expected_text.strip():
        entry["expected_text"] = expected_text.strip()
    if confirm_pending:
        entry["confirm_pending"] = True
        entry["confirm_first_seen_at"] = str(
            confirm_first_seen_at or when
        )
    data["last_weather_threat"] = entry
    _save_global(data)
    return when


def is_uod_subscriber(user_id: int) -> bool:
    """Return True if ``user_id`` is on the global UOD DM list."""
    return int(user_id) in _load_subscribers()["uod"]


def is_weather_subscriber(user_id: int) -> bool:
    """Return True if ``user_id`` is on the global weather DM list."""
    return int(user_id) in _load_subscribers()["weather"]


def iter_uod_subscribers() -> list[int]:
    """Discord user IDs subscribed to UOD change DMs (global, cross-guild)."""
    return list(_load_subscribers()["uod"])


def iter_weather_subscribers() -> list[int]:
    """Discord user IDs subscribed to weather alert DMs (global, cross-guild)."""
    return list(_load_subscribers()["weather"])


def set_uod_subscriber(user_id: int, enabled: bool) -> bool:
    """Add or remove a UOD DM subscriber. Returns True if the list changed."""
    uid = int(user_id)
    data = _load_subscribers()
    users: list[int] = list(data["uod"])
    if enabled:
        if uid in users:
            return False
        users.append(uid)
    else:
        if uid not in users:
            return False
        users = [u for u in users if u != uid]
    data["uod"] = users
    _save_subscribers(data)
    return True


def set_weather_subscriber(user_id: int, enabled: bool) -> bool:
    """Add or remove a weather DM subscriber. Returns True if the list changed."""
    uid = int(user_id)
    data = _load_subscribers()
    users: list[int] = list(data["weather"])
    if enabled:
        if uid in users:
            return False
        users.append(uid)
    else:
        if uid not in users:
            return False
        users = [u for u in users if u != uid]
    data["weather"] = users
    _save_subscribers(data)
    return True


def is_dm_blocked(user_id: int) -> bool:
    """Return True if admin blocked all bot DMs to this user."""
    return int(user_id) in _load_subscribers().get("blocked", [])


def iter_blocked_subscribers() -> list[int]:
    return list(_load_subscribers().get("blocked", []))


def set_dm_blocked(user_id: int, blocked: bool) -> bool:
    """Block or unblock DMs for a user. Returns True if the list changed."""
    uid = int(user_id)
    data = _load_subscribers()
    blocked_ids: list[int] = list(data.get("blocked") or [])
    if blocked:
        if uid in blocked_ids:
            return False
        blocked_ids.append(uid)
    else:
        if uid not in blocked_ids:
            return False
        blocked_ids = [u for u in blocked_ids if u != uid]
    data["blocked"] = blocked_ids
    _save_subscribers(data)
    return True


def list_subscriber_profiles() -> list[dict[str, Any]]:
    """Unified subscriber rows for the admin UI (UOD / weather / bus)."""
    uod = set(iter_uod_subscribers())
    weather = set(iter_weather_subscribers())
    blocked = set(iter_blocked_subscribers())
    bus_by_user: dict[int, int] = {}
    for sub in iter_bus_subscriptions():
        uid = int(sub["user_id"])
        bus_by_user[uid] = bus_by_user.get(uid, 0) + 1
    ids = sorted(uod | weather | set(bus_by_user) | blocked)
    rows: list[dict[str, Any]] = []
    for uid in ids:
        rows.append(
            {
                "user_id": uid,
                "uod": uid in uod,
                "weather": uid in weather,
                "bus_count": bus_by_user.get(uid, 0),
                "blocked": uid in blocked,
            }
        )
    return rows


def get_subscriber_profile(user_id: int) -> dict[str, Any] | None:
    uid = int(user_id)
    rows = {r["user_id"]: r for r in list_subscriber_profiles()}
    return rows.get(uid)


def _load_bus_subscriptions() -> dict[str, Any]:
    with _lock:
        data = _read_json(BUS_SUBSCRIPTIONS_PATH)
        if data is None:
            data = _empty_bus_subscriptions()
        data["subscriptions"] = _parse_bus_subscriptions(data.get("subscriptions"))
        if not BUS_SUBSCRIPTIONS_PATH.exists():
            _atomic_write(BUS_SUBSCRIPTIONS_PATH, data)
        return data


def _save_bus_subscriptions(data: dict[str, Any]) -> None:
    with _lock:
        payload = {
            "subscriptions": _parse_bus_subscriptions(data.get("subscriptions")),
        }
        _atomic_write(BUS_SUBSCRIPTIONS_PATH, payload)


def _parse_bus_days(raw: Any) -> list[int]:
    if not isinstance(raw, list) or not raw:
        return list(DEFAULT_DAILY_DAYS)
    days: list[int] = []
    seen: set[int] = set()
    for item in raw:
        try:
            day = int(item)
        except (TypeError, ValueError):
            continue
        if day < 0 or day > 6 or day in seen:
            continue
        seen.add(day)
        days.append(day)
    return days or list(DEFAULT_DAILY_DAYS)


def _parse_bus_subscription(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    try:
        user_id = int(raw.get("user_id"))
        hour = int(raw.get("hour"))
        minute = int(raw.get("minute"))
    except (TypeError, ValueError):
        return None
    if hour < 0 or hour > 23 or minute < 0 or minute > 59:
        return None
    sub_id = str(raw.get("id") or "").strip()
    route_key = str(raw.get("route_key") or "").strip()
    direction_key = str(raw.get("direction_key") or "").strip()
    stop_code = str(raw.get("stop_code") or "").strip()
    if not sub_id or not route_key or not direction_key or not stop_code:
        return None
    last_fire = raw.get("last_fire")
    return {
        "id": sub_id,
        "user_id": user_id,
        "route_key": route_key,
        "route_short_name": str(raw.get("route_short_name") or ""),
        "route_name": str(raw.get("route_name") or ""),
        "direction_key": direction_key,
        "direction_name": str(raw.get("direction_name") or ""),
        "destination": str(raw.get("destination") or ""),
        "stop_code": stop_code,
        "stop_name": str(raw.get("stop_name") or stop_code),
        "hour": hour,
        "minute": minute,
        "days": _parse_bus_days(raw.get("days")),
        "last_fire": str(last_fire) if last_fire else None,
    }


def _parse_bus_subscriptions(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in raw:
        parsed = _parse_bus_subscription(item)
        if parsed is None or parsed["id"] in seen_ids:
            continue
        seen_ids.add(parsed["id"])
        out.append(parsed)
    return out


def _new_bus_subscription_id() -> str:
    return uuid.uuid4().hex[:12]


def format_bus_subscription(sub: dict[str, Any]) -> str:
    """Human-readable one-line summary for a bus DM subscription."""
    route = sub.get("route_short_name") or "?"
    stop = sub.get("stop_name") or sub.get("stop_code") or "stop"
    direction = sub.get("direction_name") or "direction"
    dest = sub.get("destination") or ""
    dir_bit = f"{direction} → {dest}" if dest else direction
    days = sub.get("days") or []
    if set(days) == set(range(7)):
        day_bit = "Every day"
    elif days == list(DEFAULT_DAILY_DAYS):
        day_bit = "Weekdays"
    else:
        day_bit = ", ".join(WEEKDAY_NAMES[d][:3] for d in days if 0 <= d <= 6)
    time_bit = f"{int(sub['hour']):02d}:{int(sub['minute']):02d}"
    return f"{route} @ {stop} ({dir_bit}) · {day_bit} {time_bit} CT"


def get_bus_subscriptions_for_user(user_id: int) -> list[dict[str, Any]]:
    uid = int(user_id)
    return [s for s in _load_bus_subscriptions()["subscriptions"] if s["user_id"] == uid]


def iter_bus_subscriptions() -> list[dict[str, Any]]:
    """All Aggie Spirit DM subscriptions (global)."""
    return list(_load_bus_subscriptions()["subscriptions"])


def add_bus_subscription(
    user_id: int,
    *,
    route_key: str,
    route_short_name: str,
    route_name: str,
    direction_key: str,
    direction_name: str,
    destination: str,
    stop_code: str,
    stop_name: str,
    hour: int,
    minute: int,
    days: list[int],
) -> dict[str, Any] | None:
    """Add a bus DM subscription. Returns the new entry, or None if at the per-user cap."""
    uid = int(user_id)
    data = _load_bus_subscriptions()
    existing = [s for s in data["subscriptions"] if s["user_id"] == uid]
    if len(existing) >= BUS_MAX_SUBSCRIPTIONS_PER_USER:
        return None
    cleaned_days = _parse_bus_days(days)
    for sub in existing:
        if (
            sub["route_key"] == route_key
            and sub["direction_key"] == direction_key
            and sub["stop_code"] == stop_code
            and sub["hour"] == int(hour)
            and sub["minute"] == int(minute)
            and sub["days"] == cleaned_days
        ):
            return sub
    entry = {
        "id": _new_bus_subscription_id(),
        "user_id": uid,
        "route_key": str(route_key),
        "route_short_name": str(route_short_name),
        "route_name": str(route_name),
        "direction_key": str(direction_key),
        "direction_name": str(direction_name),
        "destination": str(destination or ""),
        "stop_code": str(stop_code),
        "stop_name": str(stop_name or stop_code),
        "hour": int(hour),
        "minute": int(minute),
        "days": cleaned_days,
        "last_fire": None,
    }
    data["subscriptions"].append(entry)
    _save_bus_subscriptions(data)
    return entry


def remove_bus_subscription(user_id: int, subscription_id: str) -> bool:
    """Remove one subscription owned by ``user_id``. Returns True if removed."""
    uid = int(user_id)
    sid = str(subscription_id)
    data = _load_bus_subscriptions()
    before = len(data["subscriptions"])
    data["subscriptions"] = [
        s
        for s in data["subscriptions"]
        if not (s["user_id"] == uid and s["id"] == sid)
    ]
    if len(data["subscriptions"]) == before:
        return False
    _save_bus_subscriptions(data)
    return True


def remove_all_bus_subscriptions_for_user(user_id: int) -> int:
    """Remove every bus subscription for ``user_id``. Returns count removed."""
    uid = int(user_id)
    data = _load_bus_subscriptions()
    before = len(data["subscriptions"])
    data["subscriptions"] = [
        s for s in data["subscriptions"] if s["user_id"] != uid
    ]
    removed = before - len(data["subscriptions"])
    if removed:
        _save_bus_subscriptions(data)
    return removed


def set_bus_subscription_last_fire(subscription_id: str, minute_key: str) -> None:
    """Record the CT minute key last used to DM this subscription."""
    sid = str(subscription_id)
    data = _load_bus_subscriptions()
    changed = False
    for sub in data["subscriptions"]:
        if sub["id"] == sid:
            sub["last_fire"] = str(minute_key)
            changed = True
            break
    if changed:
        _save_bus_subscriptions(data)


def bus_routes_week_key(now: datetime | None = None) -> str:
    """Monday date (YYYY-MM-DD) for the current bus-routes cache week.

    The week rolls at Monday ``POLLING_DAY_START_HOUR`` CT (default 7:00 AM).
    Times before that boundary still belong to the previous Monday's week.
    """
    current = now.astimezone(CENTRAL_TZ) if now is not None else datetime.now(CENTRAL_TZ)
    monday = (current - timedelta(days=current.weekday())).replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0,
    )
    week_start = monday.replace(
        hour=POLLING_DAY_START_HOUR,
        minute=0,
        second=0,
        microsecond=0,
    )
    if current < week_start:
        monday = monday - timedelta(days=7)
    return monday.date().isoformat()


def _load_bus_routes() -> dict[str, Any]:
    with _lock:
        data = _read_json(BUS_ROUTES_PATH)
        if data is None:
            data = _empty_bus_routes()
        week_key = data.get("week_key")
        data["week_key"] = str(week_key) if week_key else None
        retrieved = data.get("retrieved_at")
        data["retrieved_at"] = str(retrieved) if retrieved else None
        routes = data.get("routes")
        data["routes"] = routes if isinstance(routes, list) else []
        if not BUS_ROUTES_PATH.exists():
            _atomic_write(BUS_ROUTES_PATH, data)
        return data


def _save_bus_routes(data: dict[str, Any]) -> None:
    with _lock:
        payload = {
            "week_key": data.get("week_key"),
            "retrieved_at": data.get("retrieved_at"),
            "routes": data.get("routes") if isinstance(data.get("routes"), list) else [],
        }
        _atomic_write(BUS_ROUTES_PATH, payload)


def get_bus_routes_cache() -> dict[str, Any] | None:
    """Return cached route payload for the **current** week, or None if stale/empty.

    Shape: ``{ "week_key", "retrieved_at", "routes": [ ... ] }``.
    """
    data = _load_bus_routes()
    routes = data.get("routes") or []
    if not routes:
        return None
    if data.get("week_key") != bus_routes_week_key():
        return None
    return {
        "week_key": data["week_key"],
        "retrieved_at": data.get("retrieved_at"),
        "routes": list(routes),
    }


def set_bus_routes_cache(routes: list[dict[str, Any]], *, week_key: str | None = None) -> str:
    """Persist serialized Aggie Spirit routes for ``week_key`` (default: current week)."""
    key = week_key or bus_routes_week_key()
    when = _utc_now_iso()
    _save_bus_routes(
        {
            "week_key": key,
            "retrieved_at": when,
            "routes": list(routes),
        }
    )
    return when


def clear_bus_routes_cache() -> bool:
    """Wipe the cached route list. Returns True if anything was cleared."""
    data = _load_bus_routes()
    if not data.get("routes") and not data.get("week_key"):
        return False
    _save_bus_routes(_empty_bus_routes())
    return True


def clear_bus_patterns_cache() -> bool:
    """Wipe cached stops/paths for all routes. Returns True if anything was cleared."""
    data = _load_bus_patterns()
    if not data.get("week_key") and not (data.get("routes") or {}):
        return False
    _save_bus_patterns(_empty_bus_patterns())
    return True


def clear_bus_caches() -> dict[str, Any]:
    """Wipe route list, stop/path, and map PNG caches unconditionally.

    Used by ``/bus_forced``. Returns
    ``{"routes_cleared": bool, "patterns_cleared": bool, "maps_removed": int}``.
    """
    routes_cleared = clear_bus_routes_cache()
    patterns_cleared = clear_bus_patterns_cache()
    maps_removed = _clear_bus_maps(keep_week=None)
    log.info(
        "Cleared Aggie Spirit caches (routes=%s patterns=%s maps_removed=%s)",
        routes_cleared,
        patterns_cleared,
        maps_removed,
    )
    return {
        "routes_cleared": routes_cleared,
        "patterns_cleared": patterns_cleared,
        "maps_removed": maps_removed,
    }


def invalidate_stale_bus_routes_cache() -> bool:
    """Clear route/stop/map caches when their week_key is older than the current week.

    Called from the bus poll so Monday 07:00 CT rolls the caches without waiting
    for a subscribe. Returns True if anything was cleared.
    """
    current = bus_routes_week_key()
    cleared = False

    data = _load_bus_routes()
    week_key = data.get("week_key")
    if week_key or (data.get("routes") or []):
        if week_key != current:
            _save_bus_routes(_empty_bus_routes())
            log.info(
                "Cleared stale Aggie Spirit route cache (was week %s, now %s)",
                week_key,
                current,
            )
            cleared = True

    if invalidate_stale_bus_patterns_cache(current_week=current):
        cleared = True
    return cleared


def _load_bus_patterns() -> dict[str, Any]:
    with _lock:
        data = _read_json(BUS_PATTERNS_PATH)
        if data is None:
            data = _empty_bus_patterns()
        week_key = data.get("week_key")
        data["week_key"] = str(week_key) if week_key else None
        routes = data.get("routes")
        data["routes"] = routes if isinstance(routes, dict) else {}
        if not BUS_PATTERNS_PATH.exists():
            _atomic_write(BUS_PATTERNS_PATH, data)
        return data


def _save_bus_patterns(data: dict[str, Any]) -> None:
    with _lock:
        routes = data.get("routes") if isinstance(data.get("routes"), dict) else {}
        payload = {
            "week_key": data.get("week_key"),
            "routes": routes,
        }
        _atomic_write(BUS_PATTERNS_PATH, payload)


def _bus_map_path(week_key: str, route_key: str, direction_key: str) -> Path:
    safe_route = "".join(c if c.isalnum() or c in "-_" else "_" for c in route_key)[:80]
    safe_dir = "".join(
        c if c.isalnum() or c in "-_" else "_" for c in direction_key
    )[:80]
    return BUS_MAPS_DIR / week_key / f"{safe_route}__{safe_dir}.png"


def _bus_map_meta_path(week_key: str, route_key: str, direction_key: str) -> Path:
    return _bus_map_path(week_key, route_key, direction_key).with_suffix(".meta.json")


def _clear_bus_maps(*, keep_week: str | None = None) -> int:
    """Delete cached map PNGs. If ``keep_week`` is set, only remove other weeks."""
    if not BUS_MAPS_DIR.exists():
        return 0
    removed = 0
    with _lock:
        for child in list(BUS_MAPS_DIR.iterdir()):
            if keep_week is not None and child.is_dir() and child.name == keep_week:
                continue
            if child.is_file():
                child.unlink(missing_ok=True)
                removed += 1
                continue
            if child.is_dir():
                for f in child.glob("*.png"):
                    f.unlink(missing_ok=True)
                    removed += 1
                for f in child.glob("*.meta.json"):
                    f.unlink(missing_ok=True)
                try:
                    child.rmdir()
                except OSError:
                    pass
    return removed


def invalidate_stale_bus_patterns_cache(*, current_week: str | None = None) -> bool:
    """Clear per-route stop/path cache + map PNGs when the week rolls."""
    current = current_week or bus_routes_week_key()
    data = _load_bus_patterns()
    week_key = data.get("week_key")
    routes = data.get("routes") or {}
    if not week_key and not routes:
        _clear_bus_maps(keep_week=current)
        return False
    if week_key == current:
        _clear_bus_maps(keep_week=current)
        return False
    _save_bus_patterns(_empty_bus_patterns())
    removed = _clear_bus_maps(keep_week=current)
    log.info(
        "Cleared stale Aggie Spirit stop/map cache (was week %s, now %s; maps removed=%s)",
        week_key,
        current,
        removed,
    )
    return True


def get_bus_pattern_cache(route_key: str) -> dict[str, Any] | None:
    """Return cached pattern payload for ``route_key`` in the current week, or None."""
    data = _load_bus_patterns()
    if data.get("week_key") != bus_routes_week_key():
        return None
    routes = data.get("routes") or {}
    entry = routes.get(str(route_key))
    if not isinstance(entry, dict):
        return None
    directions = entry.get("directions")
    if not isinstance(directions, dict) or not directions:
        return None
    return {
        "retrieved_at": entry.get("retrieved_at"),
        "directions": directions,
    }


def set_bus_pattern_cache(
    route_key: str,
    directions: dict[str, Any],
    *,
    week_key: str | None = None,
) -> str:
    """Persist stops/path geometry for one route for ``week_key``."""
    key = week_key or bus_routes_week_key()
    when = _utc_now_iso()
    data = _load_bus_patterns()
    if data.get("week_key") != key:
        data = _empty_bus_patterns()
        data["week_key"] = key
    routes = data.get("routes")
    if not isinstance(routes, dict):
        routes = {}
    routes[str(route_key)] = {
        "retrieved_at": when,
        "directions": directions,
    }
    data["routes"] = routes
    data["week_key"] = key
    _save_bus_patterns(data)
    return when


def get_bus_map_png(route_key: str, direction_key: str) -> bytes | None:
    """Return cached route-map PNG bytes for the current week, or None."""
    week = bus_routes_week_key()
    path = _bus_map_path(week, route_key, direction_key)
    if not path.is_file():
        return None
    try:
        return path.read_bytes()
    except OSError:
        log.exception("Failed to read bus map %s", path)
        return None


def get_bus_map_meta(route_key: str, direction_key: str) -> dict[str, Any] | None:
    """Return projection metadata for a cached route map, or None."""
    week = bus_routes_week_key()
    path = _bus_map_meta_path(week, route_key, direction_key)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        log.exception("Failed to read bus map meta %s", path)
        return None
    return raw if isinstance(raw, dict) else None


def set_bus_map_png(
    route_key: str,
    direction_key: str,
    png_bytes: bytes,
    *,
    meta: dict[str, Any] | None = None,
) -> Path:
    """Write a route-map PNG under ``data/bus_maps/<week_key>/``."""
    week = bus_routes_week_key()
    path = _bus_map_path(week, route_key, direction_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(png_bytes)
    tmp.replace(path)
    if meta is not None:
        meta_path = _bus_map_meta_path(week, route_key, direction_key)
        meta_tmp = meta_path.with_suffix(meta_path.suffix + ".tmp")
        meta_tmp.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        meta_tmp.replace(meta_path)
    return path


def _calendar_month_key(year: int, month: int) -> str:
    return f"{int(year):04d}-{int(month):02d}"


def get_calendar_month(year: int, month: int) -> dict[str, Any] | None:
    """Return cached month payload ``{retrieved_at, events}`` or None.

    ``events`` is a list of serializable event dicts (id, title, url, all_day,
    start_date, end_date). ``retrieved_at`` is ISO-8601 UTC when present.
    Stored in ``data/calendar.json``.
    """
    raw_months = _load_calendar().get("months")
    if not isinstance(raw_months, dict):
        return None
    entry = raw_months.get(_calendar_month_key(year, month))
    if not isinstance(entry, dict):
        return None
    events = entry.get("events")
    if not isinstance(events, list):
        return None
    retrieved_at = entry.get("retrieved_at")
    out: dict[str, Any] = {"events": events}
    if retrieved_at:
        out["retrieved_at"] = str(retrieved_at)
    return out


def set_calendar_month(
    year: int,
    month: int,
    events: list[dict[str, Any]],
    *,
    retrieved_at: str | None = None,
) -> str:
    """Persist month events to ``calendar.json``. Returns stored ``retrieved_at``."""
    when = retrieved_at or _utc_now_iso()
    key = _calendar_month_key(year, month)
    data = _load_calendar()
    months = data.get("months")
    if not isinstance(months, dict):
        months = {}
    months[key] = {
        "retrieved_at": when,
        "events": events,
    }
    data["months"] = months
    _save_calendar(data)
    return when


def invalidate_calendar_cache() -> int:
    """Mark all cached calendar months stale so the next request re-fetches.

    Sets each month's ``retrieved_at`` far in the past (events kept until a
    successful refresh replaces them). Returns how many months were invalidated.
    """
    data = _load_calendar()
    months = data.get("months")
    if not isinstance(months, dict) or not months:
        data["months"] = {}
        _save_calendar(data)
        return 0

    stale_when = "1970-01-01T00:00:00+00:00"
    count = 0
    for entry in months.values():
        if isinstance(entry, dict):
            entry["retrieved_at"] = stale_when
            count += 1
    data["months"] = months
    _save_calendar(data)
    return count


# Default Corps calendar title→emoji rules (seeded on first access).
_DEFAULT_CALENDAR_EMOJI_RULES: list[dict[str, Any]] = [
    {"emoji": "🏈", "keywords": ["vs", "at", "Texas A&M"]},
    {"emoji": "🏃", "keywords": ["Corps Run"]},
    {"emoji": "🎉", "keywords": ["holiday"]},
    {"emoji": "🫡", "keywords": ["review", "Silver Taps"]},
    {"emoji": "📚", "keywords": ["Reading Day", "exam", "exams"]},
]


def _normalize_keyword_list(raw: Any) -> list[str]:
    if isinstance(raw, str):
        parts = [p.strip() for p in raw.split(",")]
    elif isinstance(raw, list):
        parts = [str(p).strip() for p in raw]
    else:
        return []
    out: list[str] = []
    for part in parts:
        if part and part not in out:
            out.append(part[:80])
    return out


def _normalize_calendar_emoji_rule(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    emoji = str(raw.get("emoji") or "").strip()[:16]
    keywords = _normalize_keyword_list(raw.get("keywords"))
    if not emoji or not keywords:
        return None
    rule_id = str(raw.get("id") or "").strip() or uuid.uuid4().hex[:12]
    return {"id": rule_id[:32], "emoji": emoji, "keywords": keywords}


def _default_calendar_emoji_rules() -> list[dict[str, Any]]:
    rules: list[dict[str, Any]] = []
    for entry in _DEFAULT_CALENDAR_EMOJI_RULES:
        normalized = _normalize_calendar_emoji_rule(
            {
                "id": uuid.uuid4().hex[:12],
                "emoji": entry["emoji"],
                "keywords": entry["keywords"],
            }
        )
        if normalized:
            rules.append(normalized)
    return rules


def get_calendar_emoji_rules() -> list[dict[str, Any]]:
    """Return system calendar emoji keyword rules (creates defaults if missing)."""
    with _lock:
        data = _read_json(CALENDAR_KEYWORDS_PATH)
        if data is None:
            rules = _default_calendar_emoji_rules()
            _atomic_write(CALENDAR_KEYWORDS_PATH, {"rules": rules})
            return [dict(r) for r in rules]
        raw_rules = data.get("rules") if isinstance(data, dict) else None
        if not isinstance(raw_rules, list):
            rules = _default_calendar_emoji_rules()
            _atomic_write(CALENDAR_KEYWORDS_PATH, {"rules": rules})
            return [dict(r) for r in rules]
        rules: list[dict[str, Any]] = []
        for raw in raw_rules:
            normalized = _normalize_calendar_emoji_rule(raw)
            if normalized:
                rules.append(normalized)
        cleaned = {"rules": rules}
        if cleaned != data:
            _atomic_write(CALENDAR_KEYWORDS_PATH, cleaned)
        return [dict(r) for r in rules]


def _save_calendar_emoji_rules(rules: list[dict[str, Any]]) -> None:
    cleaned: list[dict[str, Any]] = []
    for raw in rules:
        normalized = _normalize_calendar_emoji_rule(raw)
        if normalized:
            cleaned.append(normalized)
    with _lock:
        _atomic_write(CALENDAR_KEYWORDS_PATH, {"rules": cleaned})


def add_calendar_emoji_rule(emoji: str, keywords: list[str] | str) -> dict[str, Any] | None:
    """Append a keyword→emoji rule. Returns the new rule, or None if invalid."""
    rule = _normalize_calendar_emoji_rule(
        {
            "id": uuid.uuid4().hex[:12],
            "emoji": emoji,
            "keywords": keywords,
        }
    )
    if rule is None:
        return None
    rules = get_calendar_emoji_rules()
    rules.append(rule)
    _save_calendar_emoji_rules(rules)
    return rule


def update_calendar_emoji_rule(
    rule_id: str,
    *,
    emoji: str,
    keywords: list[str] | str,
) -> bool:
    """Update an existing rule by id. Returns False if missing/invalid."""
    rid = str(rule_id or "").strip()
    if not rid:
        return False
    updated = _normalize_calendar_emoji_rule(
        {"id": rid, "emoji": emoji, "keywords": keywords}
    )
    if updated is None:
        return False
    rules = get_calendar_emoji_rules()
    found = False
    for i, rule in enumerate(rules):
        if rule["id"] == rid:
            rules[i] = updated
            found = True
            break
    if not found:
        return False
    _save_calendar_emoji_rules(rules)
    return True


def remove_calendar_emoji_rule(rule_id: str) -> bool:
    """Delete a keyword→emoji rule. Returns True if something was removed."""
    rid = str(rule_id or "").strip()
    if not rid:
        return False
    rules = get_calendar_emoji_rules()
    kept = [r for r in rules if r["id"] != rid]
    if len(kept) == len(rules):
        return False
    _save_calendar_emoji_rules(kept)
    return True


def _empty_guild_calendar() -> dict[str, Any]:
    return {
        "hidden_ids": [],
        "overrides": {},
        "custom": [],
        "next_custom_id": 1,
    }


def _guild_calendar_path(guild_id: int) -> Path:
    return GUILD_CALENDARS_DIR / f"{int(guild_id)}.json"


def _normalize_guild_calendar(raw: dict[str, Any] | None) -> dict[str, Any]:
    data = _empty_guild_calendar()
    if not isinstance(raw, dict):
        return data

    hidden: list[int] = []
    for item in raw.get("hidden_ids") or []:
        try:
            hidden.append(int(item))
        except (TypeError, ValueError):
            continue
    data["hidden_ids"] = sorted(set(hidden))

    overrides: dict[str, dict[str, Any]] = {}
    raw_overrides = raw.get("overrides")
    if isinstance(raw_overrides, dict):
        for key, entry in raw_overrides.items():
            if not isinstance(entry, dict):
                continue
            try:
                corps_id = str(int(key))
            except (TypeError, ValueError):
                continue
            cleaned: dict[str, Any] = {}
            if "title" in entry and entry["title"] is not None:
                cleaned["title"] = str(entry["title"])
            if "emoji" in entry:
                cleaned["emoji"] = str(entry["emoji"] or "")
            if cleaned:
                overrides[corps_id] = cleaned
    data["overrides"] = overrides

    custom: list[dict[str, Any]] = []
    for entry in raw.get("custom") or []:
        if not isinstance(entry, dict):
            continue
        try:
            cid = int(entry["id"])
            year = int(entry["year"])
            month = int(entry["month"])
            day = int(entry["day"])
            title = str(entry.get("title") or "").strip()
        except (KeyError, TypeError, ValueError):
            continue
        if not title or month < 1 or month > 12 or day < 1 or day > 31:
            continue
        item = {
            "id": cid,
            "title": title,
            "year": year,
            "month": month,
            "day": day,
        }
        if "emoji" in entry:
            item["emoji"] = str(entry["emoji"] or "")
        custom.append(item)
    custom.sort(key=lambda e: (e["year"], e["month"], e["day"], e["id"]))
    data["custom"] = custom

    try:
        next_id = int(raw.get("next_custom_id") or 1)
    except (TypeError, ValueError):
        next_id = 1
    max_custom = max((int(e["id"]) for e in custom), default=0)
    data["next_custom_id"] = max(next_id, max_custom + 1)
    return data


def get_guild_calendar(guild_id: int) -> dict[str, Any]:
    """Return normalized per-guild calendar overlays."""
    with _lock:
        raw = _read_json(_guild_calendar_path(guild_id))
    return _normalize_guild_calendar(raw)


def _save_guild_calendar(guild_id: int, data: dict[str, Any]) -> None:
    normalized = _normalize_guild_calendar(data)
    with _lock:
        _atomic_write(_guild_calendar_path(guild_id), normalized)


def delete_guild_calendar(guild_id: int) -> bool:
    path = _guild_calendar_path(guild_id)
    with _lock:
        if not path.exists():
            return False
        try:
            path.unlink()
            return True
        except OSError:
            log.exception("Failed to delete guild calendar %s", path)
            return False


def hide_guild_corps_event(guild_id: int, event_id: int) -> None:
    data = get_guild_calendar(guild_id)
    eid = int(event_id)
    hidden = set(data["hidden_ids"])
    hidden.add(eid)
    data["hidden_ids"] = sorted(hidden)
    data["overrides"].pop(str(eid), None)
    _save_guild_calendar(guild_id, data)


def set_guild_corps_override(
    guild_id: int,
    event_id: int,
    *,
    title: str | None = None,
    emoji: str | None = None,
) -> None:
    """Set display override for a Corps event. ``emoji=""`` clears emoji."""
    data = get_guild_calendar(guild_id)
    key = str(int(event_id))
    entry = dict(data["overrides"].get(key) or {})
    if title is not None:
        cleaned = title.strip()
        if cleaned:
            entry["title"] = cleaned
    if emoji is not None:
        entry["emoji"] = emoji.strip()
    if entry:
        data["overrides"][key] = entry
    else:
        data["overrides"].pop(key, None)
    # Editing implies the event should be visible.
    data["hidden_ids"] = [i for i in data["hidden_ids"] if i != int(event_id)]
    _save_guild_calendar(guild_id, data)


def add_guild_custom_event(
    guild_id: int,
    *,
    title: str,
    year: int,
    month: int,
    day: int,
    emoji: str | None = None,
) -> dict[str, Any]:
    data = get_guild_calendar(guild_id)
    cid = int(data["next_custom_id"])
    item: dict[str, Any] = {
        "id": cid,
        "title": title.strip(),
        "year": int(year),
        "month": int(month),
        "day": int(day),
    }
    if emoji is not None and emoji.strip():
        item["emoji"] = emoji.strip()
    else:
        item["emoji"] = ""
    data["custom"].append(item)
    data["next_custom_id"] = cid + 1
    _save_guild_calendar(guild_id, data)
    return item


def update_guild_custom_event(
    guild_id: int,
    custom_id: int,
    *,
    title: str | None = None,
    year: int | None = None,
    month: int | None = None,
    day: int | None = None,
    emoji: str | None = None,
) -> bool:
    data = get_guild_calendar(guild_id)
    found = False
    for entry in data["custom"]:
        if int(entry["id"]) != int(custom_id):
            continue
        found = True
        if title is not None and title.strip():
            entry["title"] = title.strip()
        if year is not None:
            entry["year"] = int(year)
        if month is not None:
            entry["month"] = int(month)
        if day is not None:
            entry["day"] = int(day)
        if emoji is not None:
            entry["emoji"] = emoji.strip()
        break
    if not found:
        return False
    _save_guild_calendar(guild_id, data)
    return True


def delete_guild_custom_event(guild_id: int, custom_id: int) -> bool:
    data = get_guild_calendar(guild_id)
    before = len(data["custom"])
    data["custom"] = [e for e in data["custom"] if int(e["id"]) != int(custom_id)]
    if len(data["custom"]) == before:
        return False
    _save_guild_calendar(guild_id, data)
    return True
