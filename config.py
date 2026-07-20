"""Shared constants and logging for CadetHelper."""

from __future__ import annotations

import logging
import os
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

TOKEN = os.getenv("DISCORD_TOKEN")
UOD_API = "https://cadets.tamu.edu/wp-json/wp/v2/pages/389"
AGGIE_MAROON = 0x500000
CHECK_INTERVAL_MINUTES = 30
CENTRAL_TZ = ZoneInfo("America/Chicago")
AUTO_CHECK_SECONDS = 30

# Texas A&M main campus (near MSC / Academic core)
TAMU_LAT = 30.6187
TAMU_LON = -96.3365
WEATHER_CHECK_MINUTES = 10
WEATHER_LOOKAHEAD_MINUTES = 120  # rain/thunder + temp high/low window
WEATHER_POP_THRESHOLD = 50
NWS_POINTS_URL = f"https://api.weather.gov/points/{TAMU_LAT},{TAMU_LON}"
CORPS_WX_URL = "https://corpswx.dsaapps.tamu.edu/"
RAINVIEWER_MAPS_URL = "https://api.rainviewer.com/public/weather-maps.json"
# /weather show map: crop to this radius around campus, then scale for Discord
WEATHER_MAP_RANGE_MILES = 30
WEATHER_MAP_BASE_ZOOM = 10  # OSM basemap detail
WEATHER_MAP_RADAR_ZOOM = 7  # RainViewer free tier max (higher = watermark tiles)
WEATHER_MAP_OUTPUT_SIZE = 512
OSM_TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; CadetHelper/1.0; +https://github.com/CadetHelper) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("cadethelper")
