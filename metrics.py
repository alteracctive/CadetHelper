"""Append-only action metrics for the admin usage graphs.

Events live in ``data/metrics.jsonl`` (one JSON object per line). Each event
records ``source`` as ``automated`` (scheduled/poll posts) or ``user``
(slash commands and user-triggered sends).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import RLock
from typing import Any, Literal

from storage import DATA_DIR
from config import CENTRAL_TZ

Source = Literal["automated", "user"]

METRICS_PATH = DATA_DIR / "metrics.jsonl"
_lock = RLock()
_RETENTION = timedelta(hours=48)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def record(
    action: str,
    *,
    source: Source,
    guild_id: int | None = None,
    user_id: int | None = None,
) -> None:
    """Append one usage event (slash command or successful post/DM)."""
    event: dict[str, Any] = {
        "ts": _utc_now().isoformat(),
        "action": str(action),
        "source": "automated" if source == "automated" else "user",
    }
    if guild_id is not None:
        event["guild_id"] = int(guild_id)
    if user_id is not None:
        event["user_id"] = int(user_id)
    line = json.dumps(event, separators=(",", ":")) + "\n"
    with _lock:
        METRICS_PATH.parent.mkdir(parents=True, exist_ok=True)
        with METRICS_PATH.open("a", encoding="utf-8") as f:
            f.write(line)


def _parse_ts(raw: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _read_events_since(since: datetime) -> list[dict[str, Any]]:
    if not METRICS_PATH.exists():
        return []
    out: list[dict[str, Any]] = []
    try:
        with METRICS_PATH.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(event, dict):
                    continue
                ts = _parse_ts(str(event.get("ts") or ""))
                if ts is None or ts < since:
                    continue
                out.append(event)
    except OSError:
        return []
    return out


def usage_buckets(
    *,
    hours: int = 24,
    interval_minutes: int = 30,
    guild_id: int | None = None,
    user_id: int | None = None,
) -> dict[str, Any]:
    """Return 30-minute bucket series for the last ``hours``.

    Keys: ``labels``, ``all``, ``automated``, ``user``.
    """
    now = _utc_now()
    # Align end to current half-hour boundary (exclusive end = next bucket start).
    end_minute = (now.minute // interval_minutes) * interval_minutes
    window_end = now.replace(second=0, microsecond=0, minute=end_minute) + timedelta(
        minutes=interval_minutes
    )
    bucket_count = max(1, (hours * 60) // interval_minutes)
    window_start = window_end - timedelta(minutes=interval_minutes * bucket_count)

    labels: list[str] = []
    totals = [0] * bucket_count
    auto = [0] * bucket_count
    user = [0] * bucket_count

    for i in range(bucket_count):
        start = window_start + timedelta(minutes=interval_minutes * i)
        labels.append(start.astimezone(CENTRAL_TZ).strftime("%H:%M"))

    since = window_start - _RETENTION  # unused; filter below
    del since
    for event in _read_events_since(window_start):
        if guild_id is not None:
            try:
                if int(event.get("guild_id")) != int(guild_id):
                    continue
            except (TypeError, ValueError):
                continue
        if user_id is not None:
            try:
                if int(event.get("user_id")) != int(user_id):
                    continue
            except (TypeError, ValueError):
                continue
        ts = _parse_ts(str(event.get("ts") or ""))
        if ts is None or ts < window_start or ts >= window_end:
            continue
        idx = int((ts - window_start).total_seconds() // (interval_minutes * 60))
        if idx < 0 or idx >= bucket_count:
            continue
        totals[idx] += 1
        src = event.get("source")
        if src == "automated":
            auto[idx] += 1
        else:
            user[idx] += 1

    return {
        "labels": labels,
        "all": totals,
        "automated": auto,
        "user": user,
        "interval_minutes": interval_minutes,
        "hours": hours,
        "total": sum(totals),
    }
