"""Shared constants and logging for CadetHelper."""

from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

TOKEN = os.getenv("DISCORD_TOKEN")
UOD_API = "https://cadets.tamu.edu/wp-json/wp/v2/pages/389"
EVENTS_API = "https://cadets.tamu.edu/wp-json/tribe/events/v1/events"
# Serve cached month events until this age; then the next request refreshes from Tribe.
CALENDAR_CACHE_DAYS = 4
CALENDAR_MIN_YEAR = 2025
CALENDAR_MIN_MONTH = 1
CALENDAR_MAX_YEAR = 2028
CALENDAR_MAX_MONTH = 12
AGGIE_MAROON = 0x500000
CHECK_INTERVAL_MINUTES = 30
CENTRAL_TZ = ZoneInfo("America/Chicago")
AUTO_CHECK_SECONDS = 30
# Operational day for UOD/weather polling and "first UOD of the day" (subscriber DMs).
# Polling is paused from midnight until this hour CT; the first poll runs at 7:00 AM.
POLLING_DAY_START_HOUR = 7

# Texas A&M main campus (near MSC / Academic core)
TAMU_LAT = 30.6187
TAMU_LON = -96.3365
WEATHER_CHECK_MINUTES = 10
BUS_CHECK_SECONDS = 60  # Aggie Spirit DM subscription schedule poll
BUS_MAX_SUBSCRIPTIONS_PER_USER = 10
BUS_MAP_OUTPUT_SIZE = 512
BUS_MAP_MAX_TILES = 25  # OSM stitch budget when rendering a route map
AGGIE_SPIRIT_BASE = "https://aggiespirit.ts.tamu.edu"
WEATHER_LOOKAHEAD_MINUTES = 120  # default rain/thunder detection window (admin-tunable)
WEATHER_POP_THRESHOLD = 50
# Threat detection uses IEM HRRR reflectivity inside this radius of campus
WEATHER_THREAT_RANGE_MILES = 5
# IEM HRRR REFD uses the N0Q palette (index 0 = missing, 1 = -32 dBZ, +0.5 dBZ/index).
# Any non-zero index is *not* rain — light drizzle / insects / model noise sit well
# below 20 dBZ. 20 dBZ is typical light rain; 25–30 is more conservative.
WEATHER_MIN_DBZ = 20
# Automatic alerts: two HRRR hits spaced by one native 15-min forecast step
# (loads a later refd_#### raster instead of re-reading the same frame).
WEATHER_CONFIRM_WINDOW_MINUTES = 20  # must be > GAP so the 1-minute tick can recheck
WEATHER_CONFIRM_GAP_MINUTES = 15  # wait at least this long between the two checks
NWS_POINTS_URL = f"https://api.weather.gov/points/{TAMU_LAT},{TAMU_LON}"
CORPS_WX_URL = "https://corpswx.dsaapps.tamu.edu/"
# Iowa State IEM: NCEP HRRR simulated reflectivity forecast rasters (free, no key)
IEM_HRRR_DIR = "https://mesonet.agron.iastate.edu/data/gis/images/4326/hrrr"
IEM_HRRR_LATEST_META_URL = f"{IEM_HRRR_DIR}/refd_1080.json"
# Default world-file georeference for IEM HRRR REFD PNGs (also read from .wld when present)
IEM_HRRR_UL_X = -126.0
IEM_HRRR_UL_Y = 50.0
IEM_HRRR_X_RES = 0.02
IEM_HRRR_Y_RES = -0.02
IEM_HRRR_STEP_MINUTES = 15
IEM_HRRR_MAX_MINUTE = 1080  # 18-hour forecast
# /weather show map: crop to this radius around campus, then scale for Discord
WEATHER_MAP_RANGE_MILES = 15
WEATHER_MAP_BASE_ZOOM = 10  # OSM basemap detail
WEATHER_MAP_OUTPUT_SIZE = 512
# Radar loop GIF: IEM HRRR forecast (~3h ahead); blend 15-min steps to 5-min frames
# Detection/alerts use admin-tunable weather_lookahead_minutes (default 2 hours).
WEATHER_MAP_GIF_LOOKAHEAD_MINUTES = 180
WEATHER_MAP_GIF_INTERVAL_MINUTES = 5
WEATHER_MAP_GIF_FRAME_MS = 350
OSM_TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
# OSM tile servers require an identifying UA (not a generic browser string).
# https://operations.osmfoundation.org/policies/tiles/
OSM_TILE_HEADERS = {
    "User-Agent": "CadetHelper/1.0 (Discord bot; +https://github.com/CadetHelper)",
    "Accept": "image/png,image/*;q=0.8,*/*;q=0.5",
}

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; CadetHelper/1.0; +https://github.com/CadetHelper) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
}

_LOG_FORMAT = "%(asctime)s [%(levelname)s] %(message)s"


class CentralTimeFormatter(logging.Formatter):
    """Log timestamps in America/Chicago with a UTC clock note."""

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        ct = datetime.fromtimestamp(record.created, CENTRAL_TZ)
        utc = datetime.fromtimestamp(record.created, timezone.utc)
        # Prefer CST/CDT from the zone; fall back to "CT".
        zone = ct.tzname() or "CT"
        return (
            f"{ct.strftime('%Y-%m-%d %H:%M:%S')} {zone} "
            f"({utc.strftime('%Y-%m-%d %H:%M:%S')} UTC)"
        )


def format_ct_with_utc(value: str | datetime | None, *, empty: str = "—") -> str:
    """Format a stored ISO timestamp (or datetime) as Central Time with UTC noted."""
    if value is None or value == "":
        return empty
    if isinstance(value, datetime):
        dt = value
    else:
        raw = str(value).strip()
        if not raw:
            return empty
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return raw
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    ct = dt.astimezone(CENTRAL_TZ)
    utc = dt.astimezone(timezone.utc)
    zone = ct.tzname() or "CT"
    return (
        f"{ct.strftime('%Y-%m-%d %H:%M:%S')} {zone} "
        f"({utc.strftime('%Y-%m-%d %H:%M:%S')} UTC)"
    )


def _log_formatter() -> CentralTimeFormatter:
    return CentralTimeFormatter(_LOG_FORMAT)


logging.basicConfig(level=logging.INFO, format=_LOG_FORMAT)
for _handler in logging.root.handlers:
    _handler.setFormatter(_log_formatter())
log = logging.getLogger("cadethelper")


def configure_bot_file_logging() -> None:
    """Attach a rotating file handler for the Discord bot process."""
    from logging.handlers import RotatingFileHandler

    from admin_state import BOT_LOG_PATH, ensure_log_dirs

    ensure_log_dirs()
    for handler in list(log.handlers):
        if getattr(handler, "_cadethelper_bot_file", False):
            return
    handler = RotatingFileHandler(
        BOT_LOG_PATH,
        maxBytes=2_000_000,
        backupCount=3,
        encoding="utf-8",
    )
    handler.setFormatter(_log_formatter())
    handler._cadethelper_bot_file = True  # type: ignore[attr-defined]
    log.addHandler(handler)


def configure_admin_file_logging() -> None:
    """Attach a rotating file handler for the admin dashboard process."""
    from logging.handlers import RotatingFileHandler

    from admin_state import ADMIN_LOG_PATH, ensure_log_dirs

    ensure_log_dirs()
    admin_log = logging.getLogger("cadethelper.admin")
    admin_log.setLevel(logging.INFO)
    for handler in list(admin_log.handlers):
        if getattr(handler, "_cadethelper_admin_file", False):
            return
    handler = RotatingFileHandler(
        ADMIN_LOG_PATH,
        maxBytes=2_000_000,
        backupCount=3,
        encoding="utf-8",
    )
    handler.setFormatter(_log_formatter())
    handler._cadethelper_admin_file = True  # type: ignore[attr-defined]
    admin_log.addHandler(handler)
    # Also echo admin logs to the admin process terminal with CT timestamps.
    if not any(getattr(h, "_cadethelper_admin_console", False) for h in admin_log.handlers):
        console = logging.StreamHandler()
        console.setFormatter(_log_formatter())
        console._cadethelper_admin_console = True  # type: ignore[attr-defined]
        admin_log.addHandler(console)
    admin_log.propagate = False
