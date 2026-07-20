"""Persistent multi-guild config for CadetHelper."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any

log = logging.getLogger("cadethelper.storage")

DATA_PATH = Path(__file__).resolve().parent / "data" / "config.json"
_lock = Lock()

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


def _empty() -> dict:
    return {"last_known_uod": None, "last_weather_threat": None, "guilds": {}}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _default_guild_entry() -> dict[str, Any]:
    return {
        "channel_id": None,
        "daily_days": list(DEFAULT_DAILY_DAYS),
        "auto_schedules": [],
        "last_auto_fire": None,
        "weather_enabled": False,
        "weather_channel_id": None,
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

    base["weather_enabled"] = bool(entry.get("weather_enabled", False))

    if "weather_channel_id" in entry and entry["weather_channel_id"] is not None:
        try:
            base["weather_channel_id"] = int(entry["weather_channel_id"])
        except (TypeError, ValueError):
            base["weather_channel_id"] = None
    else:
        base["weather_channel_id"] = None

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


def load() -> dict:
    if not DATA_PATH.exists():
        return _empty()
    try:
        with DATA_PATH.open(encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        log.exception("Failed to read %s; starting fresh", DATA_PATH)
        return _empty()

    data.setdefault("last_known_uod", None)
    data.setdefault("last_weather_threat", None)
    data.setdefault("guilds", {})
    return data


def save(data: dict) -> None:
    DATA_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = DATA_PATH.with_suffix(".tmp")
    with _lock:
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        tmp.replace(DATA_PATH)


def _guild_entry(data: dict, guild_id: int) -> dict[str, Any]:
    key = str(guild_id)
    entry = _normalize_guild_entry(data["guilds"].get(key))
    data["guilds"][key] = entry
    return entry


def get_guild_channel(guild_id: int) -> int | None:
    data = load()
    entry = data["guilds"].get(str(guild_id))
    if not entry:
        return None
    channel_id = _normalize_guild_entry(entry).get("channel_id")
    return int(channel_id) if channel_id is not None else None


def set_guild_channel(guild_id: int, channel_id: int) -> None:
    data = load()
    entry = _guild_entry(data, guild_id)
    entry["channel_id"] = int(channel_id)
    save(data)


def remove_guild(guild_id: int) -> None:
    data = load()
    if str(guild_id) in data["guilds"]:
        del data["guilds"][str(guild_id)]
        save(data)


def iter_alert_channels() -> list[tuple[int, int]]:
    """Return (guild_id, channel_id) for every configured server."""
    data = load()
    results: list[tuple[int, int]] = []
    for guild_id, entry in data["guilds"].items():
        try:
            normalized = _normalize_guild_entry(entry)
            channel_id = normalized.get("channel_id")
            if channel_id is None:
                continue
            results.append((int(guild_id), int(channel_id)))
        except (TypeError, ValueError):
            continue
    return results


def get_daily_days(guild_id: int) -> list[int]:
    data = load()
    entry = data["guilds"].get(str(guild_id))
    return list(_normalize_guild_entry(entry)["daily_days"])


def set_daily_days(guild_id: int, days: list[int]) -> list[int]:
    cleaned: list[int] = []
    for d in days:
        di = int(d)
        if 0 <= di <= 6 and di not in cleaned:
            cleaned.append(di)
    cleaned.sort()
    data = load()
    entry = _guild_entry(data, guild_id)
    entry["daily_days"] = cleaned
    save(data)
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
    data = load()
    entry = data["guilds"].get(str(guild_id))
    return list(_normalize_guild_entry(entry)["auto_schedules"])


def add_auto_schedule(guild_id: int, weekday: int, hour: int, minute: int) -> bool:
    """Add a schedule. Returns False if it already exists."""
    parsed = _normalize_schedule(
        {"weekday": weekday, "hour": hour, "minute": minute}
    )
    if parsed is None:
        raise ValueError("invalid schedule")
    data = load()
    entry = _guild_entry(data, guild_id)
    schedules: list[dict[str, int]] = entry["auto_schedules"]
    key = (parsed["weekday"], parsed["hour"], parsed["minute"])
    for existing in schedules:
        if (existing["weekday"], existing["hour"], existing["minute"]) == key:
            return False
    schedules.append(parsed)
    schedules.sort(key=lambda s: (s["weekday"], s["hour"], s["minute"]))
    entry["auto_schedules"] = schedules
    save(data)
    return True


def remove_auto_schedule(guild_id: int, weekday: int, hour: int, minute: int) -> bool:
    data = load()
    entry = _guild_entry(data, guild_id)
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
    save(data)
    return True


def get_last_auto_fire(guild_id: int) -> str | None:
    data = load()
    entry = data["guilds"].get(str(guild_id))
    return _normalize_guild_entry(entry).get("last_auto_fire")


def set_last_auto_fire(guild_id: int, fire_key: str) -> None:
    data = load()
    entry = _guild_entry(data, guild_id)
    entry["last_auto_fire"] = fire_key
    save(data)


def iter_auto_targets() -> list[dict[str, Any]]:
    """Guilds that can receive scheduled auto UOD posts."""
    data = load()
    results: list[dict[str, Any]] = []
    for guild_id, raw in data["guilds"].items():
        entry = _normalize_guild_entry(raw)
        if entry.get("channel_id") is None:
            continue
        results.append(
            {
                "guild_id": int(guild_id),
                "channel_id": int(entry["channel_id"]),
                "daily_days": list(entry["daily_days"]),
                "auto_schedules": list(entry["auto_schedules"]),
                "last_auto_fire": entry.get("last_auto_fire"),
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
    raw = load().get("last_known_uod")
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
    data = load()
    data["last_known_uod"] = {
        "src": src,
        "title": title,
        "retrieved_at": when,
    }
    save(data)
    return when


def is_weather_enabled(guild_id: int) -> bool:
    data = load()
    entry = data["guilds"].get(str(guild_id))
    return bool(_normalize_guild_entry(entry)["weather_enabled"])


def set_weather_enabled(guild_id: int, enabled: bool) -> None:
    data = load()
    entry = _guild_entry(data, guild_id)
    entry["weather_enabled"] = bool(enabled)
    save(data)


def get_weather_channel(guild_id: int) -> int | None:
    """Resolved weather alert channel: override if set, else UOD channel."""
    data = load()
    entry = data["guilds"].get(str(guild_id))
    if not entry:
        return None
    normalized = _normalize_guild_entry(entry)
    override = normalized.get("weather_channel_id")
    if override is not None:
        return int(override)
    channel_id = normalized.get("channel_id")
    return int(channel_id) if channel_id is not None else None


def get_weather_channel_override(guild_id: int) -> int | None:
    """Explicit weather override only (None means fall back to UOD channel)."""
    data = load()
    entry = data["guilds"].get(str(guild_id))
    if not entry:
        return None
    override = _normalize_guild_entry(entry).get("weather_channel_id")
    return int(override) if override is not None else None


def set_weather_channel(guild_id: int, channel_id: int | None) -> None:
    data = load()
    entry = _guild_entry(data, guild_id)
    entry["weather_channel_id"] = int(channel_id) if channel_id is not None else None
    save(data)


def iter_weather_targets() -> list[tuple[int, int]]:
    """Return (guild_id, channel_id) for weather-enabled guilds with a channel."""
    data = load()
    results: list[tuple[int, int]] = []
    for guild_id, raw in data["guilds"].items():
        entry = _normalize_guild_entry(raw)
        if not entry.get("weather_enabled"):
            continue
        override = entry.get("weather_channel_id")
        channel_id = override if override is not None else entry.get("channel_id")
        if channel_id is None:
            continue
        try:
            results.append((int(guild_id), int(channel_id)))
        except (TypeError, ValueError):
            continue
    return results


def get_last_weather_threat() -> dict[str, Any] | None:
    """Return stored weather threat state, or None if unset/inactive."""
    raw = load().get("last_weather_threat")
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
    }
    retrieved_at = raw.get("retrieved_at")
    if retrieved_at:
        out["retrieved_at"] = str(retrieved_at)
    return out


def set_last_weather_threat(
    *,
    active: bool,
    kinds: list[str] | None = None,
    summary: str = "",
    retrieved_at: str | None = None,
) -> str:
    """Persist weather threat state. Returns the ISO-8601 UTC ``retrieved_at``."""
    when = retrieved_at or _utc_now_iso()
    cleaned_kinds: list[str] = []
    for kind in kinds or []:
        if kind in ("rain", "thunder") and kind not in cleaned_kinds:
            cleaned_kinds.append(kind)
    data = load()
    data["last_weather_threat"] = {
        "active": bool(active),
        "kinds": cleaned_kinds,
        "summary": summary,
        "retrieved_at": when,
    }
    save(data)
    return when
