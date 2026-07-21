"""Persistent multi-guild config for CadetHelper.

Layout (under ``data/``):

- ``global.json`` — shared state (``last_known_uod``, ``last_weather_threat``)
- ``calendar.json`` — cached Corps calendar months (``months`` map)
- ``guild_calendars/<guild_id>.json`` — per-server calendar overlays (hides / edits / custom events)
- ``guilds/<guild_id>.json`` — per-server channel/schedule/toggles

Legacy ``data/config.json`` (all guilds in one file) is migrated automatically
on first access, then renamed to ``config.json.bak``.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Any

from config import CENTRAL_TZ

log = logging.getLogger("cadethelper.storage")

DATA_DIR = Path(__file__).resolve().parent / "data"
GLOBAL_PATH = DATA_DIR / "global.json"
CALENDAR_PATH = DATA_DIR / "calendar.json"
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
    return {"last_known_uod": None, "last_weather_threat": None}


def _empty_calendar() -> dict[str, Any]:
    return {"months": {}}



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


def _load_guild_raw(guild_id: int) -> dict[str, Any] | None:
    with _lock:
        _migrate_legacy_locked()
        return _read_json(_guild_path(guild_id))


def _save_guild(guild_id: int, entry: dict[str, Any]) -> None:
    with _lock:
        _atomic_write(_guild_path(guild_id), entry)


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


def _default_guild_entry() -> dict[str, Any]:
    return {
        "channel_id": None,
        "uod_channel_id": None,
        "daily_days": list(DEFAULT_DAILY_DAYS),
        "auto_schedules": [],
        "last_auto_fire": None,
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

    return base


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
        channel_id = _resolved_uod_channel(entry)
        if channel_id is None:
            continue
        results.append(
            {
                "guild_id": guild_id,
                "channel_id": int(channel_id),
                "daily_days": list(entry["daily_days"]),
                "auto_schedules": list(entry["auto_schedules"]),
                "last_auto_fire": entry.get("last_auto_fire"),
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
    }
    retrieved_at = raw.get("retrieved_at")
    if retrieved_at:
        out["retrieved_at"] = str(retrieved_at)
    return out


def get_weather_notified_guild_ids() -> set[int]:
    """Guilds that already received an automatic alert for the current threat."""
    threat = get_last_weather_threat()
    if threat is None or not threat.get("active"):
        return set()
    return set(threat.get("notified_guild_ids") or [])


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


def set_last_weather_threat(
    *,
    active: bool,
    kinds: list[str] | None = None,
    summary: str = "",
    retrieved_at: str | None = None,
) -> str:
    """Persist weather threat state. Returns the ISO-8601 UTC ``retrieved_at``.

    Clears ``notified_guild_ids`` when the threat is inactive or when a new
    onset begins (inactive → active). Preserves the list while a threat stays
    active so sleeptime catch-up can avoid re-alerting.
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
    else:
        notified = []
    data["last_weather_threat"] = {
        "active": bool(active),
        "kinds": cleaned_kinds,
        "summary": summary,
        "retrieved_at": when,
        "notified_guild_ids": notified,
    }
    _save_global(data)
    return when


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
