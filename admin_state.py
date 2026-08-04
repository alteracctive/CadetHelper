"""Bot profile, admin command queue, radar cache helpers, and log paths."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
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

_profile_lock = RLock()


def _empty_profile() -> dict[str, Any]:
    return {
        "activity_name": DEFAULT_ACTIVITY,
        "description": "",
        "started_at": None,
    }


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
        return base


def save_bot_profile(
    *,
    activity_name: str | None = None,
    description: str | None = None,
    started_at: str | None = None,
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
        _atomic_write(BOT_PROFILE_PATH, current)
        return current


def mark_bot_started() -> str:
    when = _utc_now_iso()
    save_bot_profile(started_at=when)
    return when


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
