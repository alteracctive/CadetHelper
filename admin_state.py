"""Bot profile, admin command queue, radar cache helpers, and log paths."""

from __future__ import annotations

import platform
import shutil
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import RLock
from typing import Any

from storage import DATA_DIR, _atomic_write, _lock, _read_json, _utc_now_iso

BOT_PROFILE_PATH = DATA_DIR / "bot_profile.json"
ADMIN_COMMANDS_PATH = DATA_DIR / "admin_commands.json"
RADAR_CACHE_PATH = DATA_DIR / "cache" / "radar.gif"
RADAR_META_PATH = DATA_DIR / "cache" / "radar.meta.json"
LOGS_DIR = DATA_DIR / "logs"
BOT_LOG_PATH = LOGS_DIR / "bot.log"
ADMIN_LOG_PATH = LOGS_DIR / "admin.log"

DEFAULT_ACTIVITY = "/subscriptions"
ACTIVITY_OVERRIDE_HOURS = 2
ACTIVITY_OVERRIDE_KINDS = frozenset({"uod", "weather"})

# Polling defaults (match config.py); admin Actions can override via bot_profile.json.
MIN_WEATHER_POLL_MINUTES = 5
DEFAULT_WEATHER_POLL_MINUTES = 10
WEATHER_NIGHT_SLOWDOWN_MINUTES = 60
WEATHER_NIGHT_START_HOUR = 18  # inclusive CT
WEATHER_NIGHT_END_HOUR = 5  # exclusive CT (18:00 → 05:00 next day)
MIN_WEATHER_THREAT_RANGE_MILES = 0.25
MAX_WEATHER_THREAT_RANGE_MILES = 5.0
WEATHER_THREAT_RANGE_STEP_MILES = 0.25
DEFAULT_WEATHER_THREAT_RANGE_MILES = 5.0
MIN_WEATHER_LOOKAHEAD_MINUTES = 15
MAX_WEATHER_LOOKAHEAD_MINUTES = 120
WEATHER_LOOKAHEAD_STEP_MINUTES = 15
DEFAULT_WEATHER_LOOKAHEAD_MINUTES = 120
DEFAULT_WEATHER_CONFIRM_DOUBLE_CHECK = True
MIN_WEATHER_MIN_DBZ = 10
MAX_WEATHER_MIN_DBZ = 40
WEATHER_MIN_DBZ_STEP = 5
DEFAULT_WEATHER_MIN_DBZ = 20

MIN_UOD_POLL_MINUTES = 15
DEFAULT_UOD_POLL_MINUTES = 30
UOD_NIGHT_SLOWDOWN_MINUTES = 120
UOD_NIGHT_START_HOUR = 19  # inclusive CT
UOD_NIGHT_END_HOUR = 7  # exclusive CT (19:00 → 07:00 next day)
UOD_OVERCLOCK_NEAR_MINUTES = 30
UOD_OVERCLOCK_IMMINENT_MINUTES = 10
UOD_OVERCLOCK_AFTER_MINUTES = 10
UOD_OVERCLOCK_NEAR_INTERVAL = 5
UOD_OVERCLOCK_IMMINENT_INTERVAL = 2

_profile_lock = RLock()
_UNSET = object()


def _empty_profile() -> dict[str, Any]:
    return {
        "activity_name": DEFAULT_ACTIVITY,
        "description": "",
        "started_at": None,
        "activity_override_uod": False,
        "activity_override_weather": False,
        "activity_override": None,
        "weather_poll_minutes": DEFAULT_WEATHER_POLL_MINUTES,
        "weather_night_slowdown": False,
        "weather_threat_range_miles": DEFAULT_WEATHER_THREAT_RANGE_MILES,
        "weather_lookahead_minutes": DEFAULT_WEATHER_LOOKAHEAD_MINUTES,
        "weather_min_dbz": DEFAULT_WEATHER_MIN_DBZ,
        "weather_confirm_double_check": DEFAULT_WEATHER_CONFIRM_DOUBLE_CHECK,
        "uod_poll_minutes": DEFAULT_UOD_POLL_MINUTES,
        "uod_night_slowdown": False,
        "uod_weather_overclock": False,
    }


def _clamp_int(value: Any, *, minimum: int, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, parsed)


def _step_decimals(step: float) -> int:
    raw = f"{step:.10f}".rstrip("0")
    if "." not in raw:
        return 0
    return len(raw.split(".", 1)[1])


def _clamp_stepped(
    value: Any,
    *,
    minimum: float,
    maximum: float,
    step: float,
    default: float,
) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = float(default)
    if parsed != parsed:  # NaN
        parsed = float(default)
    steps = round((parsed - minimum) / step)
    snapped = minimum + (steps * step)
    if snapped < minimum:
        snapped = minimum
    elif snapped > maximum:
        snapped = maximum
    return round(snapped, _step_decimals(step))


def clamp_threat_range_miles(value: Any) -> float:
    return _clamp_stepped(
        value,
        minimum=MIN_WEATHER_THREAT_RANGE_MILES,
        maximum=MAX_WEATHER_THREAT_RANGE_MILES,
        step=WEATHER_THREAT_RANGE_STEP_MILES,
        default=DEFAULT_WEATHER_THREAT_RANGE_MILES,
    )


def clamp_min_dbz(value: Any) -> int:
    return int(
        round(
            _clamp_stepped(
                value,
                minimum=MIN_WEATHER_MIN_DBZ,
                maximum=MAX_WEATHER_MIN_DBZ,
                step=WEATHER_MIN_DBZ_STEP,
                default=DEFAULT_WEATHER_MIN_DBZ,
            )
        )
    )


def format_min_dbz(dbz: Any) -> str:
    return f"{clamp_min_dbz(dbz)} dBZ"


def clamp_lookahead_minutes(value: Any) -> int:
    return int(
        round(
            _clamp_stepped(
                value,
                minimum=MIN_WEATHER_LOOKAHEAD_MINUTES,
                maximum=MAX_WEATHER_LOOKAHEAD_MINUTES,
                step=WEATHER_LOOKAHEAD_STEP_MINUTES,
                default=DEFAULT_WEATHER_LOOKAHEAD_MINUTES,
            )
        )
    )


def format_threat_range_miles(miles: Any) -> str:
    """Compact miles label: 0.25 → '0.25', 1.0 → '1', 5.0 → '5'."""
    try:
        value = float(miles)
    except (TypeError, ValueError):
        value = float(DEFAULT_WEATHER_THREAT_RANGE_MILES)
    if value != value:
        value = float(DEFAULT_WEATHER_THREAT_RANGE_MILES)
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return text or "0"


def format_lookahead_minutes(minutes: Any) -> str:
    """Title-case window: 15 → '15 Minutes', 60 → '1 Hour', 90 → '1 Hour 30 Minutes'."""
    try:
        mins = int(round(float(minutes)))
    except (TypeError, ValueError):
        mins = DEFAULT_WEATHER_LOOKAHEAD_MINUTES
    mins = max(0, mins)
    hours, rem = divmod(mins, 60)
    parts: list[str] = []
    if hours:
        parts.append("1 Hour" if hours == 1 else f"{hours} Hours")
    if rem or not parts:
        parts.append(f"{rem} Minutes")
    return " ".join(parts)


def weather_alert_window_phrase() -> str:
    """Lowercase configured alert window for sentences ('2 hours', '45 minutes')."""
    return format_lookahead_minutes(
        get_polling_settings()["weather_lookahead_minutes"]
    ).lower()


def _normalize_polling_fields(data: dict[str, Any]) -> dict[str, Any]:
    """Return clamped polling settings from a profile dict."""
    return {
        "weather_poll_minutes": _clamp_int(
            data.get("weather_poll_minutes"),
            minimum=MIN_WEATHER_POLL_MINUTES,
            default=DEFAULT_WEATHER_POLL_MINUTES,
        ),
        "weather_night_slowdown": bool(data.get("weather_night_slowdown")),
        "weather_threat_range_miles": clamp_threat_range_miles(
            data.get("weather_threat_range_miles")
        ),
        "weather_lookahead_minutes": clamp_lookahead_minutes(
            data.get("weather_lookahead_minutes")
        ),
        "weather_min_dbz": clamp_min_dbz(data.get("weather_min_dbz")),
        "weather_confirm_double_check": (
            DEFAULT_WEATHER_CONFIRM_DOUBLE_CHECK
            if data.get("weather_confirm_double_check") is None
            else bool(data.get("weather_confirm_double_check"))
        ),
        "uod_poll_minutes": _clamp_int(
            data.get("uod_poll_minutes"),
            minimum=MIN_UOD_POLL_MINUTES,
            default=DEFAULT_UOD_POLL_MINUTES,
        ),
        "uod_night_slowdown": bool(data.get("uod_night_slowdown")),
        "uod_weather_overclock": bool(data.get("uod_weather_overclock")),
    }


def in_ct_hour_window(now: datetime, *, start_hour: int, end_hour: int) -> bool:
    """True when ``now`` (any tz) falls in ``[start_hour, end_hour)`` CT; overnight OK."""
    from config import CENTRAL_TZ

    ct = now.astimezone(CENTRAL_TZ) if now.tzinfo else now.replace(tzinfo=CENTRAL_TZ)
    hour = ct.hour
    if start_hour == end_hour:
        return True
    if start_hour < end_hour:
        return start_hour <= hour < end_hour
    return hour >= start_hour or hour < end_hour


def get_polling_settings(profile: dict[str, Any] | None = None) -> dict[str, Any]:
    """Admin-tunable UOD/weather poll intervals and related toggles."""
    data = profile if isinstance(profile, dict) else get_bot_profile()
    return _normalize_polling_fields(data)


def weather_poll_interval_minutes(
    settings: dict[str, Any] | None = None,
    *,
    now: datetime | None = None,
) -> int:
    """Effective weather poll interval (minutes) for the current CT time."""
    cfg = settings if isinstance(settings, dict) else get_polling_settings()
    now = now or datetime.now(timezone.utc)
    base = _clamp_int(
        cfg.get("weather_poll_minutes"),
        minimum=MIN_WEATHER_POLL_MINUTES,
        default=DEFAULT_WEATHER_POLL_MINUTES,
    )
    if cfg.get("weather_night_slowdown") and in_ct_hour_window(
        now,
        start_hour=WEATHER_NIGHT_START_HOUR,
        end_hour=WEATHER_NIGHT_END_HOUR,
    ):
        return WEATHER_NIGHT_SLOWDOWN_MINUTES
    return base


def uod_overclock_interval_minutes(
    *,
    expected_at: datetime | str | None,
    change_sent: bool = False,
    now: datetime | None = None,
) -> int | None:
    """Return 2/5 when overclock applies, else None (use normal/night interval).

    Window: from 30 minutes before ``expected_at`` through 10 minutes after.
    Within 10 minutes before/after → 2 min; within 30 minutes before → 5 min.
    Ends early when onset has arrived (``expected_at`` ≤ now) **and** a UOD
    change message was already sent for this episode.
    """
    now = now or datetime.now(timezone.utc)
    if isinstance(expected_at, str):
        expected_at = _parse_iso_utc(expected_at)
    if expected_at is None:
        return None
    if expected_at.tzinfo is None:
        expected_at = expected_at.replace(tzinfo=timezone.utc)

    delta_min = (expected_at - now).total_seconds() / 60.0
    # Past the after-hit grace window.
    if delta_min < -UOD_OVERCLOCK_AFTER_MINUTES:
        return None
    # Storm onset reached and UOD change already fan'd out → back to normal.
    if delta_min <= 0 and change_sent:
        return None
    # Too early for overclock.
    if delta_min > UOD_OVERCLOCK_NEAR_MINUTES:
        return None
    if delta_min <= UOD_OVERCLOCK_IMMINENT_MINUTES:
        return UOD_OVERCLOCK_IMMINENT_INTERVAL
    return UOD_OVERCLOCK_NEAR_INTERVAL


def uod_poll_interval_minutes(
    settings: dict[str, Any] | None = None,
    *,
    expected_at: datetime | str | None = None,
    change_sent: bool = False,
    now: datetime | None = None,
) -> int:
    """Effective UOD poll interval: overclock > night slowdown > base."""
    cfg = settings if isinstance(settings, dict) else get_polling_settings()
    now = now or datetime.now(timezone.utc)
    base = _clamp_int(
        cfg.get("uod_poll_minutes"),
        minimum=MIN_UOD_POLL_MINUTES,
        default=DEFAULT_UOD_POLL_MINUTES,
    )
    if cfg.get("uod_weather_overclock"):
        overclock = uod_overclock_interval_minutes(
            expected_at=expected_at,
            change_sent=change_sent,
            now=now,
        )
        if overclock is not None:
            return overclock
    if cfg.get("uod_night_slowdown") and in_ct_hour_window(
        now,
        start_hour=UOD_NIGHT_START_HOUR,
        end_hour=UOD_NIGHT_END_HOUR,
    ):
        return UOD_NIGHT_SLOWDOWN_MINUTES
    return base


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _normalize_activity_override(raw: Any) -> dict[str, str] | None:
    if not isinstance(raw, dict):
        return None
    kind = str(raw.get("kind") or "").strip().lower()
    name = raw.get("name")
    expires_at = raw.get("expires_at")
    if kind not in ACTIVITY_OVERRIDE_KINDS:
        return None
    if not isinstance(name, str) or not name.strip():
        return None
    if not isinstance(expires_at, str) or not expires_at.strip():
        return None
    if _parse_iso_utc(expires_at) is None:
        return None
    return {
        "kind": kind,
        "name": name.strip()[:128],
        "expires_at": expires_at.strip(),
    }


def _override_is_live(
    override: dict[str, str] | None,
    *,
    uod_enabled: bool,
    weather_enabled: bool,
    now: datetime | None = None,
) -> bool:
    if override is None:
        return False
    kind = override.get("kind")
    if kind == "uod" and not uod_enabled:
        return False
    if kind == "weather" and not weather_enabled:
        return False
    expires = _parse_iso_utc(override.get("expires_at"))
    if expires is None:
        return False
    now = now or datetime.now(timezone.utc)
    return expires > now


def get_bot_profile() -> dict[str, Any]:
    with _profile_lock:
        data = _read_json(BOT_PROFILE_PATH)
        base = _empty_profile()
        if not isinstance(data, dict):
            return base
        name = data.get("activity_name")
        if isinstance(name, str) and name.strip():
            base["activity_name"] = name.strip()[:128]
        desc = data.get("description")
        if isinstance(desc, str):
            base["description"] = desc[:400]
        started = data.get("started_at")
        if isinstance(started, str) and started.strip():
            base["started_at"] = started.strip()
        base["activity_override_uod"] = bool(data.get("activity_override_uod"))
        base["activity_override_weather"] = bool(data.get("activity_override_weather"))
        base["activity_override"] = _normalize_activity_override(
            data.get("activity_override")
        )
        base.update(_normalize_polling_fields(data))
        return base


def _format_countdown_label(remaining_seconds: int) -> str:
    if remaining_seconds <= 0:
        return "due now"
    minutes, seconds = divmod(remaining_seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


def _apply_overnight_poll_gate(
    due: datetime,
    *,
    allow_overnight: bool,
    now: datetime,
) -> tuple[datetime, bool]:
    """Push ``due`` to 7:00 AM CT when the overnight poll pause applies."""
    from config import CENTRAL_TZ, POLLING_DAY_START_HOUR

    if allow_overnight:
        return due, False
    ct_now = now.astimezone(CENTRAL_TZ)
    if ct_now.hour >= POLLING_DAY_START_HOUR:
        return due, False
    gate = ct_now.replace(
        hour=POLLING_DAY_START_HOUR,
        minute=0,
        second=0,
        microsecond=0,
    ).astimezone(timezone.utc)
    if due < gate:
        return gate, True
    return due, False


def _poll_eta_entry(
    *,
    last: datetime | None,
    interval_minutes: int,
    now: datetime,
    allow_overnight: bool,
    detail: str,
) -> dict[str, Any]:
    if last is None:
        due = now
    else:
        due = last + timedelta(minutes=max(interval_minutes, 1))
        if due < now:
            due = now
    due, gated = _apply_overnight_poll_gate(
        due, allow_overnight=allow_overnight, now=now
    )
    remaining = max(0, int((due - now).total_seconds()))
    if gated:
        detail = "paused until 7:00 AM CT"
    return {
        "due_at": due.replace(microsecond=0).isoformat(),
        "due_ms": int(due.timestamp() * 1000),
        "remaining_seconds": remaining,
        "interval_minutes": interval_minutes,
        "detail": detail,
        "label": _format_countdown_label(remaining),
    }


def poll_countdown_payload(
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Next UOD/weather fetch ETAs for the admin Dashboard timers."""
    import storage
    from config import WEATHER_CONFIRM_GAP_MINUTES, WEATHER_CONFIRM_WINDOW_MINUTES

    now = now or datetime.now(timezone.utc)
    settings = get_polling_settings()
    threat = storage.get_last_weather_threat()
    expected_at = (
        threat.get("expected_at")
        if isinstance(threat, dict) and threat.get("active")
        else None
    )
    expected_str = expected_at if isinstance(expected_at, str) else None

    uod_interval = uod_poll_interval_minutes(
        settings, expected_at=expected_str, now=now
    )
    uod_night = bool(
        settings.get("uod_night_slowdown")
        and in_ct_hour_window(
            now,
            start_hour=UOD_NIGHT_START_HOUR,
            end_hour=UOD_NIGHT_END_HOUR,
        )
    )
    uod_overclock = (
        uod_overclock_interval_minutes(expected_at=expected_str, now=now)
        if settings.get("uod_weather_overclock")
        else None
    )
    uod_overnight = uod_night or uod_overclock is not None
    if uod_overclock is not None:
        uod_detail = f"overclock · every {uod_interval} min"
    elif uod_night:
        uod_detail = f"night slowdown · every {uod_interval} min"
    else:
        uod_detail = f"every {uod_interval} min"

    weather_interval = weather_poll_interval_minutes(settings, now=now)
    weather_overnight = bool(
        settings.get("weather_night_slowdown")
        and in_ct_hour_window(
            now,
            start_hour=WEATHER_NIGHT_START_HOUR,
            end_hour=WEATHER_NIGHT_END_HOUR,
        )
    )
    if weather_overnight:
        weather_detail = f"night slowdown · every {weather_interval} min"
    else:
        weather_detail = f"every {weather_interval} min"

    uod_eta = _poll_eta_entry(
        last=storage.get_last_poll_at("uod"),
        interval_minutes=uod_interval,
        now=now,
        allow_overnight=uod_overnight,
        detail=uod_detail,
    )

    weather_eta: dict[str, Any] | None = None
    if (
        settings.get("weather_confirm_double_check")
        and isinstance(threat, dict)
        and threat.get("confirm_pending")
    ):
        first_seen = _parse_iso_utc(
            str(threat.get("confirm_first_seen_at") or "")
        )
        if first_seen is not None:
            age = (now - first_seen).total_seconds()
            window = WEATHER_CONFIRM_WINDOW_MINUTES * 60
            gap = WEATHER_CONFIRM_GAP_MINUTES * 60
            if age < window:
                recheck_at = first_seen + timedelta(seconds=gap)
                due = now if recheck_at <= now else recheck_at
                remaining = max(0, int((due - now).total_seconds()))
                weather_eta = {
                    "due_at": due.replace(microsecond=0).isoformat(),
                    "due_ms": int(due.timestamp() * 1000),
                    "remaining_seconds": remaining,
                    "interval_minutes": WEATHER_CONFIRM_GAP_MINUTES,
                    "detail": "confirming · second check",
                    "label": _format_countdown_label(remaining),
                }

    if weather_eta is None:
        weather_eta = _poll_eta_entry(
            last=storage.get_last_poll_at("weather"),
            interval_minutes=weather_interval,
            now=now,
            allow_overnight=weather_overnight,
            detail=weather_detail,
        )

    return {
        "uod": uod_eta,
        "weather": weather_eta,
        "now_ms": int(now.timestamp() * 1000),
    }


def save_bot_profile(
    *,
    activity_name: str | None = None,
    description: str | None = None,
    started_at: str | None = None,
    activity_override_uod: bool | None = None,
    activity_override_weather: bool | None = None,
    activity_override: Any = _UNSET,
    weather_poll_minutes: int | None = None,
    weather_night_slowdown: bool | None = None,
    weather_threat_range_miles: float | None = None,
    weather_lookahead_minutes: int | None = None,
    weather_min_dbz: int | None = None,
    weather_confirm_double_check: bool | None = None,
    uod_poll_minutes: int | None = None,
    uod_night_slowdown: bool | None = None,
    uod_weather_overclock: bool | None = None,
) -> dict[str, Any]:
    with _profile_lock:
        current = get_bot_profile()
        if activity_name is not None:
            cleaned = activity_name.strip()[:128] or DEFAULT_ACTIVITY
            current["activity_name"] = cleaned
        if description is not None:
            current["description"] = description.strip()[:400]
        if started_at is not None:
            current["started_at"] = started_at
        if activity_override_uod is not None:
            current["activity_override_uod"] = bool(activity_override_uod)
        if activity_override_weather is not None:
            current["activity_override_weather"] = bool(activity_override_weather)
        if activity_override is not _UNSET:
            current["activity_override"] = _normalize_activity_override(
                activity_override
            )
        if weather_poll_minutes is not None:
            current["weather_poll_minutes"] = _clamp_int(
                weather_poll_minutes,
                minimum=MIN_WEATHER_POLL_MINUTES,
                default=DEFAULT_WEATHER_POLL_MINUTES,
            )
        if weather_night_slowdown is not None:
            current["weather_night_slowdown"] = bool(weather_night_slowdown)
        if weather_threat_range_miles is not None:
            current["weather_threat_range_miles"] = clamp_threat_range_miles(
                weather_threat_range_miles
            )
        if weather_lookahead_minutes is not None:
            current["weather_lookahead_minutes"] = clamp_lookahead_minutes(
                weather_lookahead_minutes
            )
        if weather_min_dbz is not None:
            current["weather_min_dbz"] = clamp_min_dbz(weather_min_dbz)
        if weather_confirm_double_check is not None:
            current["weather_confirm_double_check"] = bool(
                weather_confirm_double_check
            )
        if uod_poll_minutes is not None:
            current["uod_poll_minutes"] = _clamp_int(
                uod_poll_minutes,
                minimum=MIN_UOD_POLL_MINUTES,
                default=DEFAULT_UOD_POLL_MINUTES,
            )
        if uod_night_slowdown is not None:
            current["uod_night_slowdown"] = bool(uod_night_slowdown)
        if uod_weather_overclock is not None:
            current["uod_weather_overclock"] = bool(uod_weather_overclock)
        # Drop a live override whose checkbox was turned off / expired.
        live = current.get("activity_override")
        if isinstance(live, dict) and not _override_is_live(
            live,
            uod_enabled=bool(current.get("activity_override_uod")),
            weather_enabled=bool(current.get("activity_override_weather")),
        ):
            current["activity_override"] = None
        _atomic_write(BOT_PROFILE_PATH, current)
        return current


def mark_bot_started() -> str:
    when = _utc_now_iso()
    save_bot_profile(started_at=when)
    return when


def effective_activity_name(profile: dict[str, Any] | None = None) -> str:
    """Presence name: timed override when live, otherwise the configured base name."""
    data = profile if isinstance(profile, dict) else get_bot_profile()
    base = str(data.get("activity_name") or DEFAULT_ACTIVITY)
    override = data.get("activity_override")
    if isinstance(override, dict) and _override_is_live(
        override,
        uod_enabled=bool(data.get("activity_override_uod")),
        weather_enabled=bool(data.get("activity_override_weather")),
    ):
        name = override.get("name")
        if isinstance(name, str) and name.strip():
            return name.strip()[:128]
    return base[:128] or DEFAULT_ACTIVITY


def clear_expired_activity_override() -> bool:
    """Clear a stale/disabled timed override. Returns True if storage changed."""
    with _profile_lock:
        current = get_bot_profile()
        override = current.get("activity_override")
        if not isinstance(override, dict):
            return False
        if _override_is_live(
            override,
            uod_enabled=bool(current.get("activity_override_uod")),
            weather_enabled=bool(current.get("activity_override_weather")),
        ):
            return False
        current["activity_override"] = None
        _atomic_write(BOT_PROFILE_PATH, current)
        return True


def start_activity_override(kind: str, name: str) -> str | None:
    """Begin a 2-hour presence override. Returns the activity name, or None if skipped.

    UOD overrides always win when enabled. A weather override is skipped while a
    live UOD override is already active (UOD priority when both apply).
    """
    kind = str(kind or "").strip().lower()
    cleaned = str(name or "").strip()[:128]
    if kind not in ACTIVITY_OVERRIDE_KINDS or not cleaned:
        return None

    expires_at = (
        datetime.now(timezone.utc) + timedelta(hours=ACTIVITY_OVERRIDE_HOURS)
    ).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    with _profile_lock:
        current = get_bot_profile()
        uod_on = bool(current.get("activity_override_uod"))
        weather_on = bool(current.get("activity_override_weather"))
        if kind == "uod" and not uod_on:
            return None
        if kind == "weather" and not weather_on:
            return None

        existing = current.get("activity_override")
        if (
            kind == "weather"
            and isinstance(existing, dict)
            and _override_is_live(
                existing, uod_enabled=uod_on, weather_enabled=weather_on
            )
            and existing.get("kind") == "uod"
        ):
            return None

        current["activity_override"] = {
            "kind": kind,
            "name": cleaned,
            "expires_at": expires_at,
        }
        _atomic_write(BOT_PROFILE_PATH, current)
        return cleaned


def refresh_activity_override_name(kind: str, name: str) -> str | None:
    """Update a live override's display name without resetting expiry.

    Returns the new name when Discord presence should change, or None when
    there is no matching live override, UOD currently wins, or the name is
    already current.
    """
    kind = str(kind or "").strip().lower()
    cleaned = str(name or "").strip()[:128]
    if kind not in ACTIVITY_OVERRIDE_KINDS or not cleaned:
        return None

    with _profile_lock:
        current = get_bot_profile()
        uod_on = bool(current.get("activity_override_uod"))
        weather_on = bool(current.get("activity_override_weather"))
        existing = current.get("activity_override")
        if not isinstance(existing, dict) or not _override_is_live(
            existing, uod_enabled=uod_on, weather_enabled=weather_on
        ):
            return None
        if existing.get("kind") != kind:
            return None
        if kind == "weather" and not weather_on:
            return None
        if kind == "uod" and not uod_on:
            return None
        if existing.get("name") == cleaned:
            return None
        expires_at = existing.get("expires_at")
        if not isinstance(expires_at, str) or not expires_at.strip():
            return None
        current["activity_override"] = {
            "kind": kind,
            "name": cleaned,
            "expires_at": expires_at.strip(),
        }
        _atomic_write(BOT_PROFILE_PATH, current)
        return cleaned


def format_uod_activity_override(title: str) -> str:
    cleaned = " ".join(str(title or "").split()) or "unknown"
    return f"new UOD: {cleaned}"[:128]


def format_weather_activity_override(
    *,
    expected_text: str | None = None,
    kinds: list[str] | None = None,
) -> str:
    if isinstance(expected_text, str) and expected_text.strip():
        return expected_text.strip()[:128]
    kinds_list = [str(k).lower() for k in (kinds or []) if k]
    if "thunder" in kinds_list and "rain" in kinds_list:
        label = "Rain/thunder"
    elif "thunder" in kinds_list:
        label = "Thunder"
    elif "rain" in kinds_list:
        label = "Rain"
    else:
        label = "Weather"
    return f"{label} expected soon on campus"[:128]


def bot_uptime_seconds() -> float | None:
    started = get_bot_profile().get("started_at")
    if not isinstance(started, str) or not started:
        return None
    try:
        dt = datetime.fromisoformat(started.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return max(0.0, (datetime.now(timezone.utc) - dt).total_seconds())


def format_uptime(seconds: float | None) -> str:
    if seconds is None:
        return "Bot offline / unknown"
    total = int(seconds)
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours or days:
        parts.append(f"{hours}h")
    parts.append(f"{minutes}m")
    parts.append(f"{secs}s")
    return " ".join(parts)


def format_bytes(num: int | float | None) -> str:
    if num is None:
        return "—"
    value = float(max(0, num))
    units = ("B", "KB", "MB", "GB", "TB", "PB")
    for unit in units[:-1]:
        if value < 1024.0:
            if unit == "B":
                return f"{int(value)} {unit}"
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{value:.1f} {units[-1]}"


def format_usage_pair(used: int | None, total: int | None) -> str:
    """Human label like ``1.2 GB / 8.0 GB (15%)``."""
    if used is None or total is None or total <= 0:
        return "Unavailable"
    pct = min(100.0, max(0.0, (used / total) * 100.0))
    return f"{format_bytes(used)} / {format_bytes(total)} ({pct:.0f}%)"


def _read_int_file(path: Path) -> int | None:
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not raw or raw == "max":
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    # Kernel sentinel for "no limit" on cgroup v1.
    if value >= 2**62:
        return None
    return value if value >= 0 else None


def _linux_cgroup_memory() -> tuple[int, int] | None:
    """Return (used, limit) when the process has a finite cgroup memory limit."""
    # cgroup v2
    used = _read_int_file(Path("/sys/fs/cgroup/memory.current"))
    limit = _read_int_file(Path("/sys/fs/cgroup/memory.max"))
    if used is not None and limit is not None and limit > 0:
        return used, limit
    # cgroup v1
    used = _read_int_file(Path("/sys/fs/cgroup/memory/memory.usage_in_bytes"))
    limit = _read_int_file(Path("/sys/fs/cgroup/memory/memory.limit_in_bytes"))
    if used is not None and limit is not None and limit > 0:
        return used, limit
    return None


def _linux_proc_memory() -> tuple[int, int] | None:
    try:
        text = Path("/proc/meminfo").read_text(encoding="utf-8")
    except OSError:
        return None
    values: dict[str, int] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, rest = line.split(":", 1)
        parts = rest.strip().split()
        if not parts:
            continue
        try:
            kib = int(parts[0])
        except ValueError:
            continue
        values[key] = kib * 1024
    total = values.get("MemTotal")
    if not total:
        return None
    available = values.get("MemAvailable")
    if available is None:
        free = values.get("MemFree", 0)
        buffers = values.get("Buffers", 0)
        cached = values.get("Cached", 0)
        available = free + buffers + cached
    used = max(0, total - available)
    return used, total


def _windows_memory() -> tuple[int, int] | None:
    try:
        import ctypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = MEMORYSTATUSEX()
        status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return None
        total = int(status.ullTotalPhys)
        available = int(status.ullAvailPhys)
        if total <= 0:
            return None
        return max(0, total - available), total
    except (AttributeError, OSError, ValueError):
        return None


def memory_usage() -> dict[str, Any]:
    """Host/container RAM usage for the admin Dashboard."""
    pair: tuple[int, int] | None = None
    source = "unknown"
    system = platform.system()
    if system == "Linux":
        pair = _linux_cgroup_memory()
        if pair is not None:
            source = "cgroup"
        else:
            pair = _linux_proc_memory()
            if pair is not None:
                source = "host"
    elif system == "Windows":
        pair = _windows_memory()
        if pair is not None:
            source = "host"
    else:
        pair = _linux_proc_memory()
        if pair is not None:
            source = "host"

    used = pair[0] if pair else None
    total = pair[1] if pair else None
    percent = None
    if used is not None and total and total > 0:
        percent = round(min(100.0, max(0.0, (used / total) * 100.0)), 1)
    return {
        "used": used,
        "total": total,
        "percent": percent,
        "source": source,
        "label": format_usage_pair(used, total),
    }


def disk_usage() -> dict[str, Any]:
    """Filesystem usage for the volume that holds ``data/``."""
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        usage = shutil.disk_usage(DATA_DIR)
    except OSError:
        return {
            "used": None,
            "total": None,
            "free": None,
            "percent": None,
            "label": "Unavailable",
        }
    used = int(usage.used)
    total = int(usage.total)
    free = int(usage.free)
    percent = None
    if total > 0:
        percent = round(min(100.0, max(0.0, (used / total) * 100.0)), 1)
    return {
        "used": used,
        "total": total,
        "free": free,
        "percent": percent,
        "label": format_usage_pair(used, total),
    }


def _empty_commands() -> dict[str, Any]:
    return {"pending": [], "results": []}


def enqueue_admin_command(cmd_type: str, payload: dict[str, Any] | None = None) -> str:
    """Queue a command for the Discord bot process. Returns command id."""
    cmd_id = uuid.uuid4().hex[:12]
    entry = {
        "id": cmd_id,
        "type": str(cmd_type),
        "payload": payload or {},
        "created_at": _utc_now_iso(),
    }
    with _lock:
        data = _read_json(ADMIN_COMMANDS_PATH) or _empty_commands()
        pending = data.get("pending")
        if not isinstance(pending, list):
            pending = []
        pending.append(entry)
        data["pending"] = pending
        if not isinstance(data.get("results"), list):
            data["results"] = []
        _atomic_write(ADMIN_COMMANDS_PATH, data)
    return cmd_id


def pop_pending_admin_commands() -> list[dict[str, Any]]:
    """Atomically take all pending admin commands."""
    with _lock:
        data = _read_json(ADMIN_COMMANDS_PATH) or _empty_commands()
        pending = data.get("pending")
        if not isinstance(pending, list) or not pending:
            return []
        data["pending"] = []
        _atomic_write(ADMIN_COMMANDS_PATH, data)
        return [p for p in pending if isinstance(p, dict)]


def record_admin_command_result(
    cmd_id: str,
    *,
    ok: bool,
    message: str,
) -> None:
    with _lock:
        data = _read_json(ADMIN_COMMANDS_PATH) or _empty_commands()
        results = data.get("results")
        if not isinstance(results, list):
            results = []
        results.append(
            {
                "id": cmd_id,
                "ok": bool(ok),
                "message": str(message)[:500],
                "finished_at": _utc_now_iso(),
            }
        )
        data["results"] = results[-50:]
        if not isinstance(data.get("pending"), list):
            data["pending"] = []
        _atomic_write(ADMIN_COMMANDS_PATH, data)


def get_admin_command_results(limit: int = 10) -> list[dict[str, Any]]:
    data = _read_json(ADMIN_COMMANDS_PATH) or _empty_commands()
    results = data.get("results")
    if not isinstance(results, list):
        return []
    return list(results[-limit:])


def save_radar_cache(gif_bytes: bytes) -> None:
    RADAR_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = RADAR_CACHE_PATH.with_suffix(".gif.tmp")
    tmp.write_bytes(gif_bytes)
    tmp.replace(RADAR_CACHE_PATH)
    _atomic_write(RADAR_META_PATH, {"retrieved_at": _utc_now_iso()})


def radar_cache_meta() -> dict[str, Any] | None:
    if not RADAR_CACHE_PATH.exists():
        return None
    meta = _read_json(RADAR_META_PATH) or {}
    return {
        "path": str(RADAR_CACHE_PATH),
        "retrieved_at": meta.get("retrieved_at"),
        "size": RADAR_CACHE_PATH.stat().st_size,
    }


def ensure_log_dirs() -> None:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)


def list_data_tree(max_depth: int = 4) -> list[dict[str, Any]]:
    """Return a nested directory listing of ``data/`` for the admin Data tab."""
    root = DATA_DIR
    root.mkdir(parents=True, exist_ok=True)

    def walk(path: Path, depth: int) -> dict[str, Any]:
        rel = path.relative_to(root).as_posix() if path != root else "."
        node: dict[str, Any] = {
            "name": path.name if path != root else "data",
            "path": rel,
            "type": "dir" if path.is_dir() else "file",
        }
        if path.is_file():
            try:
                node["size"] = path.stat().st_size
            except OSError:
                node["size"] = None
            return node
        children: list[dict[str, Any]] = []
        if depth < max_depth:
            try:
                entries = sorted(path.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
            except OSError:
                entries = []
            for child in entries:
                if child.name.startswith("."):
                    continue
                children.append(walk(child, depth + 1))
        node["children"] = children
        return node

    return [walk(root, 0)]


def read_log_tail(path: Path, *, max_bytes: int = 64_000) -> str:
    if not path.exists():
        return ""
    try:
        size = path.stat().st_size
        with path.open("rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
                f.readline()
            return f.read().decode("utf-8", errors="replace")
    except OSError:
        return ""
