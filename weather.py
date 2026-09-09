"""NWS weather fetch + rain/thunder threat detection for TAMU campus."""

from __future__ import annotations

import asyncio
import math
from datetime import datetime, timedelta, timezone
from io import BytesIO
from typing import Any
from urllib.parse import urljoin

import aiohttp
import discord
from bs4 import BeautifulSoup
from PIL import Image, ImageDraw, ImageFont

from config import (
    AGGIE_MAROON,
    CENTRAL_TZ,
    CORPS_WX_URL,
    HTTP_HEADERS,
    IEM_HRRR_DIR,
    IEM_HRRR_LATEST_META_URL,
    IEM_HRRR_MAX_MINUTE,
    IEM_HRRR_STEP_MINUTES,
    IEM_HRRR_UL_X,
    IEM_HRRR_UL_Y,
    IEM_HRRR_X_RES,
    IEM_HRRR_Y_RES,
    NWS_POINTS_URL,
    OSM_TILE_HEADERS,
    OSM_TILE_URL,
    TAMU_LAT,
    TAMU_LON,
    WEATHER_LOOKAHEAD_MINUTES,
    WEATHER_MAP_BASE_ZOOM,
    WEATHER_MAP_GIF_FRAME_MS,
    WEATHER_MAP_GIF_INTERVAL_MINUTES,
    WEATHER_MAP_GIF_LOOKAHEAD_MINUTES,
    WEATHER_MAP_OUTPUT_SIZE,
    WEATHER_MAP_RANGE_MILES,
    WEATHER_MIN_DBZ,
    WEATHER_POP_THRESHOLD,
    WEATHER_THREAT_RANGE_MILES,
    log,
)
from embeds import widen_embed

_forecast_hourly_url: str | None = None

# Discord embed color as RGB; also used for the GIF progress bar fill.
_AGGIE_MAROON_RGB = (
    (AGGIE_MAROON >> 16) & 0xFF,
    (AGGIE_MAROON >> 8) & 0xFF,
    AGGIE_MAROON & 0xFF,
)

_RAIN_KEYWORDS = ("rain", "shower", "drizzle")
_THUNDER_KEYWORDS = ("thunder", "t-storm", "tstm")

# Corps heat-flag work/rest guidance (minutes work / minutes rest).
FLAG_SAFETY_RULES: dict[str, dict[str, str]] = {
    "no flag": {
        "heat_index_range": "83–86.9",
        "easy": "No limit",
        "moderate": "No limit",
        "hard": "40/20",
    },
    "green flag": {
        "heat_index_range": "87–89.9",
        "easy": "No limit",
        "moderate": "50/10",
        "hard": "30/30",
    },
    "yellow flag": {
        "heat_index_range": "90–92.9",
        "easy": "No limit",
        "moderate": "40/20",
        "hard": "20/40",
    },
    "red flag": {
        "heat_index_range": "93–94.9",
        "easy": "No limit",
        "moderate": "30/30",
        "hard": "10/50",
    },
    "black flag": {
        "heat_index_range": "95 and above",
        "easy": "50/20",
        "moderate": "20/40",
        "hard": "0/0",
    },
}

_TILE_HEADERS = OSM_TILE_HEADERS


def _parse_iso(value: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _period_end(start: datetime, period: dict[str, Any]) -> datetime:
    end_raw = period.get("endTime")
    if isinstance(end_raw, str):
        parsed = _parse_iso(end_raw)
        if parsed is not None:
            return parsed
    return start + timedelta(hours=1)


def _overlaps_window(
    start: datetime,
    end: datetime,
    window_start: datetime,
    window_end: datetime,
) -> bool:
    return start < window_end and end > window_start


def _period_pop(period: dict[str, Any]) -> int | None:
    pop = period.get("probabilityOfPrecipitation")
    if not isinstance(pop, dict) or pop.get("value") is None:
        return None
    try:
        return int(pop["value"])
    except (TypeError, ValueError):
        return None


def _classify_period(period: dict[str, Any]) -> set[str]:
    kinds: set[str] = set()
    text = " ".join(
        str(period.get(key) or "")
        for key in ("shortForecast", "detailedForecast")
    ).lower()

    if any(kw in text for kw in _THUNDER_KEYWORDS):
        kinds.add("thunder")
        kinds.add("rain")
    elif any(kw in text for kw in _RAIN_KEYWORDS):
        kinds.add("rain")

    pop_value = _period_pop(period)
    if pop_value is not None and pop_value >= WEATHER_POP_THRESHOLD:
        kinds.add("rain")

    return kinds


async def _resolve_forecast_hourly_url(session: aiohttp.ClientSession) -> str:
    global _forecast_hourly_url
    if _forecast_hourly_url:
        return _forecast_hourly_url

    async with session.get(
        NWS_POINTS_URL, timeout=aiohttp.ClientTimeout(total=30)
    ) as resp:
        resp.raise_for_status()
        data = await resp.json(content_type=None)

    url = data.get("properties", {}).get("forecastHourly")
    if not isinstance(url, str) or not url:
        raise RuntimeError("NWS points response missing forecastHourly URL")
    _forecast_hourly_url = url
    log.info("Resolved NWS forecastHourly URL for TAMU campus")
    return url


async def _fetch_hourly_periods(session: aiohttp.ClientSession) -> list[dict[str, Any]]:
    global _forecast_hourly_url
    url = await _resolve_forecast_hourly_url(session)
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=30)) as resp:
            resp.raise_for_status()
            data = await resp.json(content_type=None)
    except Exception:
        # Grid URL may have moved; clear cache and retry once via /points.
        _forecast_hourly_url = None
        url = await _resolve_forecast_hourly_url(session)
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=30)) as resp:
            resp.raise_for_status()
            data = await resp.json(content_type=None)

    periods = data.get("properties", {}).get("periods")
    if not isinstance(periods, list):
        return []
    return [p for p in periods if isinstance(p, dict)]


def evaluate_threat(
    periods: list[dict[str, Any]],
    *,
    now: datetime | None = None,
    local_precip: bool | None = None,
    local_onset: datetime | None = None,
    threat_range_miles: float | None = None,
    lookahead_minutes: int | None = None,
) -> dict[str, Any]:
    """Evaluate rain/thunder threat and temp/PoP range in the alert window.

    Returns ``{active, kinds, summary, retrieved_at, temp_high, temp_low,
    pop_max, pop_min, expected_at?, expected_text?}``. Temperatures are
    Fahrenheit when present on NWS hourly periods. When ``local_precip`` is
    provided (IEM HRRR within threat radius at/above the dBZ threshold),
    ``active`` requires that hit — NWS alone cannot raise an alert. If the
    HRRR check fails (``local_precip is None``), ``active`` stays false so
    NWS PoP cannot fan out false alarms. ``local_onset`` is the first HRRR
    valid time with campus precip (used for “expected around…”). Automatic
    alerts only fire when precip is inside ``lookahead_minutes``.
    """
    now = now or datetime.now(timezone.utc)
    range_miles = (
        float(threat_range_miles)
        if isinstance(threat_range_miles, (int, float)) and threat_range_miles > 0
        else float(WEATHER_THREAT_RANGE_MILES)
    )
    lookahead = (
        int(lookahead_minutes)
        if isinstance(lookahead_minutes, (int, float)) and int(lookahead_minutes) > 0
        else int(WEATHER_LOOKAHEAD_MINUTES)
    )
    window_start = now
    window_end = now + timedelta(minutes=lookahead)
    retrieved_at = now.replace(microsecond=0).isoformat()
    window_label = _forecast_window_label(lookahead)

    matched_kinds: set[str] = set()
    summaries: list[str] = []
    temps: list[int] = []
    pops: list[int] = []
    nws_onset: datetime | None = None

    for period in periods:
        start_raw = period.get("startTime")
        if not isinstance(start_raw, str):
            continue
        start = _parse_iso(start_raw)
        if start is None:
            continue
        end = _period_end(start, period)
        if not _overlaps_window(start, end, window_start, window_end):
            continue

        temp = period.get("temperature")
        if isinstance(temp, (int, float)):
            temps.append(int(temp))

        pop_value = _period_pop(period)
        if pop_value is not None:
            pops.append(pop_value)

        kinds = _classify_period(period)
        if not kinds:
            continue
        matched_kinds |= kinds
        short = str(period.get("shortForecast") or "").strip()
        if short and short not in summaries:
            summaries.append(short)
        # Earliest overlapping NWS precip/thunder period (already underway → now).
        onset = start if start > now else now
        if nws_onset is None or onset < nws_onset:
            nws_onset = onset

    if local_precip is True:
        # Local HRRR reflectivity inside the threat radius — require for alerts.
        if matched_kinds:
            kinds_list = sorted(matched_kinds)
        else:
            kinds_list = ["rain"]
        active = True
        summary = "; ".join(summaries) if summaries else (
            f"Precipitation indicated within {range_miles:g} miles "
            f"of campus (HRRR)"
        )
        expected_at = local_onset or nws_onset or now
    elif local_precip is False:
        kinds_list = []
        active = False
        summary = (
            f"No precipitation indicated within {range_miles:g} miles "
            f"of campus in the next {window_label}"
        )
        expected_at = None
    else:
        # HRRR unavailable: keep NWS text for display, but do not alert.
        # Central Texas PoP ≥ 50% is a frequent false alarm without radar.
        kinds_list = []
        active = False
        nws_text = "; ".join(summaries) if summaries else (
            f"no rain or thunder in the next {window_label}"
        )
        summary = f"Campus radar check unavailable; NWS: {nws_text}"
        expected_at = None

    expected_text = (
        _format_precip_expected(expected_at, kinds_list, now=now)
        if active and expected_at is not None
        else None
    )

    out: dict[str, Any] = {
        "active": active,
        "kinds": kinds_list,
        "summary": summary,
        "retrieved_at": retrieved_at,
        "temp_high": max(temps) if temps else None,
        "temp_low": min(temps) if temps else None,
        "pop_max": max(pops) if pops else None,
        "pop_min": min(pops) if pops else None,
        "threat_range_miles": range_miles,
        "lookahead_minutes": lookahead,
    }
    if expected_at is not None and active:
        out["expected_at"] = expected_at.astimezone(timezone.utc).replace(
            microsecond=0
        ).isoformat()
    if expected_text:
        out["expected_text"] = expected_text
    return out


def _format_precip_expected(
    expected_at: datetime | None,
    kinds: list[str],
    *,
    now: datetime | None = None,
) -> str | None:
    """Human-readable when rain/thunder is expected on campus."""
    if expected_at is None:
        return None
    now = now or datetime.now(timezone.utc)
    if expected_at.tzinfo is None:
        expected_at = expected_at.replace(tzinfo=timezone.utc)
    if "thunder" in kinds and "rain" in kinds:
        label = "Rain/thunder"
    elif "thunder" in kinds:
        label = "Thunder"
    elif "rain" in kinds:
        label = "Rain"
    else:
        label = "Precipitation"

    # Within one HRRR step of now → treat as already arriving / underway.
    if (expected_at - now).total_seconds() <= IEM_HRRR_STEP_MINUTES * 60:
        return f"{label} expected now on campus"

    ct = expected_at.astimezone(CENTRAL_TZ)
    hour = ct.hour % 12 or 12
    ampm = "AM" if ct.hour < 12 else "PM"
    return f"{label} expected around {hour}:{ct.minute:02d} {ampm} CT"


def _normalize_flag_key(name: str) -> str | None:
    normalized = " ".join(name.lower().replace("-", " ").split())
    if normalized in FLAG_SAFETY_RULES:
        return normalized
    for key in FLAG_SAFETY_RULES:
        if key in normalized:
            return key
    return None


def _attach_flag_rules(flag: dict[str, str]) -> dict[str, Any]:
    """Copy flag dict and attach safety rules when the flag name is recognized."""
    out: dict[str, Any] = dict(flag)
    key = _normalize_flag_key(str(flag.get("flag") or ""))
    if key is None:
        return out
    rules = FLAG_SAFETY_RULES[key]
    out["flag_key"] = key
    out["rules"] = dict(rules)
    return out


async def fetch_corps_flag(
    session: aiohttp.ClientSession | None = None,
) -> dict[str, Any] | None:
    """Fetch Corps heat-index flag status from corpswx.dsaapps.tamu.edu.

    Returns ``{flag, heat_index, updated, image_url, rules?}`` or ``None`` on failure.
    """

    async def _load(sess: aiohttp.ClientSession) -> str:
        async with sess.get(
            CORPS_WX_URL, timeout=aiohttp.ClientTimeout(total=30)
        ) as resp:
            resp.raise_for_status()
            return await resp.text()

    if session is None:
        async with aiohttp.ClientSession(headers=HTTP_HEADERS) as owned:
            html = await _load(owned)
    else:
        html = await _load(session)

    soup = BeautifulSoup(html, "html.parser")
    h2_texts = [
        p.get_text(" ", strip=True)
        for p in soup.select("p.h2")
        if p.get_text(strip=True)
    ]

    heat_index = h2_texts[0] if h2_texts else ""
    flag = ""
    for text in h2_texts[1:]:
        if "flag" in text.lower():
            flag = text
            break
    if not flag and len(h2_texts) > 1:
        flag = h2_texts[1]

    updated_el = soup.select_one("p.updated")
    updated = ""
    if updated_el is not None:
        updated = updated_el.get_text(" ", strip=True)
        updated = updated.removeprefix("Last Updated:").strip()

    image_url = ""
    img = soup.find("img")
    if img is not None:
        src = img.get("src")
        if isinstance(src, str) and src.strip():
            image_url = urljoin(CORPS_WX_URL, src.strip())

    if not flag and not heat_index:
        return None

    return _attach_flag_rules(
        {
            "flag": flag or "Unknown flag",
            "heat_index": heat_index,
            "updated": updated,
            "image_url": image_url,
        }
    )


def _format_temp_line(
    temp_high: int | None, temp_low: int | None
) -> str | None:
    if temp_high is None and temp_low is None:
        return None
    if temp_high is not None and temp_low is not None:
        if temp_high == temp_low:
            return f"**Temperature:** {temp_low}°F"
        return f"**Temperature:** {temp_low}°F - {temp_high}°F"
    value = temp_high if temp_high is not None else temp_low
    return f"**Temperature:** {value}°F"


def _format_pop_line(
    pop_max: int | None,
    pop_min: int | None = None,
) -> str | None:
    if pop_max is None:
        return None
    if pop_min is not None and pop_min != pop_max:
        return f"**Precipitation chance:** {pop_min}-{pop_max}%"
    return f"**Precipitation chance:** {pop_max}%"


def _format_corps_flag_block(flag: dict[str, Any] | None) -> str | None:
    if not flag:
        return None
    name = str(flag.get("flag") or "").strip()
    if not name:
        return None
    heat = str(flag.get("heat_index") or "").strip()
    updated = str(flag.get("updated") or "").strip()
    header = f"**Corps flag:** {name}"
    if heat:
        header = f"{header} (heat index {heat})"
    if updated:
        header = f"{header} · Updated {updated}"

    rules = flag.get("rules")
    if not isinstance(rules, dict):
        return header

    heat_range = str(rules.get("heat_index_range") or "").strip()
    lines = [header]
    if heat_range:
        lines.append(f"Heat Index range: {heat_range}")
    lines.extend(
        [
            f"Easy Work — {rules.get('easy', '—')}",
            f"Moderate Work — {rules.get('moderate', '—')}",
            f"Hard Work — {rules.get('hard', '—')}",
        ]
    )
    return "\n".join(lines)


def _configured_threat_range_miles() -> float:
    """Admin-tunable detection radius (miles); falls back to config default."""
    try:
        from admin_state import clamp_threat_range_miles, get_polling_settings

        return clamp_threat_range_miles(
            get_polling_settings()["weather_threat_range_miles"]
        )
    except Exception:
        return float(WEATHER_THREAT_RANGE_MILES)


def _configured_lookahead_minutes() -> int:
    """Admin-tunable alert window (minutes); falls back to config default."""
    try:
        from admin_state import clamp_lookahead_minutes, get_polling_settings

        return clamp_lookahead_minutes(
            get_polling_settings()["weather_lookahead_minutes"]
        )
    except Exception:
        return int(WEATHER_LOOKAHEAD_MINUTES)


def _configured_min_dbz() -> int:
    """Admin-tunable minimum reflectivity (dBZ); falls back to config default."""
    try:
        from admin_state import clamp_min_dbz, get_polling_settings

        return clamp_min_dbz(get_polling_settings()["weather_min_dbz"])
    except Exception:
        return int(WEATHER_MIN_DBZ)


async def fetch_weather_threat() -> dict[str, Any]:
    """Live-fetch NWS hourly + local HRRR and evaluate the alert window.

    Alerts require IEM HRRR simulated reflectivity at/above the dBZ
    threshold inside the configured threat radius of campus during the
    admin-tunable lookahead (Actions → Weather). Also best-effort fetches
    Corps heat-index flag status (``flag`` key; may be None).
    """
    range_miles = _configured_threat_range_miles()
    lookahead = _configured_lookahead_minutes()
    min_dbz = _configured_min_dbz()
    async with aiohttp.ClientSession(headers=HTTP_HEADERS) as session:
        periods = await _fetch_hourly_periods(session)
        try:
            flag = await fetch_corps_flag(session)
        except Exception:
            log.exception("Failed to fetch Corps flag status")
            flag = None
        try:
            local_onset = await _campus_hrrr_precip_onset(
                session,
                range_miles=range_miles,
                lookahead_minutes=lookahead,
                min_dbz=min_dbz,
            )
            local_precip: bool | None = local_onset is not None
        except Exception:
            log.exception(
                "Failed to check local HRRR precip; not alerting (NWS-only is too noisy)"
            )
            local_onset = None
            local_precip = None
    result = evaluate_threat(
        periods,
        local_precip=local_precip,
        local_onset=local_onset,
        threat_range_miles=range_miles,
        lookahead_minutes=lookahead,
    )
    result["flag"] = flag
    result["local_precip"] = local_precip
    return result


def _lonlat_to_tile_float(lat: float, lon: float, zoom: int) -> tuple[float, float]:
    lat_rad = math.radians(lat)
    n = 2.0**zoom
    x = (lon + 180.0) / 360.0 * n
    y = (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n
    return x, y


def _miles_to_deg(lat: float, miles: float) -> tuple[float, float]:
    """Return (degrees_latitude, degrees_longitude) for ``miles`` at ``lat``."""
    dlat = miles / 69.172
    cos_lat = math.cos(math.radians(lat))
    # Avoid blow-up near the poles; campus is mid-latitude.
    dlon = miles / (69.172 * max(cos_lat, 0.01))
    return dlat, dlon


def _bbox_tile_window(
    north: float,
    south: float,
    east: float,
    west: float,
    zoom: int,
) -> tuple[float, float, float, float, int, int, int, int]:
    """Return (x0, y0, x1, y1, tx0, ty0, tx1, ty1) for a lat/lon bbox at ``zoom``."""
    # Web Mercator: y grows southward.
    x_west, y_north = _lonlat_to_tile_float(north, west, zoom)
    x_east, y_south = _lonlat_to_tile_float(south, east, zoom)
    x0 = min(x_west, x_east)
    x1 = max(x_west, x_east)
    y0 = min(y_north, y_south)
    y1 = max(y_north, y_south)
    tx0, tx1 = int(math.floor(x0)), int(math.floor(x1))
    ty0, ty1 = int(math.floor(y0)), int(math.floor(y1))
    return x0, y0, x1, y1, tx0, ty0, tx1, ty1


def _crop_stitched(
    canvas: Image.Image,
    *,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    tx0: int,
    ty0: int,
    tile_size: int = 256,
) -> Image.Image:
    left = int((x0 - tx0) * tile_size)
    top = int((y0 - ty0) * tile_size)
    right = int((x1 - tx0) * tile_size)
    bottom = int((y1 - ty0) * tile_size)
    right = max(right, left + 1)
    bottom = max(bottom, top + 1)
    return canvas.crop((left, top, right, bottom))


async def _fetch_png(session: aiohttp.ClientSession, url: str) -> Image.Image:
    async with session.get(
        url,
        headers=_TILE_HEADERS,
        timeout=aiohttp.ClientTimeout(total=30),
    ) as resp:
        resp.raise_for_status()
        data = await resp.read()
    return Image.open(BytesIO(data)).convert("RGBA")


async def _stitch_osm(
    session: aiohttp.ClientSession,
    *,
    tx0: int,
    ty0: int,
    tx1: int,
    ty1: int,
    zoom: int,
    tile_size: int = 256,
) -> Image.Image:
    cols = tx1 - tx0 + 1
    rows = ty1 - ty0 + 1
    canvas = Image.new("RGBA", (tile_size * cols, tile_size * rows))
    coords = [(tx, ty) for ty in range(ty0, ty1 + 1) for tx in range(tx0, tx1 + 1)]

    async def _one(tx: int, ty: int) -> tuple[int, int, Image.Image]:
        osm_url = OSM_TILE_URL.format(z=zoom, x=tx, y=ty)
        tile = await _fetch_png(session, osm_url)
        return tx, ty, tile

    for tx, ty, tile in await asyncio.gather(*(_one(tx, ty) for tx, ty in coords)):
        canvas.paste(tile, ((tx - tx0) * tile_size, (ty - ty0) * tile_size))
    return canvas


def _expand_frames_to_interval(
    frames: list[tuple[int, Image.Image]],
    *,
    interval_seconds: int,
) -> list[tuple[int, Image.Image]]:
    """Insert blended mid-frames so consecutive timestamps are ~``interval_seconds`` apart."""
    if len(frames) < 2 or interval_seconds <= 0:
        return list(frames)

    out: list[tuple[int, Image.Image]] = [frames[0]]
    for (t0, img0), (t1, img1) in zip(frames, frames[1:]):
        gap = t1 - t0
        if gap <= interval_seconds:
            out.append((t1, img1))
            continue
        steps = max(1, round(gap / interval_seconds))
        step = gap / steps
        for i in range(1, steps):
            alpha = i / steps
            mid_t = int(round(t0 + step * i))
            mid = Image.blend(img0.convert("RGBA"), img1.convert("RGBA"), alpha)
            out.append((mid_t, mid))
        out.append((t1, img1))
    return out


def _parse_world_file(text: str) -> tuple[float, float, float, float]:
    """Return ``(ul_x, ul_y, x_res, y_res)`` from an ESRI world file body."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) < 6:
        raise ValueError("world file needs 6 lines")
    x_res = float(lines[0])
    y_res = float(lines[3])
    ul_x = float(lines[4])
    ul_y = float(lines[5])
    return ul_x, ul_y, x_res, y_res


def _hrrr_palette_rgba(img: Image.Image) -> Image.Image:
    """Convert indexed HRRR REFD PNG to RGBA with index 0 transparent."""
    if img.mode != "P":
        return img.convert("RGBA")
    pal = img.getpalette() or []
    rgba_pal: list[tuple[int, int, int, int]] = []
    for i in range(256):
        if i * 3 + 2 >= len(pal) or i == 0:
            rgba_pal.append((0, 0, 0, 0))
            continue
        rgba_pal.append((pal[i * 3], pal[i * 3 + 1], pal[i * 3 + 2], 220))
    src = img.load()
    out = Image.new("RGBA", img.size)
    dst = out.load()
    assert src is not None and dst is not None
    for y in range(img.height):
        for x in range(img.width):
            dst[x, y] = rgba_pal[int(src[x, y])]
    return out


def _crop_hrrr_latlon(
    img: Image.Image,
    *,
    north: float,
    south: float,
    east: float,
    west: float,
    ul_x: float,
    ul_y: float,
    x_res: float,
    y_res: float,
) -> Image.Image:
    """Crop a georeferenced HRRR raster to a lat/lon bbox."""
    c0 = (west - ul_x) / x_res
    c1 = (east - ul_x) / x_res
    r0 = (north - ul_y) / y_res
    r1 = (south - ul_y) / y_res
    left = int(math.floor(min(c0, c1)))
    right = int(math.ceil(max(c0, c1)))
    top = int(math.floor(min(r0, r1)))
    bottom = int(math.ceil(max(r0, r1)))
    left = max(0, left)
    top = max(0, top)
    right = min(img.width, max(right, left + 1))
    bottom = min(img.height, max(bottom, top + 1))
    return img.crop((left, top, right, bottom))


def _hrrr_forecast_minutes(
    *,
    init: datetime,
    now: datetime,
    lookahead_minutes: int,
) -> list[int]:
    """HRRR forecast minutes covering now … now+lookahead (15-min steps)."""
    elapsed = (now - init).total_seconds() / 60.0
    start = int(elapsed // IEM_HRRR_STEP_MINUTES) * IEM_HRRR_STEP_MINUTES
    start = max(0, min(start, IEM_HRRR_MAX_MINUTE))
    end = min(IEM_HRRR_MAX_MINUTE, start + max(lookahead_minutes, IEM_HRRR_STEP_MINUTES))
    minutes = list(range(start, end + 1, IEM_HRRR_STEP_MINUTES))
    if not minutes:
        minutes = [start]
    return minutes


def _haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in miles."""
    radius = 3958.7613
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dlat = p2 - p1
    dlon = math.radians(lon2 - lon1)
    chord = (
        math.sin(dlat / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(dlon / 2) ** 2
    )
    return 2 * radius * math.asin(min(1.0, math.sqrt(chord)))


def _hrrr_index_to_dbz(index: int) -> float | None:
    """Map IEM HRRR REFD / N0Q palette index to dBZ.

    Index 0 is missing. Index 1 is -32 dBZ, then +0.5 dBZ per step
    (https://mesonet.agron.iastate.edu/GIS/rasters.php?rid=2).
    """
    if index <= 0:
        return None
    return -32.0 + (index - 1) * 0.5


def _hrrr_pixel_dbz(img: Image.Image, col: int, row: int) -> float | None:
    """Reflectivity at ``(col, row)``, or None when missing / out of bounds."""
    if col < 0 or row < 0 or col >= img.width or row >= img.height:
        return None
    src = img.load()
    assert src is not None
    if img.mode == "P":
        return _hrrr_index_to_dbz(int(src[col, row]))
    pixel = src[col, row]
    if isinstance(pixel, int):
        return _hrrr_index_to_dbz(pixel)
    # RGB(A) fallback: treat fully transparent / black as missing.
    if isinstance(pixel, tuple) and len(pixel) >= 3:
        r, g, b = int(pixel[0]), int(pixel[1]), int(pixel[2])
        a = int(pixel[3]) if len(pixel) > 3 else 255
        if a <= 10 or (r + g + b) == 0:
            return None
        # Cannot recover dBZ from a already-composited RGB crop.
        return 0.0
    return None


def _hrrr_campus_max_dbz(
    img: Image.Image,
    *,
    lat: float,
    lon: float,
    range_miles: float,
    ul_x: float,
    ul_y: float,
    x_res: float,
    y_res: float,
) -> float | None:
    """Highest dBZ whose pixel center (or the campus pixel) is in range.

    IEM HRRR REFD is ~0.02° (~1.2 mi at College Station), so a sub-mile
    radius still inspects the pixel that contains campus. Neighbor pixels
    are included only when their centers fall inside ``range_miles``.
    """
    if x_res == 0 or y_res == 0:
        return None
    campus_col = int(math.floor((lon - ul_x) / x_res))
    campus_row = int(math.floor((lat - ul_y) / y_res))
    dlat, dlon = _miles_to_deg(lat, range_miles)
    west, east = lon - dlon, lon + dlon
    north, south = lat + dlat, lat - dlat
    c0 = int(math.floor((west - ul_x) / x_res)) - 1
    c1 = int(math.floor((east - ul_x) / x_res)) + 1
    r0 = int(math.floor((north - ul_y) / y_res)) - 1
    r1 = int(math.floor((south - ul_y) / y_res)) + 1
    col_lo, col_hi = min(c0, c1), max(c0, c1)
    row_lo, row_hi = min(r0, r1), max(r0, r1)

    max_dbz: float | None = None
    seen: set[tuple[int, int]] = set()

    def _consider(col: int, row: int, *, require_in_range: bool) -> None:
        nonlocal max_dbz
        key = (col, row)
        if key in seen:
            return
        seen.add(key)
        if require_in_range:
            center_lon = ul_x + (col + 0.5) * x_res
            center_lat = ul_y + (row + 0.5) * y_res
            if _haversine_miles(lat, lon, center_lat, center_lon) > range_miles:
                return
        dbz = _hrrr_pixel_dbz(img, col, row)
        if dbz is None:
            return
        if max_dbz is None or dbz > max_dbz:
            max_dbz = dbz

    # Always sample the pixel that contains campus (sub-pixel radii).
    _consider(campus_col, campus_row, require_in_range=False)
    for row in range(row_lo, row_hi + 1):
        for col in range(col_lo, col_hi + 1):
            _consider(col, row, require_in_range=True)
    return max_dbz


async def _load_hrrr_georef(
    session: aiohttp.ClientSession,
) -> tuple[datetime, float, float, float, float]:
    """Return ``(model_init, ul_x, ul_y, x_res, y_res)`` for the latest HRRR REFD."""
    async with session.get(
        IEM_HRRR_LATEST_META_URL, timeout=aiohttp.ClientTimeout(total=30)
    ) as resp:
        resp.raise_for_status()
        meta = await resp.json(content_type=None)
    init_raw = meta.get("model_init_utc") if isinstance(meta, dict) else None
    init = _parse_iso(str(init_raw or ""))
    if init is None:
        raise RuntimeError("IEM HRRR metadata missing model_init_utc")

    ul_x, ul_y, x_res, y_res = (
        IEM_HRRR_UL_X,
        IEM_HRRR_UL_Y,
        IEM_HRRR_X_RES,
        IEM_HRRR_Y_RES,
    )
    try:
        async with session.get(
            f"{IEM_HRRR_DIR}/refd_0000.wld",
            timeout=aiohttp.ClientTimeout(total=15),
        ) as wld_resp:
            if wld_resp.status == 200:
                ul_x, ul_y, x_res, y_res = _parse_world_file(await wld_resp.text())
    except Exception:
        log.exception("Failed to read IEM HRRR world file; using defaults")
    return init, ul_x, ul_y, x_res, y_res


async def _campus_hrrr_precip_onset(
    session: aiohttp.ClientSession,
    *,
    lat: float = TAMU_LAT,
    lon: float = TAMU_LON,
    range_miles: float = WEATHER_THREAT_RANGE_MILES,
    lookahead_minutes: int = WEATHER_LOOKAHEAD_MINUTES,
    min_dbz: float = WEATHER_MIN_DBZ,
) -> datetime | None:
    """First HRRR valid time with ≥ ``min_dbz`` inside ``range_miles`` of campus.

    Returns ``None`` when no precip is indicated in the lookahead window.
    """
    init, ul_x, ul_y, x_res, y_res = await _load_hrrr_georef(session)
    now = datetime.now(timezone.utc)
    forecast_mins = _hrrr_forecast_minutes(
        init=init,
        now=now,
        lookahead_minutes=lookahead_minutes,
    )

    for fmin in forecast_mins:
        url = f"{IEM_HRRR_DIR}/refd_{fmin:04d}.png"
        try:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=60)) as resp:
                resp.raise_for_status()
                data = await resp.read()
        except Exception:
            log.exception("Failed HRRR precip check for refd_%04d", fmin)
            continue
        raster = Image.open(BytesIO(data))
        max_dbz = _hrrr_campus_max_dbz(
            raster,
            lat=lat,
            lon=lon,
            range_miles=range_miles,
            ul_x=ul_x,
            ul_y=ul_y,
            x_res=x_res,
            y_res=y_res,
        )
        if max_dbz is not None and max_dbz >= min_dbz:
            valid_at = init + timedelta(minutes=fmin)
            log.info(
                "HRRR precip within %.1f mi of campus at F%04d (%s) "
                "max=%.1f dBZ (threshold %.0f)",
                range_miles,
                fmin,
                valid_at.isoformat(),
                max_dbz,
                min_dbz,
            )
            return valid_at
    return None


def _timestamp_font(size: int = 16) -> ImageFont.ImageFont:
    for name in (
        "segoeui.ttf",
        "arial.ttf",
        "Arial.ttf",
        "DejaVuSans.ttf",
        "LiberationSans-Regular.ttf",
    ):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _format_ct_clock(unix_time: int) -> str:
    when = datetime.fromtimestamp(unix_time, tz=timezone.utc).astimezone(CENTRAL_TZ)
    hour = when.hour % 12 or 12
    ampm = "AM" if when.hour < 12 else "PM"
    return f"{hour}:{when.minute:02d} {ampm} CT"


def _draw_frame_timestamp(
    img: Image.Image,
    unix_time: int,
    *,
    progress: float = 0.0,
) -> Image.Image:
    """Overlay a CT clock with a progress bar beside it (bottom-left).

    ``progress`` is 0..1 across the GIF time range. Text is rasterized onto a
    tight mask first so padding is measured from real glyph ink, not font metrics.
    """
    out = img.convert("RGBA")
    label = _format_ct_clock(unix_time)
    font = _timestamp_font(18)

    # Rasterize label alone, then crop to true ink bounds for reliable padding.
    probe = Image.new("RGBA", (280, 80), (0, 0, 0, 0))
    ImageDraw.Draw(probe).text((16, 16), label, font=font, fill=(255, 255, 255, 255))
    ink = probe.getbbox()
    if ink is None:
        return out
    label_img = probe.crop(ink)
    text_w, text_h = label_img.size

    pad_x = 16
    pad_y = 14
    gap = 12
    bar_h = 8
    bar_w = max(110, text_w + 20)
    tick_extra = 3

    content_h = max(text_h, bar_h + tick_extra * 2)
    box_w = pad_x + text_w + gap + bar_w + pad_x
    box_h = pad_y + content_h + pad_y

    margin = 10
    box_x0 = margin
    box_y0 = out.height - box_h - margin

    overlay = Image.new("RGBA", (box_w, box_h), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    odraw.rounded_rectangle(
        (0, 0, box_w - 1, box_h - 1),
        radius=8,
        fill=(0, 0, 0, 200),
    )

    text_x = pad_x
    text_y = pad_y + (content_h - text_h) // 2
    overlay.alpha_composite(label_img, (text_x, text_y))

    frac = min(1.0, max(0.0, progress))
    bar_x0 = pad_x + text_w + gap
    bar_y0 = pad_y + (content_h - bar_h) // 2
    bar_x1 = bar_x0 + bar_w
    bar_y1 = bar_y0 + bar_h

    odraw.rounded_rectangle(
        (bar_x0, bar_y0, bar_x1, bar_y1),
        radius=3,
        fill=(255, 255, 255, 50),
    )
    for q in (0.25, 0.5, 0.75):
        qx = bar_x0 + int(round(bar_w * q))
        odraw.line(
            (qx, bar_y0 + 1, qx, bar_y1 - 1),
            fill=(255, 255, 255, 90),
            width=1,
        )

    fill_w = int(round(bar_w * frac))
    if fill_w >= bar_w:
        odraw.rounded_rectangle(
            (bar_x0, bar_y0, bar_x1, bar_y1),
            radius=3,
            fill=(*_AGGIE_MAROON_RGB, 255),
        )
    elif fill_w > 0:
        odraw.rectangle(
            (bar_x0, bar_y0, bar_x0 + fill_w, bar_y1),
            fill=(*_AGGIE_MAROON_RGB, 255),
        )

    tick_x = min(max(bar_x0 + fill_w - 1, bar_x0), bar_x1 - 2)
    odraw.rectangle(
        (tick_x, bar_y0 - tick_extra, tick_x + 2, bar_y1 + tick_extra),
        fill=(255, 255, 255, 255),
    )

    out.alpha_composite(overlay, (box_x0, box_y0))
    return out


def _sample_frame_indices(count: int, max_samples: int = 8) -> list[int]:
    if count <= 0:
        return []
    if count <= max_samples:
        return list(range(count))
    return sorted(
        {
            int(round(i * (count - 1) / (max_samples - 1)))
            for i in range(max_samples)
        }
    )


def _quantize_gif_frames(frames: list[Image.Image]) -> list[Image.Image]:
    """Map every frame to one shared palette so UI colors stay stable.

    Per-frame adaptive quantization (Pillow's default when saving RGB GIFs) makes
    the maroon progress bar and OSM airport icons shift color as radar changes.
    """
    if not frames:
        return frames

    tw = th = 96
    sample_idxs = _sample_frame_indices(len(frames), max_samples=8)
    reserved_h = 16
    canvas = Image.new("RGB", (tw * len(sample_idxs), th + reserved_h), (0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    # Reserve Aggie maroon + greyscale so the timestamp bar and airport icons
    # are not remapped toward nearby radar reds/pinks each frame.
    ui_colors = [
        _AGGIE_MAROON_RGB,
        (255, 255, 255),
        (0, 0, 0),
        (32, 32, 32),
        (64, 64, 64),
        (96, 96, 96),
        (128, 128, 128),
        (160, 160, 160),
        (192, 192, 192),
        (220, 220, 220),
    ]
    band = max(1, canvas.width // len(ui_colors))
    for i, color in enumerate(ui_colors):
        draw.rectangle(
            (i * band, 0, min(canvas.width, (i + 1) * band) - 1, reserved_h - 1),
            fill=color,
        )

    for col, idx in enumerate(sample_idxs):
        thumb = frames[idx].convert("RGB").resize((tw, th), Image.Resampling.BOX)
        canvas.paste(thumb, (col * tw, reserved_h))

    palette = canvas.quantize(
        colors=256,
        method=Image.Quantize.MEDIANCUT,
        dither=Image.Dither.NONE,
    )
    return [
        frame.convert("RGB").quantize(palette=palette, dither=Image.Dither.NONE)
        for frame in frames
    ]


def _compose_radar_on_osm(
    osm_crop: Image.Image,
    radar_crop: Image.Image,
    *,
    out_size: int,
) -> Image.Image:
    radar_aligned = radar_crop.resize(osm_crop.size, Image.Resampling.LANCZOS)
    combined = Image.alpha_composite(osm_crop.convert("RGBA"), radar_aligned)
    return combined.resize((out_size, out_size), Image.Resampling.LANCZOS)


async def fetch_radar_map_gif(
    *,
    lat: float = TAMU_LAT,
    lon: float = TAMU_LON,
    range_miles: float = WEATHER_MAP_RANGE_MILES,
) -> bytes:
    """Build an animated GIF of campus radar for the next ~3 hours with CT timestamps.

    Uses Iowa State IEM NCEP HRRR simulated reflectivity forecast rasters (free,
    no API key). Frames start at the forecast minute valid “now” and step through
    the GIF lookahead window (detection/alerts use the admin-tunable threat window).
    Native HRRR steps are 15 minutes; mid-frames are blended to the configured GIF
    interval. OSM is fetched once and composited under each radar crop.
    """
    tile_size = 256
    dlat, dlon = _miles_to_deg(lat, range_miles)
    north, south = lat + dlat, lat - dlat
    east, west = lon + dlon, lon - dlon

    base_zoom = WEATHER_MAP_BASE_ZOOM
    out_size = WEATHER_MAP_OUTPUT_SIZE
    interval_seconds = WEATHER_MAP_GIF_INTERVAL_MINUTES * 60

    bx0, by0, bx1, by1, btx0, bty0, btx1, bty1 = _bbox_tile_window(
        north, south, east, west, base_zoom
    )

    async with aiohttp.ClientSession(headers=HTTP_HEADERS) as session:
        async with session.get(
            IEM_HRRR_LATEST_META_URL, timeout=aiohttp.ClientTimeout(total=30)
        ) as resp:
            resp.raise_for_status()
            meta = await resp.json(content_type=None)

        init_raw = meta.get("model_init_utc") if isinstance(meta, dict) else None
        init = _parse_iso(str(init_raw or ""))
        if init is None:
            raise RuntimeError("IEM HRRR metadata missing model_init_utc")

        ul_x, ul_y, x_res, y_res = (
            IEM_HRRR_UL_X,
            IEM_HRRR_UL_Y,
            IEM_HRRR_X_RES,
            IEM_HRRR_Y_RES,
        )
        try:
            async with session.get(
                f"{IEM_HRRR_DIR}/refd_0000.wld",
                timeout=aiohttp.ClientTimeout(total=15),
            ) as wld_resp:
                if wld_resp.status == 200:
                    ul_x, ul_y, x_res, y_res = _parse_world_file(await wld_resp.text())
        except Exception:
            log.exception("Failed to read IEM HRRR world file; using defaults")

        now = datetime.now(timezone.utc)
        forecast_mins = _hrrr_forecast_minutes(
            init=init,
            now=now,
            lookahead_minutes=WEATHER_MAP_GIF_LOOKAHEAD_MINUTES,
        )
        log.info(
            "IEM HRRR GIF init=%s minutes=%s..%s",
            init.isoformat(),
            forecast_mins[0],
            forecast_mins[-1],
        )

        osm_canvas = await _stitch_osm(
            session,
            tx0=btx0,
            ty0=bty0,
            tx1=btx1,
            ty1=bty1,
            zoom=base_zoom,
            tile_size=tile_size,
        )
        osm_crop = _crop_stitched(
            osm_canvas, x0=bx0, y0=by0, x1=bx1, y1=by1, tx0=btx0, ty0=bty0
        )

        async def _fetch_forecast_crop(fmin: int) -> tuple[int, Image.Image]:
            url = f"{IEM_HRRR_DIR}/refd_{fmin:04d}.png"
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=60)) as resp:
                resp.raise_for_status()
                data = await resp.read()
            raster = Image.open(BytesIO(data))
            cropped = _crop_hrrr_latlon(
                raster,
                north=north,
                south=south,
                east=east,
                west=west,
                ul_x=ul_x,
                ul_y=ul_y,
                x_res=x_res,
                y_res=y_res,
            )
            radar_rgba = _hrrr_palette_rgba(cropped)
            valid = init + timedelta(minutes=fmin)
            unix_time = int(valid.timestamp())
            return unix_time, radar_rgba

        native: list[tuple[int, Image.Image]] = []
        for fmin in forecast_mins:
            try:
                native.append(await _fetch_forecast_crop(fmin))
            except Exception:
                log.exception("Failed to fetch IEM HRRR refd_%04d", fmin)

    if not native:
        raise RuntimeError("No IEM HRRR forecast frames available for radar GIF")

    timed_radar = _expand_frames_to_interval(native, interval_seconds=interval_seconds)
    # Pillow compose/quantize/GIF encode is CPU-heavy; keep the discord.py event
    # loop free so slash commands can still ack within Discord's 3s window.
    payload = await asyncio.to_thread(
        _encode_radar_gif_bytes,
        osm_crop,
        timed_radar,
        out_size,
        WEATHER_MAP_GIF_FRAME_MS,
    )
    try:
        from admin_state import save_radar_cache

        save_radar_cache(payload)
    except Exception:
        log.exception("Failed to cache radar GIF for admin dashboard")
    return payload


def _encode_radar_gif_bytes(
    osm_crop: Image.Image,
    timed_radar: list[tuple[int, Image.Image]],
    out_size: int,
    frame_ms: int,
) -> bytes:
    """Compose OSM+radar frames and encode a GIF (run via ``asyncio.to_thread``)."""
    timed = [
        (
            unix_time,
            _compose_radar_on_osm(osm_crop, radar_crop, out_size=out_size),
        )
        for unix_time, radar_crop in timed_radar
    ]
    t0 = timed[0][0]
    t1 = timed[-1][0]
    span = max(1, t1 - t0)
    gif_frames = [
        _draw_frame_timestamp(
            img,
            unix_time,
            progress=(unix_time - t0) / span,
        ).convert("RGB")
        for unix_time, img in timed
    ]
    # Hold first/last frames briefly so the loop is easier to read.
    gif_frames = [gif_frames[0], *gif_frames, gif_frames[-1], gif_frames[-1]]
    # One shared palette keeps the maroon bar and OSM icons from shifting.
    gif_frames = _quantize_gif_frames(gif_frames)

    buf = BytesIO()
    gif_frames[0].save(
        buf,
        format="GIF",
        save_all=True,
        append_images=gif_frames[1:],
        duration=frame_ms,
        loop=0,
        optimize=False,
        disposal=2,
    )
    return buf.getvalue()


def _parse_retrieved_at(value: str | None) -> datetime | None:
    if not value:
        return None
    return _parse_iso(value)


def _forecast_window_label(minutes: int | None = None) -> str:
    from admin_state import format_lookahead_minutes

    mins = (
        int(minutes)
        if isinstance(minutes, (int, float)) and int(minutes) > 0
        else _configured_lookahead_minutes()
    )
    return format_lookahead_minutes(mins)


def build_weather_embed(
    summary: str,
    *,
    heading: str | None = None,
    retrieved_at: str | datetime | None = None,
    image_url: str | None = None,
    flag: dict[str, Any] | None = None,
    temp_high: int | None = None,
    temp_low: int | None = None,
    pop_max: int | None = None,
    pop_min: int | None = None,
    expected_text: str | None = None,
) -> discord.Embed:
    window = _forecast_window_label()
    if heading is None:
        heading = f"Weather Alert — Texas A&M · Next {window}"
    description = f"**Forecast for the next {window}**\n{summary}"
    if expected_text:
        description = f"{description}\n**{expected_text}**"
    pop_line = _format_pop_line(pop_max, pop_min)
    if pop_line:
        description = f"{description}\n{pop_line}"
    temp_line = _format_temp_line(temp_high, temp_low)
    if temp_line:
        description = f"{description}\n{temp_line}"
    flag_block = _format_corps_flag_block(flag)
    if flag_block:
        description = f"{description}\n\n{flag_block}"

    embed = widen_embed(
        discord.Embed(
            title=heading,
            description=description,
            color=AGGIE_MAROON,
        )
    )
    if image_url:
        embed.set_image(url=image_url)
    if isinstance(retrieved_at, datetime):
        when = retrieved_at
    else:
        when = _parse_retrieved_at(retrieved_at)
    if when is not None:
        embed.timestamp = when
        embed.set_footer(text="Retrieved · Radar: IEM HRRR · Flag: Corps WX")
    elif image_url:
        embed.set_footer(text="Radar: IEM HRRR · Flag: Corps WX")
    return embed


def build_weather_show_embed(
    *,
    threat: dict[str, Any],
    image_attachment: str = "attachment://radar.gif",
    include_map_image: bool = True,
) -> discord.Embed:
    window = _forecast_window_label()
    miles = threat.get("threat_range_miles")
    if not isinstance(miles, (int, float)):
        miles = WEATHER_THREAT_RANGE_MILES

    if threat.get("active"):
        kinds = list(threat.get("kinds") or [])
        kind_text = ", ".join(kinds) if kinds else "precipitation"
        threat_line = (
            f"**Threat (within {miles:g} mi):** active ({kind_text})\n"
            f"{threat.get('summary', '')}"
        )
    else:
        threat_line = (
            f"**Threat (within {miles:g} mi):** none — "
            f"{threat.get('summary', f'No rain or thunder expected in the next {window}')}"
        )

    expected_text = threat.get("expected_text")
    if not isinstance(expected_text, str) or not expected_text.strip():
        expected_text = None
    else:
        expected_text = expected_text.strip()

    pop_line = _format_pop_line(
        threat.get("pop_max") if isinstance(threat.get("pop_max"), int) else None,
        threat.get("pop_min") if isinstance(threat.get("pop_min"), int) else None,
    )
    temp_line = _format_temp_line(
        threat.get("temp_high") if isinstance(threat.get("temp_high"), int) else None,
        threat.get("temp_low") if isinstance(threat.get("temp_low"), int) else None,
    )
    flag_block = _format_corps_flag_block(threat.get("flag"))

    parts = [
        f"**Forecast for the next {window}**",
        threat_line,
    ]
    if expected_text:
        parts.append(f"**{expected_text}**")
    if pop_line:
        parts.append(pop_line)
    if temp_line:
        parts.append(temp_line)
    if flag_block:
        parts.append(flag_block)

    embed = widen_embed(
        discord.Embed(
            title=f"Weather near Texas A&M · Next {window}",
            description="\n\n".join(parts),
            color=AGGIE_MAROON,
        )
    )
    if include_map_image:
        embed.set_image(url=image_attachment)
    when = _parse_retrieved_at(threat.get("retrieved_at"))
    if when is not None:
        embed.timestamp = when
    embed.set_footer(text="Retrieved · Map: OSM + IEM HRRR · Flag: Corps WX")
    return embed
