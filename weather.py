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
    NWS_POINTS_URL,
    OSM_TILE_URL,
    RAINVIEWER_MAPS_URL,
    TAMU_LAT,
    TAMU_LON,
    WEATHER_LOOKAHEAD_MINUTES,
    WEATHER_MAP_BASE_ZOOM,
    WEATHER_MAP_GIF_FRAME_MS,
    WEATHER_MAP_GIF_INTERVAL_MINUTES,
    WEATHER_MAP_OUTPUT_SIZE,
    WEATHER_MAP_RADAR_ZOOM,
    WEATHER_MAP_RANGE_MILES,
    WEATHER_POP_THRESHOLD,
    log,
)
from embeds import widen_embed

_forecast_hourly_url: str | None = None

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

_TILE_HEADERS = {
    "User-Agent": HTTP_HEADERS["User-Agent"],
    "Accept": "image/png,image/*;q=0.8,*/*;q=0.5",
}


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

    pop = period.get("probabilityOfPrecipitation")
    pop_value: int | None = None
    if isinstance(pop, dict) and pop.get("value") is not None:
        try:
            pop_value = int(pop["value"])
        except (TypeError, ValueError):
            pop_value = None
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
    periods: list[dict[str, Any]], *, now: datetime | None = None
) -> dict[str, Any]:
    """Evaluate rain/thunder threat and temp range in the next N hours.

    Returns ``{active, kinds, summary, retrieved_at, temp_high, temp_low}``.
    Temperatures are Fahrenheit when present on NWS hourly periods.
    """
    now = now or datetime.now(timezone.utc)
    window_start = now
    window_end = now + timedelta(minutes=WEATHER_LOOKAHEAD_MINUTES)
    retrieved_at = now.replace(microsecond=0).isoformat()
    hours = WEATHER_LOOKAHEAD_MINUTES // 60
    window_label = f"{hours} hour" if hours == 1 else f"{hours} hours"

    matched_kinds: set[str] = set()
    summaries: list[str] = []
    temps: list[int] = []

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

        kinds = _classify_period(period)
        if not kinds:
            continue
        matched_kinds |= kinds
        short = str(period.get("shortForecast") or "").strip()
        if short and short not in summaries:
            summaries.append(short)

    kinds_list = sorted(matched_kinds)
    summary = "; ".join(summaries) if summaries else (
        "Precipitation likely"
        if kinds_list
        else f"No rain or thunder expected in the next {window_label}"
    )
    return {
        "active": bool(kinds_list),
        "kinds": kinds_list,
        "summary": summary,
        "retrieved_at": retrieved_at,
        "temp_high": max(temps) if temps else None,
        "temp_low": min(temps) if temps else None,
    }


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
    temp_high: int | None, temp_low: int | None, *, hours: int | None = None
) -> str | None:
    if temp_high is None and temp_low is None:
        return None
    span = hours if hours is not None else WEATHER_LOOKAHEAD_MINUTES // 60
    label = f"Next {span} hour" if span == 1 else f"Next {span} hours"
    if temp_high is not None and temp_low is not None:
        if temp_high == temp_low:
            return f"**{label}:** {temp_high}°F"
        return f"**{label}:** high {temp_high}°F · low {temp_low}°F"
    value = temp_high if temp_high is not None else temp_low
    return f"**{label}:** {value}°F"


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


async def fetch_weather_threat() -> dict[str, Any]:
    """Live-fetch NWS hourly forecast and evaluate the next-2-hour threat window.

    Also best-effort fetches Corps heat-index flag status (``flag`` key; may be None).
    """
    async with aiohttp.ClientSession(headers=HTTP_HEADERS) as session:
        periods = await _fetch_hourly_periods(session)
        try:
            flag = await fetch_corps_flag(session)
        except Exception:
            log.exception("Failed to fetch Corps flag status")
            flag = None
    result = evaluate_threat(periods)
    result["flag"] = flag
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
    async with session.get(url, timeout=aiohttp.ClientTimeout(total=30)) as resp:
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


async def _stitch_radar(
    session: aiohttp.ClientSession,
    *,
    host: str,
    path: str,
    tx0: int,
    ty0: int,
    tx1: int,
    ty1: int,
    zoom: int,
    tile_size: int = 256,
) -> Image.Image:
    cols = tx1 - tx0 + 1
    rows = ty1 - ty0 + 1
    canvas = Image.new("RGBA", (tile_size * cols, tile_size * rows), (0, 0, 0, 0))
    coords = [(tx, ty) for ty in range(ty0, ty1 + 1) for tx in range(tx0, tx1 + 1)]

    async def _one(tx: int, ty: int) -> tuple[int, int, Image.Image | None]:
        radar_url = f"{host}{path}/{tile_size}/{zoom}/{tx}/{ty}/2/1_1.png"
        try:
            tile = await _fetch_png(session, radar_url)
        except Exception:
            log.exception(
                "Radar tile failed for %s/%s/%s; leaving transparent", zoom, tx, ty
            )
            return tx, ty, None
        return tx, ty, tile

    for tx, ty, tile in await asyncio.gather(*(_one(tx, ty) for tx, ty in coords)):
        if tile is None:
            continue
        canvas.paste(tile, ((tx - tx0) * tile_size, (ty - ty0) * tile_size), tile)
    return canvas


def _rainviewer_frames(meta: dict[str, Any]) -> tuple[str, list[tuple[int, str]]]:
    """Return ``(host, [(unix_time, path), ...])`` past then nowcast, deduped by time."""
    host = str(meta.get("host") or "").rstrip("/")
    if not host:
        raise RuntimeError("RainViewer response missing host")

    radar = meta.get("radar") if isinstance(meta.get("radar"), dict) else {}
    frames: list[tuple[int, str]] = []
    seen: set[int] = set()
    for key in ("past", "nowcast"):
        entries = radar.get(key)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            try:
                t = int(entry["time"])
            except (KeyError, TypeError, ValueError):
                continue
            path = str(entry.get("path") or "")
            if not path or t in seen:
                continue
            seen.add(t)
            frames.append((t, path))

    if not frames:
        raise RuntimeError("RainViewer response missing radar frames")
    frames.sort(key=lambda item: item[0])
    return host, frames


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
            fill=(0x70, 0x10, 0x10, 255),
        )
    elif fill_w > 0:
        odraw.rectangle(
            (bar_x0, bar_y0, bar_x0 + fill_w, bar_y1),
            fill=(0x70, 0x10, 0x10, 255),
        )

    tick_x = min(max(bar_x0 + fill_w - 1, bar_x0), bar_x1 - 2)
    odraw.rectangle(
        (tick_x, bar_y0 - tick_extra, tick_x + 2, bar_y1 + tick_extra),
        fill=(255, 255, 255, 255),
    )

    out.alpha_composite(overlay, (box_x0, box_y0))
    return out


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
    """Build an animated GIF of campus radar (~2h, 5-min steps) with CT timestamps.

    Uses RainViewer past frames (and nowcast when the API provides them). Native
    frames are usually 10 minutes apart; mid-frames are alpha-blended to hit the
    5-minute cadence. OSM is fetched once; radar tiles are fetched per frame.
    """
    tile_size = 256
    dlat, dlon = _miles_to_deg(lat, range_miles)
    north, south = lat + dlat, lat - dlat
    east, west = lon + dlon, lon - dlon

    base_zoom = WEATHER_MAP_BASE_ZOOM
    radar_zoom = WEATHER_MAP_RADAR_ZOOM
    out_size = WEATHER_MAP_OUTPUT_SIZE
    interval_seconds = WEATHER_MAP_GIF_INTERVAL_MINUTES * 60

    bx0, by0, bx1, by1, btx0, bty0, btx1, bty1 = _bbox_tile_window(
        north, south, east, west, base_zoom
    )
    rx0, ry0, rx1, ry1, rtx0, rty0, rtx1, rty1 = _bbox_tile_window(
        north, south, east, west, radar_zoom
    )

    async with aiohttp.ClientSession(headers=HTTP_HEADERS) as meta_session:
        async with meta_session.get(
            RAINVIEWER_MAPS_URL, timeout=aiohttp.ClientTimeout(total=30)
        ) as resp:
            resp.raise_for_status()
            meta = await resp.json(content_type=None)

    host, frame_meta = _rainviewer_frames(meta)

    async with aiohttp.ClientSession(headers=_TILE_HEADERS) as session:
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

        async def _radar_frame(path: str) -> Image.Image:
            radar_canvas = await _stitch_radar(
                session,
                host=host,
                path=path,
                tx0=rtx0,
                ty0=rty0,
                tx1=rtx1,
                ty1=rty1,
                zoom=radar_zoom,
                tile_size=tile_size,
            )
            radar_crop = _crop_stitched(
                radar_canvas, x0=rx0, y0=ry0, x1=rx1, y1=ry1, tx0=rtx0, ty0=rty0
            )
            return _compose_radar_on_osm(osm_crop, radar_crop, out_size=out_size)

        # Sequential frames share one session; tiles within a frame are parallel.
        composed: list[tuple[int, Image.Image]] = []
        for unix_time, path in frame_meta:
            composed.append((unix_time, await _radar_frame(path)))

    timed = _expand_frames_to_interval(composed, interval_seconds=interval_seconds)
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

    buf = BytesIO()
    gif_frames[0].save(
        buf,
        format="GIF",
        save_all=True,
        append_images=gif_frames[1:],
        duration=WEATHER_MAP_GIF_FRAME_MS,
        loop=0,
        optimize=True,
        disposal=2,
    )
    return buf.getvalue()

def _parse_retrieved_at(value: str | None) -> datetime | None:
    if not value:
        return None
    return _parse_iso(value)


def build_weather_embed(
    kinds: list[str],
    summary: str,
    *,
    heading: str = "Weather Alert — Texas A&M Campus",
    retrieved_at: str | datetime | None = None,
    image_url: str | None = None,
    flag: dict[str, Any] | None = None,
    temp_high: int | None = None,
    temp_low: int | None = None,
) -> discord.Embed:
    kind_labels = []
    if "thunder" in kinds:
        kind_labels.append("thunder")
    if "rain" in kinds:
        kind_labels.append("rain")
    kinds_text = " and ".join(kind_labels) if kind_labels else "precipitation"
    hours = WEATHER_LOOKAHEAD_MINUTES // 60
    window_label = f"{hours} hour" if hours == 1 else f"{hours} hours"

    description = (
        f"**{kinds_text.capitalize()}** expected within about **{window_label}** "
        f"at Texas A&M main campus.\n\n"
        f"NWS: {summary}"
    )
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
        embed.set_footer(text="Retrieved · Radar: RainViewer · Flag: Corps WX")
    elif image_url:
        embed.set_footer(text="Radar: RainViewer · Flag: Corps WX")
    return embed


def build_weather_show_embed(
    *,
    threat: dict[str, Any],
    image_attachment: str = "attachment://radar.gif",
    include_map_image: bool = True,
) -> discord.Embed:
    hours = WEATHER_LOOKAHEAD_MINUTES // 60
    window_label = f"{hours} hour" if hours == 1 else f"{hours} hours"

    if threat.get("active"):
        kinds = list(threat.get("kinds") or [])
        kind_text = ", ".join(kinds) if kinds else "precipitation"
        threat_line = (
            f"**Threat (next {window_label}):** active ({kind_text})\n"
            f"NWS: {threat.get('summary', '')}"
        )
    else:
        threat_line = (
            f"**Threat (next {window_label}):** none — "
            f"{threat.get('summary', f'No rain or thunder expected in the next {window_label}')}"
        )

    temp_line = _format_temp_line(
        threat.get("temp_high") if isinstance(threat.get("temp_high"), int) else None,
        threat.get("temp_low") if isinstance(threat.get("temp_low"), int) else None,
    )
    flag_block = _format_corps_flag_block(threat.get("flag"))

    parts = [threat_line]
    if temp_line:
        parts.append(temp_line)
    if flag_block:
        parts.append(flag_block)

    embed = widen_embed(
        discord.Embed(
            title="Weather near Texas A&M",
            description="\n\n".join(parts),
            color=AGGIE_MAROON,
        )
    )
    if include_map_image:
        embed.set_image(url=image_attachment)
    when = _parse_retrieved_at(threat.get("retrieved_at"))
    if when is not None:
        embed.timestamp = when
    embed.set_footer(text="Retrieved · Map: OSM + RainViewer · Flag: Corps WX")
    return embed
