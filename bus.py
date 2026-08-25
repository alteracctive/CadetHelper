"""Aggie Spirit (Ride Systems) client: routes, stops, maps, and next departure ETAs."""

from __future__ import annotations

import asyncio
import base64
import json
import math
import re
import ssl
from dataclasses import dataclass
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

import aiohttp
import discord
from PIL import Image, ImageDraw, ImageFont

from config import (
    AGGIE_MAROON,
    AGGIE_SPIRIT_BASE,
    BUS_MAP_MAX_TILES,
    BUS_MAP_OUTPUT_SIZE,
    CENTRAL_TZ,
    HTTP_HEADERS,
    OSM_TILE_HEADERS,
    OSM_TILE_URL,
    log,
)

_ROUTE_LINE_RGBA = (220, 20, 20, 230)
_STOP_DOT_RGB = (
    (AGGIE_MAROON >> 16) & 0xFF,
    (AGGIE_MAROON >> 8) & 0xFF,
    AGGIE_MAROON & 0xFF,
)
_STOP_DOT_RADIUS = 5
_ROUTE_LINE_WIDTH = 5
from embeds import widen_embed
import storage

_TOKEN_RE = re.compile(
    r'RouteMap\.init\(\s*routeMapOptions\s*,\s*\w+\s*,\s*"([^"]+)"'
)
_COOKIE_NAME = ".MyRide.RequestVerificationToken"
# Ride Systems omits the InCommon intermediate; OpenSSL cannot complete the chain
# without it (Windows often can because the OS store already has the intermediate).
_INCOMMON_INTERMEDIATE = (
    Path(__file__).resolve().parent / "certs" / "InCommonRSAOVSSLCA3.pem"
)
_SSL_CONTEXT: ssl.SSLContext | None = None


@dataclass(frozen=True)
class BusRoute:
    key: str
    short_name: str
    name: str
    directions: tuple[tuple[str, str, str], ...]  # key, name, destination


@dataclass(frozen=True)
class BusStop:
    code: str
    name: str


@dataclass(frozen=True)
class BusVehicle:
    key: str
    name: str
    lat: float
    lon: float
    heading: float | None
    direction_key: str
    is_ghost: bool


@dataclass(frozen=True)
class BusDeparture:
    estimated_utc: datetime | None
    scheduled_utc: datetime | None
    is_off_route: bool

    @property
    def when_utc(self) -> datetime | None:
        return self.estimated_utc or self.scheduled_utc


class AggieSpiritClient:
    """Session-scoped Ride Systems client (CSRF cookie + decoded RouteMap token)."""

    def __init__(self) -> None:
        self._cookie: str | None = None
        self._token: str | None = None

    async def _ensure_auth(self, session: aiohttp.ClientSession) -> None:
        if self._cookie and self._token:
            return
        async with session.get(f"{AGGIE_SPIRIT_BASE}/RouteMap") as resp:
            resp.raise_for_status()
            html = await resp.text()
            set_cookies = resp.headers.getall("Set-Cookie", [])

        cookie_val: str | None = None
        for raw in set_cookies:
            if raw.startswith(f"{_COOKIE_NAME}="):
                cookie_val = raw.split("=", 1)[1].split(";", 1)[0]
                break
        if not cookie_val:
            # Fallback: cookie jar may have absorbed it under some aiohttp versions
            for cookie in session.cookie_jar:
                if cookie.key == _COOKIE_NAME:
                    cookie_val = cookie.value
                    break
        match = _TOKEN_RE.search(html)
        if not cookie_val or not match:
            raise RuntimeError("Aggie Spirit CSRF cookie/token missing from RouteMap")
        self._cookie = cookie_val
        self._token = base64.b64decode(match.group(1)).decode("utf-8")

    def _auth_headers(self) -> dict[str, str]:
        assert self._cookie and self._token
        return {
            "RequestVerificationToken": self._token,
            "X-Requested-With": "XMLHttpRequest",
            "Referer": f"{AGGIE_SPIRIT_BASE}/RouteMap",
            "Origin": AGGIE_SPIRIT_BASE,
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "Cookie": f"{_COOKIE_NAME}={self._cookie}",
        }

    async def _post_form(
        self,
        session: aiohttp.ClientSession,
        path: str,
        body: str,
    ) -> Any:
        await self._ensure_auth(session)
        url = f"{AGGIE_SPIRIT_BASE}{path}"
        data = body.encode("utf-8")

        async def once() -> tuple[int, str]:
            headers = self._auth_headers()
            headers["Content-Length"] = str(len(data))
            async with session.post(url, data=data, headers=headers) as resp:
                return resp.status, await resp.text()

        status, text = await once()
        if status >= 400:
            # One retry with fresh CSRF on auth/server errors
            self._cookie = None
            self._token = None
            await self._ensure_auth(session)
            status, text = await once()
        if status >= 400:
            raise RuntimeError(f"Aggie Spirit POST {path} failed ({status})")
        if not text.strip():
            return {}
        return json.loads(text)


def _ssl_context() -> ssl.SSLContext:
    """Default trust store plus the InCommon intermediate TAMU does not send."""
    global _SSL_CONTEXT
    if _SSL_CONTEXT is None:
        ctx = ssl.create_default_context()
        if _INCOMMON_INTERMEDIATE.is_file():
            ctx.load_verify_locations(cafile=str(_INCOMMON_INTERMEDIATE))
        _SSL_CONTEXT = ctx
    return _SSL_CONTEXT


def _make_session() -> aiohttp.ClientSession:
    return aiohttp.ClientSession(
        headers={"User-Agent": HTTP_HEADERS["User-Agent"]},
        cookie_jar=aiohttp.CookieJar(unsafe=True),
        connector=aiohttp.TCPConnector(ssl=_ssl_context()),
    )


def _parse_utc(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_routes(payload: dict[str, Any]) -> list[BusRoute]:
    routes: list[BusRoute] = []
    for raw in payload.get("routes") or []:
        if not isinstance(raw, dict):
            continue
        key = str(raw.get("key") or "")
        if not key:
            continue
        directions: list[tuple[str, str, str]] = []
        for entry in raw.get("directionList") or []:
            if not isinstance(entry, dict):
                continue
            direction = entry.get("direction") or {}
            if not isinstance(direction, dict):
                continue
            dkey = str(direction.get("key") or "")
            if not dkey:
                continue
            directions.append(
                (
                    dkey,
                    str(direction.get("name") or "Direction"),
                    str(entry.get("destination") or ""),
                )
            )
        routes.append(
            BusRoute(
                key=key,
                short_name=str(raw.get("shortName") or ""),
                name=str(raw.get("name") or "Route"),
                directions=tuple(directions),
            )
        )
    routes.sort(key=lambda r: (r.short_name, r.name))
    return routes


def _stops_for_direction(
    payload: list[Any] | dict[str, Any],
    *,
    route_key: str,
    direction_key: str,
) -> list[BusStop]:
    patterns = _parse_pattern_directions(payload, route_key=route_key)
    direction = patterns.get(direction_key) or {}
    stops_raw = direction.get("stops") or []
    return [
        BusStop(code=str(s.get("code") or ""), name=str(s.get("name") or ""))
        for s in stops_raw
        if isinstance(s, dict) and s.get("code")
    ]


def _parse_pattern_directions(
    payload: list[Any] | dict[str, Any],
    *,
    route_key: str,
) -> dict[str, dict[str, Any]]:
    """Build ``{direction_key: {stops, path}}`` from GetPatternPaths JSON."""
    entries = payload if isinstance(payload, list) else [payload]
    out: dict[str, dict[str, Any]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if entry.get("routeKey") and str(entry.get("routeKey")) != route_key:
            continue
        for path in entry.get("patternPaths") or []:
            if not isinstance(path, dict):
                continue
            direction_key = str(path.get("directionKey") or "")
            if not direction_key:
                continue
            bucket = out.setdefault(
                direction_key,
                {"stops": [], "path": []},
            )
            seen_stops: set[str] = {
                str(s.get("code"))
                for s in bucket["stops"]
                if isinstance(s, dict) and s.get("code")
            }
            for point in path.get("patternPoints") or []:
                if not isinstance(point, dict):
                    continue
                try:
                    lat = float(point.get("latitude"))
                    lon = float(point.get("longitude"))
                except (TypeError, ValueError):
                    continue
                bucket["path"].append([lat, lon])
                stop = point.get("stop")
                if not isinstance(stop, dict):
                    continue
                code = str(stop.get("stopCode") or "")
                if not code or code in seen_stops:
                    continue
                seen_stops.add(code)
                bucket["stops"].append(
                    {
                        "code": code,
                        "name": str(stop.get("name") or code),
                        "lat": lat,
                        "lon": lon,
                    }
                )
    return out


def _lonlat_to_tile_float(lat: float, lon: float, zoom: int) -> tuple[float, float]:
    lat_rad = math.radians(lat)
    n = 2.0**zoom
    x = (lon + 180.0) / 360.0 * n
    y = (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n
    return x, y


def _pad_bbox(
    lats: list[float],
    lons: list[float],
    *,
    pad_frac: float = 0.12,
) -> tuple[float, float, float, float]:
    north = max(lats)
    south = min(lats)
    east = max(lons)
    west = min(lons)
    dlat = max((north - south) * pad_frac, 0.002)
    dlon = max((east - west) * pad_frac, 0.002)
    return north + dlat, south - dlat, east + dlon, west - dlon


def _choose_zoom(
    north: float,
    south: float,
    east: float,
    west: float,
    *,
    max_tiles: int = BUS_MAP_MAX_TILES,
) -> int:
    for zoom in range(16, 9, -1):
        x0, y0 = _lonlat_to_tile_float(north, west, zoom)
        x1, y1 = _lonlat_to_tile_float(south, east, zoom)
        cols = abs(int(math.floor(max(x0, x1))) - int(math.floor(min(x0, x1)))) + 1
        rows = abs(int(math.floor(max(y0, y1))) - int(math.floor(min(y0, y1)))) + 1
        if cols * rows <= max_tiles:
            return zoom
    return 10


async def _stitch_osm_bbox(
    session: aiohttp.ClientSession,
    *,
    north: float,
    south: float,
    east: float,
    west: float,
    zoom: int,
    tile_size: int = 256,
) -> tuple[Image.Image, float, float, float, float, int, int]:
    """Return ``(cropped_rgba, x0, y0, x1, y1, tx0, ty0)`` tile-space crop."""
    x_w, y_n = _lonlat_to_tile_float(north, west, zoom)
    x_e, y_s = _lonlat_to_tile_float(south, east, zoom)
    x0, x1 = min(x_w, x_e), max(x_w, x_e)
    y0, y1 = min(y_n, y_s), max(y_n, y_s)
    tx0, tx1 = int(math.floor(x0)), int(math.floor(x1))
    ty0, ty1 = int(math.floor(y0)), int(math.floor(y1))
    cols = tx1 - tx0 + 1
    rows = ty1 - ty0 + 1
    canvas = Image.new("RGBA", (tile_size * cols, tile_size * rows))

    async def _one(tx: int, ty: int) -> tuple[int, int, Image.Image]:
        url = OSM_TILE_URL.format(z=zoom, x=tx, y=ty)
        async with session.get(
            url,
            headers=OSM_TILE_HEADERS,
            timeout=aiohttp.ClientTimeout(total=30),
        ) as resp:
            resp.raise_for_status()
            data = await resp.read()
        return tx, ty, Image.open(BytesIO(data)).convert("RGBA")

    tiles = [
        (tx, ty)
        for ty in range(ty0, ty1 + 1)
        for tx in range(tx0, tx1 + 1)
    ]
    for tx, ty, tile in await asyncio.gather(*(_one(tx, ty) for tx, ty in tiles)):
        canvas.paste(tile, ((tx - tx0) * tile_size, (ty - ty0) * tile_size))

    left = int((x0 - tx0) * tile_size)
    top = int((y0 - ty0) * tile_size)
    right = int((x1 - tx0) * tile_size)
    bottom = int((y1 - ty0) * tile_size)
    cropped = canvas.crop((left, top, max(right, left + 1), max(bottom, top + 1)))
    return cropped, x0, y0, x1, y1, tx0, ty0


def _rgba_from_hex(color: str | None, default: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    if not color:
        return default
    text = color.strip().lstrip("#")
    if len(text) == 6:
        try:
            r = int(text[0:2], 16)
            g = int(text[2:4], 16)
            b = int(text[4:6], 16)
            return (r, g, b, 230)
        except ValueError:
            return default
    return default


def _map_label_font(size: int) -> ImageFont.ImageFont:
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


def _point_segment_distance(
    px: float,
    py: float,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
) -> float:
    dx = x2 - x1
    dy = y2 - y1
    if dx == 0 and dy == 0:
        return math.hypot(px - x1, py - y1)
    t = ((px - x1) * dx + (py - y1) * dy) / (dx * dx + dy * dy)
    t = max(0.0, min(1.0, t))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _segment_intersects_rect(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    rect: tuple[int, int, int, int],
) -> bool:
    left, top, right, bottom = rect
    if left <= x1 <= right and top <= y1 <= bottom:
        return True
    if left <= x2 <= right and top <= y2 <= bottom:
        return True

    def _cross(ax: float, ay: float, bx: float, by: float, cx: float, cy: float) -> float:
        return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)

    def _hits(px1: float, py1: float, px2: float, py2: float) -> bool:
        d1 = _cross(x1, y1, x2, y2, px1, py1)
        d2 = _cross(x1, y1, x2, y2, px2, py2)
        d3 = _cross(px1, py1, px2, py2, x1, y1)
        d4 = _cross(px1, py1, px2, py2, x2, y2)
        if ((d1 > 0 and d2 < 0) or (d1 < 0 and d2 > 0)) and (
            (d3 > 0 and d4 < 0) or (d3 < 0 and d4 > 0)
        ):
            return True
        return False

    return (
        _hits(left, top, right, top)
        or _hits(right, top, right, bottom)
        or _hits(right, bottom, left, bottom)
        or _hits(left, bottom, left, top)
    )


def _rect_segment_distance(
    rect: tuple[int, int, int, int],
    x1: float,
    y1: float,
    x2: float,
    y2: float,
) -> float:
    if _segment_intersects_rect(x1, y1, x2, y2, rect):
        return 0.0
    left, top, right, bottom = rect
    corners = (
        (left, top),
        (right, top),
        (left, bottom),
        (right, bottom),
    )
    best = min(_point_segment_distance(cx, cy, x1, y1, x2, y2) for cx, cy in corners)
    # Distance from segment endpoints to the rect.
    for px, py in ((x1, y1), (x2, y2)):
        dx = max(left - px, 0.0, px - right)
        dy = max(top - py, 0.0, py - bottom)
        best = min(best, math.hypot(dx, dy))
    return best


def _min_distance_to_polyline(
    rect: tuple[int, int, int, int],
    poly: list[tuple[int, int]],
) -> float:
    if len(poly) < 2:
        return float("inf")
    best = float("inf")
    for i in range(len(poly) - 1):
        x1, y1 = poly[i]
        x2, y2 = poly[i + 1]
        best = min(best, _rect_segment_distance(rect, x1, y1, x2, y2))
        if best == 0.0:
            return 0.0
    return best


def _rects_overlap(
    a: tuple[int, int, int, int],
    b: tuple[int, int, int, int],
    *,
    pad: int = 0,
) -> bool:
    return not (
        a[2] + pad < b[0]
        or b[2] + pad < a[0]
        or a[3] + pad < b[1]
        or b[3] + pad < a[1]
    )


def _label_hits_stop_dot(
    rect: tuple[int, int, int, int],
    sx: int,
    sy: int,
    *,
    radius: int,
) -> bool:
    left, top, right, bottom = rect
    dx = max(left - sx, 0, sx - right)
    dy = max(top - sy, 0, sy - bottom)
    return math.hypot(dx, dy) < radius


def _label_rect_for_offset(
    sx: int,
    sy: int,
    tw: int,
    th: int,
    ox: int,
    oy: int,
    clearance: int,
) -> tuple[int, int, int, int]:
    if ox > 0:
        left = sx + clearance
    elif ox < 0:
        left = sx - clearance - tw
    else:
        left = sx - tw // 2
    if oy > 0:
        top = sy + clearance
    elif oy < 0:
        top = sy - clearance - th
    else:
        top = sy - th // 2
    return left, top, left + tw, top + th


def _local_route_normal(
    sx: float,
    sy: float,
    poly: list[tuple[int, int]],
) -> tuple[float, float]:
    """Unit normal to the route near ``(sx, sy)``; falls back to (1, 0)."""
    if len(poly) < 2:
        return 1.0, 0.0
    best_i = 0
    best_d = float("inf")
    for i in range(len(poly) - 1):
        x1, y1 = poly[i]
        x2, y2 = poly[i + 1]
        d = _point_segment_distance(sx, sy, x1, y1, x2, y2)
        if d < best_d:
            best_d = d
            best_i = i
    x1, y1 = poly[best_i]
    x2, y2 = poly[best_i + 1]
    tx, ty = float(x2 - x1), float(y2 - y1)
    length = math.hypot(tx, ty)
    if length < 1e-6:
        return 1.0, 0.0
    # Perpendicular (left normal).
    return -ty / length, tx / length


def _closest_point_on_rect(
    rect: tuple[int, int, int, int],
    px: float,
    py: float,
) -> tuple[float, float]:
    left, top, right, bottom = rect
    return (
        min(max(px, float(left)), float(right)),
        min(max(py, float(top)), float(bottom)),
    )


def _leader_endpoints(
    *,
    sx: int,
    sy: int,
    rect: tuple[int, int, int, int],
    dot_radius: int,
) -> tuple[tuple[float, float], tuple[float, float]] | None:
    """Stop-edge → label-edge endpoints for a leader line."""
    ax, ay = _closest_point_on_rect(rect, float(sx), float(sy))
    dx, dy = ax - sx, ay - sy
    dist = math.hypot(dx, dy)
    if dist < dot_radius + 2:
        return None
    ex = sx + dx / dist * (dot_radius + 1)
    ey = sy + dy / dist * (dot_radius + 1)
    return (ex, ey), (ax, ay)


def _leader_clear_of_route(
    *,
    sx: int,
    sy: int,
    rect: tuple[int, int, int, int],
    poly: list[tuple[int, int]],
    line_clearance: float,
    dot_radius: int,
) -> bool:
    """True when the stop→label leader stays off the route (except at the stop)."""
    ends = _leader_endpoints(sx=sx, sy=sy, rect=rect, dot_radius=dot_radius)
    if ends is None:
        return False
    (ex, ey), (ax, ay) = ends
    leader_len = math.hypot(ax - ex, ay - ey)
    if leader_len < line_clearance + 2:
        return False
    # Only skip the first pixel or two at the stop tip.
    ignore_r = float(dot_radius) + 1.5
    samples = 16
    checked = 0
    for i in range(samples + 1):
        t = i / samples
        px = ex + (ax - ex) * t
        py = ey + (ay - ey) * t
        if math.hypot(px - sx, py - sy) <= ignore_r:
            continue
        checked += 1
        best = float("inf")
        for j in range(len(poly) - 1):
            x1, y1 = poly[j]
            x2, y2 = poly[j + 1]
            best = min(best, _point_segment_distance(px, py, x1, y1, x2, y2))
            if best < line_clearance:
                return False
    # Require a meaningful portion of the leader to have been validated.
    return checked >= max(4, samples // 3)


def _place_stop_labels(
    *,
    draw: ImageDraw.ImageDraw,
    stops_px: list[tuple[int, int, str]],
    poly: list[tuple[int, int]],
    width: int,
    height: int,
    font: ImageFont.ImageFont,
    line_clearance: float,
    dot_radius: int,
    dot_clearance: int,
) -> None:
    """Draw stop-code badges + maroon leaders that avoid the route line."""
    base_dirs = (
        (1, 0),
        (-1, 0),
        (0, -1),
        (0, 1),
        (1, -1),
        (-1, -1),
        (1, 1),
        (-1, 1),
    )
    clearances = tuple(
        max(dot_clearance + 2, dot_clearance + step)
        for step in (0, 3, 6, 10, 16, 24, 34, 46, 60, 78)
    )
    margin = 2
    pad_x, pad_y = 2, 1
    placed: list[tuple[int, int, int, int]] = []
    keepout = dot_radius + 2
    leader_color = _STOP_DOT_RGB + (255,)

    for sx, sy, code in stops_px:
        if not code:
            continue
        bbox = draw.textbbox((0, 0), code, font=font)
        tw = max(1, bbox[2] - bbox[0] + pad_x * 2)
        th = max(1, bbox[3] - bbox[1] + pad_y * 2)

        nx, ny = _local_route_normal(sx, sy, poly)
        preferred = (
            (int(round(nx)), int(round(ny))),
            (int(round(-nx)), int(round(-ny))),
        )
        directions: list[tuple[int, int]] = []
        for d in (*preferred, *base_dirs):
            ox, oy = d
            if ox == 0 and oy == 0:
                continue
            ox = 0 if ox == 0 else (1 if ox > 0 else -1)
            oy = 0 if oy == 0 else (1 if oy > 0 else -1)
            if (ox, oy) not in directions:
                directions.append((ox, oy))

        best_hard: tuple[int, int, int, int] | None = None
        best_hard_score = -1e18
        best_soft: tuple[int, int, int, int] | None = None
        best_soft_score = -1e18

        for clearance in clearances:
            for ox, oy in directions:
                rect = _label_rect_for_offset(sx, sy, tw, th, ox, oy, clearance)
                left, top, right, bottom = rect
                if left < margin or top < margin or right >= width - margin or bottom >= height - margin:
                    continue
                if any(
                    _label_hits_stop_dot(rect, ox_, oy_, radius=keepout)
                    for ox_, oy_, _ in stops_px
                ):
                    continue
                route_dist = _min_distance_to_polyline(rect, poly)
                if route_dist < line_clearance:
                    continue
                if not _leader_clear_of_route(
                    sx=sx,
                    sy=sy,
                    rect=rect,
                    poly=poly,
                    line_clearance=line_clearance,
                    dot_radius=dot_radius,
                ):
                    continue
                overlaps = any(_rects_overlap(rect, other, pad=1) for other in placed)
                # Prefer closer labels that still clear the route / leaders.
                score = route_dist * 1.2 - clearance * 0.55
                if score > best_soft_score:
                    best_soft_score = score
                    best_soft = rect
                if not overlaps and score > best_hard_score:
                    best_hard_score = score
                    best_hard = rect
            if best_hard is not None:
                break

        chosen = best_hard or best_soft
        if chosen is None:
            for dist in range(dot_clearance + 2, max(width, height), 3):
                for sign in (1, -1):
                    cx = int(round(sx + sign * nx * dist - tw / 2))
                    cy = int(round(sy + sign * ny * dist - th / 2))
                    rect = (cx, cy, cx + tw, cy + th)
                    if (
                        rect[0] < margin
                        or rect[1] < margin
                        or rect[2] >= width - margin
                        or rect[3] >= height - margin
                    ):
                        continue
                    if any(
                        _label_hits_stop_dot(rect, ox_, oy_, radius=keepout)
                        for ox_, oy_, _ in stops_px
                    ):
                        continue
                    if _min_distance_to_polyline(rect, poly) < line_clearance:
                        continue
                    if not _leader_clear_of_route(
                        sx=sx,
                        sy=sy,
                        rect=rect,
                        poly=poly,
                        line_clearance=line_clearance,
                        dot_radius=dot_radius,
                    ):
                        continue
                    chosen = rect
                    break
                if chosen is not None:
                    break
        if chosen is None:
            left = min(
                max(sx + dot_clearance + 2, margin),
                max(margin, width - margin - tw),
            )
            top = min(max(sy - th // 2, margin), max(margin, height - margin - th))
            chosen = (left, top, left + tw, top + th)

        ends = _leader_endpoints(sx=sx, sy=sy, rect=chosen, dot_radius=dot_radius)
        if ends is not None and _leader_clear_of_route(
            sx=sx,
            sy=sy,
            rect=chosen,
            poly=poly,
            line_clearance=max(2.0, line_clearance * 0.75),
            dot_radius=dot_radius,
        ):
            (ex, ey), (ax, ay) = ends
            draw.line([(ex, ey), (ax, ay)], fill=leader_color, width=2)

        left, top, _right, _bottom = chosen
        draw.rectangle(chosen, fill=(255, 255, 255, 255))
        text_x = left + pad_x - bbox[0]
        text_y = top + pad_y - bbox[1]
        draw.text((text_x, text_y), code, fill=(0, 0, 0, 255), font=font)
        placed.append(chosen)


def _polyline_length(poly: list[tuple[int, int]]) -> float:
    total = 0.0
    for i in range(len(poly) - 1):
        x1, y1 = poly[i]
        x2, y2 = poly[i + 1]
        total += math.hypot(x2 - x1, y2 - y1)
    return total


def _point_along_polyline(
    poly: list[tuple[int, int]],
    distance: float,
) -> tuple[float, float, float, float] | None:
    """Return ``(x, y, tx, ty)`` unit tangent at ``distance`` along ``poly``."""
    if len(poly) < 2 or distance < 0:
        return None
    remaining = distance
    for i in range(len(poly) - 1):
        x1, y1 = poly[i]
        x2, y2 = poly[i + 1]
        seg = math.hypot(x2 - x1, y2 - y1)
        if seg < 1e-6:
            continue
        if remaining <= seg:
            t = remaining / seg
            tx, ty = (x2 - x1) / seg, (y2 - y1) / seg
            return x1 + t * (x2 - x1), y1 + t * (y2 - y1), tx, ty
        remaining -= seg
    # Snap to end of last non-empty segment.
    for i in range(len(poly) - 2, -1, -1):
        x1, y1 = poly[i]
        x2, y2 = poly[i + 1]
        seg = math.hypot(x2 - x1, y2 - y1)
        if seg >= 1e-6:
            return float(x2), float(y2), (x2 - x1) / seg, (y2 - y1) / seg
    return None


def _draw_route_arrows(
    draw: ImageDraw.ImageDraw,
    poly: list[tuple[int, int]],
    *,
    fill: tuple[int, int, int, int],
    outline: tuple[int, int, int, int],
    spacing: float,
    arrow_len: float,
    arrow_width: float,
    avoid_points: list[tuple[int, int]] | None = None,
    avoid_radius: float = 0.0,
) -> None:
    """Draw white arrowheads with a route-colored outline along ``poly``."""
    if len(poly) < 2 or spacing <= 0:
        return
    total = _polyline_length(poly)
    if total < spacing * 0.75:
        distances = [total * 0.55]
    else:
        start = min(spacing * 0.45, total * 0.18)
        distances = []
        d = start
        while d < total - spacing * 0.2:
            distances.append(d)
            d += spacing

    half_w = arrow_width / 2.0
    avoid = avoid_points or []
    outline_grow = 1.4
    for dist in distances:
        hit = _point_along_polyline(poly, dist)
        if hit is None:
            continue
        x, y, tx, ty = hit
        if any(math.hypot(x - ax, y - ay) < avoid_radius for ax, ay in avoid):
            continue
        tip_x = x + tx * (arrow_len * 0.6)
        tip_y = y + ty * (arrow_len * 0.6)
        back_x = x - tx * (arrow_len * 0.4)
        back_y = y - ty * (arrow_len * 0.4)
        px, py = -ty, tx
        left = (back_x + px * half_w, back_y + py * half_w)
        right = (back_x - px * half_w, back_y - py * half_w)
        under = [
            (
                x + tx * (arrow_len * 0.6 + outline_grow),
                y + ty * (arrow_len * 0.6 + outline_grow),
            ),
            (
                back_x - tx * outline_grow + px * (half_w + outline_grow),
                back_y - ty * outline_grow + py * (half_w + outline_grow),
            ),
            (
                back_x - tx * outline_grow - px * (half_w + outline_grow),
                back_y - ty * outline_grow - py * (half_w + outline_grow),
            ),
        ]
        draw.polygon(under, fill=outline)
        draw.polygon([(tip_x, tip_y), left, right], fill=fill)


async def render_route_map_png(
    *,
    path: list[list[float]],
    stops: list[dict[str, Any]],
    line_color: str | None = None,
    size: int = BUS_MAP_OUTPUT_SIZE,
) -> tuple[bytes, dict[str, Any]] | None:
    """Render an OSM basemap + red route polyline + maroon stop dots + codes.

    Returns ``(png_bytes, projection_meta)`` or ``None``.
    """
    coords: list[tuple[float, float]] = []
    for pt in path:
        if not isinstance(pt, (list, tuple)) or len(pt) < 2:
            continue
        try:
            coords.append((float(pt[0]), float(pt[1])))
        except (TypeError, ValueError):
            continue
    if len(coords) < 2:
        for stop in stops:
            if not isinstance(stop, dict):
                continue
            try:
                coords.append((float(stop["lat"]), float(stop["lon"])))
            except (KeyError, TypeError, ValueError):
                continue
    if len(coords) < 2:
        return None

    lats = [c[0] for c in coords]
    lons = [c[1] for c in coords]
    north, south, east, west = _pad_bbox(lats, lons)
    zoom = _choose_zoom(north, south, east, west)
    headers = {"User-Agent": HTTP_HEADERS["User-Agent"]}
    async with aiohttp.ClientSession(headers=headers) as session:
        base, x0, y0, x1, y1, _tx0, _ty0 = await _stitch_osm_bbox(
            session,
            north=north,
            south=south,
            east=east,
            west=west,
            zoom=zoom,
        )

    width, height = base.size
    if width < 2 or height < 2:
        return None

    # Fit inside ``size``×``size`` while preserving aspect ratio (no stretch).
    scale = min(size / width, size / height)
    out_w = max(1, int(round(width * scale)))
    out_h = max(1, int(round(height * scale)))
    out = base.resize((out_w, out_h), Image.Resampling.LANCZOS).convert("RGBA")

    def to_px(lat: float, lon: float) -> tuple[int, int]:
        x, y = _lonlat_to_tile_float(lat, lon, zoom)
        px = (x - x0) / max(x1 - x0, 1e-9) * out_w
        py = (y - y0) / max(y1 - y0, 1e-9) * out_h
        return int(round(px)), int(round(py))

    draw = ImageDraw.Draw(out)
    stroke = _rgba_from_hex(line_color, _ROUTE_LINE_RGBA)
    line_w = max(3, int(round(_ROUTE_LINE_WIDTH * scale)))
    poly = [to_px(lat, lon) for lat, lon in coords]

    stops_px: list[tuple[int, int, str]] = []
    dot_r = max(3, int(round(_STOP_DOT_RADIUS * scale)))
    for stop in stops:
        if not isinstance(stop, dict):
            continue
        try:
            sx, sy = to_px(float(stop["lat"]), float(stop["lon"]))
        except (KeyError, TypeError, ValueError):
            continue
        code = str(stop.get("code") or "").strip()
        stops_px.append((sx, sy, code))

    if len(poly) >= 2:
        draw.line(poly, fill=stroke, width=line_w, joint="curve")
        arrow_len = max(4.0, line_w * 1.15)
        arrow_width = max(4.5, line_w * 1.7)
        spacing = max(60.0, min(out_w, out_h) * 0.14)
        route_rgb = stroke[:3] + (255,)
        _draw_route_arrows(
            draw,
            poly,
            fill=(255, 255, 255, 255),
            outline=route_rgb,
            spacing=spacing,
            arrow_len=arrow_len,
            arrow_width=arrow_width,
            avoid_points=[(sx, sy) for sx, sy, _ in stops_px],
            avoid_radius=dot_r + arrow_len + 2,
        )

    for sx, sy, _code in stops_px:
        draw.ellipse(
            (sx - dot_r, sy - dot_r, sx + dot_r, sy + dot_r),
            fill=(255, 255, 255, 255),
        )
        draw.ellipse(
            (sx - dot_r + 1, sy - dot_r + 1, sx + dot_r - 1, sy + dot_r - 1),
            fill=_STOP_DOT_RGB + (255,),
        )

    font = _map_label_font(11)
    line_clearance = line_w / 2 + 3.0
    _place_stop_labels(
        draw=draw,
        stops_px=stops_px,
        poly=poly,
        width=out_w,
        height=out_h,
        font=font,
        line_clearance=line_clearance,
        dot_radius=dot_r,
        dot_clearance=dot_r + 4,
    )

    buf = BytesIO()
    out.convert("RGB").save(buf, format="PNG", optimize=True)
    meta = {
        "zoom": zoom,
        "x0": x0,
        "y0": y0,
        "x1": x1,
        "y1": y1,
        "out_w": out_w,
        "out_h": out_h,
    }
    return buf.getvalue(), meta


async def fetch_pattern_paths(route_key: str) -> dict[str, dict[str, Any]]:
    """Live-fetch GetPatternPaths and return direction → stops/path dict."""
    client = AggieSpiritClient()
    body = urlencode({"routeKeys[]": route_key})
    async with _make_session() as session:
        data = await client._post_form(session, "/RouteMap/GetPatternPaths/", body)
    directions = _parse_pattern_directions(data, route_key=route_key)
    log.info(
        "Fetched patterns for route %s (%s direction(s))",
        route_key[:8],
        len(directions),
    )
    return directions


async def get_route_patterns(route_key: str) -> dict[str, dict[str, Any]]:
    """Return pattern directions for a route, using the weekly cache when present."""
    cached = storage.get_bus_pattern_cache(route_key)
    if cached is not None:
        directions = cached.get("directions") or {}
        if isinstance(directions, dict) and directions:
            log.info(
                "Using cached Aggie Spirit stops/path for route %s (%s direction(s))",
                route_key[:8],
                len(directions),
            )
            return directions

    directions = await fetch_pattern_paths(route_key)
    week_key = storage.bus_routes_week_key()
    storage.set_bus_pattern_cache(route_key, directions, week_key=week_key)
    return directions


async def get_stops_and_map(
    route_key: str,
    direction_key: str,
    *,
    line_color: str | None = None,
) -> tuple[list[BusStop], bytes | None]:
    """Stops + route-map PNG for a direction (weekly cache for both)."""
    directions = await get_route_patterns(route_key)
    direction = directions.get(direction_key) or {}
    stops_raw = direction.get("stops") or []
    stops = [
        BusStop(
            code=str(s.get("code") or ""),
            name=str(s.get("name") or s.get("code") or ""),
        )
        for s in stops_raw
        if isinstance(s, dict) and s.get("code")
    ]

    map_bytes = storage.get_bus_map_png(route_key, direction_key)
    meta = storage.get_bus_map_meta(route_key, direction_key)
    if map_bytes is None or meta is None:
        try:
            rendered = await render_route_map_png(
                path=list(direction.get("path") or []),
                stops=[s for s in stops_raw if isinstance(s, dict)],
                line_color=line_color,
            )
        except Exception:
            log.exception(
                "Failed to render bus map for route %s direction %s",
                route_key[:8],
                direction_key[:8],
            )
            rendered = None
        if rendered:
            map_bytes, meta = rendered
            storage.set_bus_map_png(
                route_key, direction_key, map_bytes, meta=meta
            )
            log.info(
                "Cached bus map for route %s direction %s (%s bytes)",
                route_key[:8],
                direction_key[:8],
                len(map_bytes),
            )
    return stops, map_bytes


def _parse_vehicles(payload: Any, *, route_key: str) -> list[BusVehicle]:
    out: list[BusVehicle] = []
    rows = payload if isinstance(payload, list) else []
    for block in rows:
        if not isinstance(block, dict):
            continue
        if str(block.get("routeKey") or "") and str(block.get("routeKey")) != route_key:
            # Still accept if routeKey missing; filter when present.
            pass
        for group in block.get("vehiclesByDirections") or []:
            if not isinstance(group, dict):
                continue
            direction_key = str(group.get("directionKey") or "")
            for raw in group.get("vehicles") or []:
                if not isinstance(raw, dict):
                    continue
                loc = raw.get("location")
                if not isinstance(loc, dict):
                    continue
                try:
                    lat = float(loc["latitude"])
                    lon = float(loc["longitude"])
                except (KeyError, TypeError, ValueError):
                    continue
                heading_raw = loc.get("heading")
                try:
                    heading = float(heading_raw) if heading_raw is not None else None
                except (TypeError, ValueError):
                    heading = None
                key = str(raw.get("key") or "")
                if not key:
                    continue
                out.append(
                    BusVehicle(
                        key=key,
                        name=str(raw.get("name") or key[:8]),
                        lat=lat,
                        lon=lon,
                        heading=heading,
                        direction_key=str(raw.get("directionKey") or direction_key),
                        is_ghost=bool(raw.get("isGhost")),
                    )
                )
    return out


async def fetch_vehicles(route_key: str) -> list[BusVehicle]:
    """Live-fetch GetVehicles for one route."""
    client = AggieSpiritClient()
    body = urlencode({"routeKeys[]": route_key})
    async with _make_session() as session:
        data = await client._post_form(session, "/RouteMap/GetVehicles/", body)
    vehicles = _parse_vehicles(data, route_key=route_key)
    log.info(
        "Fetched %s live vehicle(s) for route %s",
        len(vehicles),
        route_key[:8],
    )
    return vehicles


def _draw_bus_marker(
    draw: ImageDraw.ImageDraw,
    cx: int,
    cy: int,
    *,
    radius: int = 9,
    heading: float | None = None,
) -> None:
    """White circle + blue outline with a small bus glyph and heading arrow."""
    blue = (30, 100, 210, 255)
    draw.ellipse(
        (cx - radius, cy - radius, cx + radius, cy + radius),
        fill=(255, 255, 255, 255),
        outline=blue,
        width=2,
    )
    # Bus body
    left, top, right, bottom = cx - 5, cy - 3, cx + 5, cy + 3
    draw.rounded_rectangle(
        (left, top, right, bottom),
        radius=1,
        fill=blue,
    )
    # Windshield strip
    draw.rectangle((left + 1, top + 1, cx - 1, top + 2), fill=(220, 235, 255, 255))
    # Wheels
    draw.ellipse((left + 1, bottom - 1, left + 3, bottom + 1), fill=(40, 40, 40, 255))
    draw.ellipse((right - 3, bottom - 1, right - 1, bottom + 1), fill=(40, 40, 40, 255))

    if heading is None:
        return
    # GPS heading: degrees clockwise from north → screen vector (y down).
    rad = math.radians(heading % 360.0)
    ux = math.sin(rad)
    uy = -math.cos(rad)
    tip = (cx + ux * (radius + 7), cy + uy * (radius + 7))
    base_x = cx + ux * (radius - 0.5)
    base_y = cy + uy * (radius - 0.5)
    px, py = -uy, ux
    half = 5.5
    left_pt = (base_x + px * half, base_y + py * half)
    right_pt = (base_x - px * half, base_y - py * half)
    # White underlay so the arrow reads on the red route line.
    grow = 1.6
    under = [
        (cx + ux * (radius + 7 + grow), cy + uy * (radius + 7 + grow)),
        (
            base_x - ux * grow + px * (half + grow),
            base_y - uy * grow + py * (half + grow),
        ),
        (
            base_x - ux * grow - px * (half + grow),
            base_y - uy * grow - py * (half + grow),
        ),
    ]
    draw.polygon(under, fill=(255, 255, 255, 255))
    draw.polygon([tip, left_pt, right_pt], fill=blue)


def overlay_vehicles_on_map(
    map_bytes: bytes,
    meta: dict[str, Any],
    vehicles: list[BusVehicle],
) -> bytes | None:
    """Draw live bus markers onto an existing route-map PNG using saved projection."""
    try:
        zoom = int(meta["zoom"])
        x0 = float(meta["x0"])
        y0 = float(meta["y0"])
        x1 = float(meta["x1"])
        y1 = float(meta["y1"])
        out_w = int(meta["out_w"])
        out_h = int(meta["out_h"])
    except (KeyError, TypeError, ValueError):
        return None

    try:
        img = Image.open(BytesIO(map_bytes)).convert("RGBA")
    except Exception:
        return None
    if img.size != (out_w, out_h):
        # Projection no longer matches the PNG.
        return None

    draw = ImageDraw.Draw(img)

    def to_px(lat: float, lon: float) -> tuple[int, int]:
        x, y = _lonlat_to_tile_float(lat, lon, zoom)
        px = (x - x0) / max(x1 - x0, 1e-9) * out_w
        py = (y - y0) / max(y1 - y0, 1e-9) * out_h
        return int(round(px)), int(round(py))

    for vehicle in vehicles:
        if vehicle.is_ghost:
            continue
        sx, sy = to_px(vehicle.lat, vehicle.lon)
        if sx < -12 or sy < -12 or sx > out_w + 12 or sy > out_h + 12:
            continue
        _draw_bus_marker(draw, sx, sy, heading=vehicle.heading)

    buf = BytesIO()
    img.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()


async def get_live_route_map(
    route_key: str,
    direction_key: str,
    *,
    line_color: str | None = None,
) -> tuple[bytes | None, list[BusVehicle]]:
    """Static route map (cached) with live vehicles for ``direction_key`` overlaid."""
    _stops, map_bytes = await get_stops_and_map(
        route_key, direction_key, line_color=line_color
    )
    meta = storage.get_bus_map_meta(route_key, direction_key)
    try:
        vehicles = await fetch_vehicles(route_key)
    except Exception:
        log.exception("Failed to fetch live vehicles for route %s", route_key[:8])
        vehicles = []

    filtered = [
        v
        for v in vehicles
        if not v.is_ghost and (not v.direction_key or v.direction_key == direction_key)
    ]

    if map_bytes is None:
        return None, filtered
    if meta is None:
        # Old cache without projection — re-render so we can overlay.
        directions = await get_route_patterns(route_key)
        direction = directions.get(direction_key) or {}
        try:
            rendered = await render_route_map_png(
                path=list(direction.get("path") or []),
                stops=[s for s in (direction.get("stops") or []) if isinstance(s, dict)],
                line_color=line_color,
            )
        except Exception:
            log.exception("Failed to re-render map for live overlay")
            rendered = None
        if rendered:
            map_bytes, meta = rendered
            storage.set_bus_map_png(route_key, direction_key, map_bytes, meta=meta)
        else:
            return map_bytes, filtered

    live = overlay_vehicles_on_map(map_bytes, meta, filtered)
    return (live or map_bytes), filtered


async def fetch_stops(route_key: str, direction_key: str) -> list[BusStop]:
    """Ordered stops for one route direction (uses weekly pattern cache)."""
    stops, _map = await get_stops_and_map(route_key, direction_key)
    return stops


def _parse_departures(payload: dict[str, Any], *, limit: int = 3) -> list[BusDeparture]:
    out: list[BusDeparture] = []
    for block in payload.get("routeDirectionTimes") or []:
        if not isinstance(block, dict):
            continue
        for raw in block.get("nextDeparts") or []:
            if not isinstance(raw, dict):
                continue
            dep = BusDeparture(
                estimated_utc=_parse_utc(
                    raw.get("estimatedDepartTimeUtc")
                    if isinstance(raw.get("estimatedDepartTimeUtc"), str)
                    else None
                ),
                scheduled_utc=_parse_utc(
                    raw.get("scheduledDepartTimeUtc")
                    if isinstance(raw.get("scheduledDepartTimeUtc"), str)
                    else None
                ),
                is_off_route=bool(raw.get("isOffRoute")),
            )
            if dep.when_utc is None:
                continue
            out.append(dep)
            if len(out) >= limit:
                return out
    return out


def quote_component(value: str) -> str:
    return quote(value, safe="")


def route_to_dict(route: BusRoute) -> dict[str, Any]:
    return {
        "key": route.key,
        "short_name": route.short_name,
        "name": route.name,
        "directions": [
            {
                "key": dkey,
                "name": dname,
                "destination": dest,
            }
            for dkey, dname, dest in route.directions
        ],
    }


def route_from_dict(raw: dict[str, Any]) -> BusRoute | None:
    key = str(raw.get("key") or "")
    if not key:
        return None
    directions: list[tuple[str, str, str]] = []
    for entry in raw.get("directions") or []:
        if not isinstance(entry, dict):
            continue
        dkey = str(entry.get("key") or "")
        if not dkey:
            continue
        directions.append(
            (
                dkey,
                str(entry.get("name") or "Direction"),
                str(entry.get("destination") or ""),
            )
        )
    return BusRoute(
        key=key,
        short_name=str(raw.get("short_name") or ""),
        name=str(raw.get("name") or "Route"),
        directions=tuple(directions),
    )


async def fetch_routes() -> list[BusRoute]:
    """Live-fetch Aggie Spirit routes and their inbound/outbound directions."""
    client = AggieSpiritClient()
    async with _make_session() as session:
        data = await client._post_form(session, "/RouteMap/GetBaseData/", "")
    if not isinstance(data, dict):
        raise RuntimeError("Unexpected GetBaseData response")
    routes = _parse_routes(data)
    log.info("Fetched %s Aggie Spirit routes", len(routes))
    return routes


async def get_routes(*, force_refresh: bool = False) -> list[BusRoute]:
    """Return routes for `/bus subscribe`, using the weekly cache when fresh.

    Cache is keyed by Monday 07:00 CT week (see ``storage.bus_routes_week_key``).
    A miss or ``force_refresh`` live-fetches and writes ``data/bus_routes.json``.
    """
    if not force_refresh:
        cached = storage.get_bus_routes_cache()
        if cached is not None:
            routes: list[BusRoute] = []
            for raw in cached.get("routes") or []:
                if not isinstance(raw, dict):
                    continue
                route = route_from_dict(raw)
                if route is not None:
                    routes.append(route)
            if routes:
                log.info(
                    "Using cached Aggie Spirit routes (%s) for week %s",
                    len(routes),
                    cached.get("week_key"),
                )
                return routes

    routes = await fetch_routes()
    week_key = storage.bus_routes_week_key()
    storage.set_bus_routes_cache(
        [route_to_dict(r) for r in routes],
        week_key=week_key,
    )
    log.info(
        "Cached %s Aggie Spirit routes for week %s",
        len(routes),
        week_key,
    )
    return routes


async def fetch_next_departures(
    *,
    route_key: str,
    direction_key: str,
    stop_code: str,
    limit: int = 3,
) -> list[BusDeparture]:
    """Next departure ETAs for a route/direction/stop (default 3)."""
    client = AggieSpiritClient()
    body = (
        f"routeDirectionKeys[0][routeKey]={quote_component(route_key)}"
        f"&routeDirectionKeys[0][directionKey]={quote_component(direction_key)}"
        f"&stopCode={quote_component(stop_code)}"
    )
    async with _make_session() as session:
        data = await client._post_form(session, "/RouteMap/GetNextDepartTimes/", body)
    if not isinstance(data, dict):
        raise RuntimeError("Unexpected GetNextDepartTimes response")
    return _parse_departures(data, limit=limit)


def format_departure_ct(dep: BusDeparture, *, now: datetime | None = None) -> str:
    when = dep.when_utc
    if when is None:
        return "unknown"
    local = when.astimezone(CENTRAL_TZ)
    clock = local.strftime("%I:%M %p").lstrip("0")
    ref = now or datetime.now(timezone.utc)
    minutes = int(round((when - ref.astimezone(timezone.utc)).total_seconds() / 60.0))
    if minutes <= 0:
        eta = "due"
    elif minutes == 1:
        eta = "1 min"
    else:
        eta = f"{minutes} min"
    kind = "est" if dep.estimated_utc is not None else "sched"
    off = " · off-route" if dep.is_off_route else ""
    return f"**{clock}** ({eta}, {kind}{off})"


def build_bus_eta_embed(
    *,
    route_short_name: str,
    route_name: str,
    direction_name: str,
    destination: str,
    stop_name: str,
    stop_code: str,
    departures: list[BusDeparture],
    retrieved_at: datetime | None = None,
    include_unsubscribe_hint: bool = True,
) -> discord.Embed:
    """Embed listing the next few bus ETAs for a stop."""
    when = retrieved_at or datetime.now(timezone.utc)
    heading = f"Route {route_short_name} — {route_name}".strip(" —")
    dest = f" toward **{destination}**" if destination else ""
    if departures:
        lines = [
            f"{i}. {format_departure_ct(dep, now=when)}"
            for i, dep in enumerate(departures, start=1)
        ]
        eta_block = "\n".join(lines)
    else:
        eta_block = "_No upcoming departures reported._"

    description = (
        f"**{heading}**\n"
        f"Direction: **{direction_name}**{dest}\n"
        f"Stop: **{stop_name}** (`{stop_code}`)\n\n"
        f"**Next buses**\n{eta_block}"
    )
    if include_unsubscribe_hint:
        description += "\n\nUse `/bus unsubscribe` to stop these DMs."
    embed = discord.Embed(
        title="Aggie Spirit bus status",
        description=description,
        color=AGGIE_MAROON,
        timestamp=when,
    )
    embed.set_footer(text="Retrieved · Aggie Spirit")
    return widen_embed(embed)


def build_live_bus_map_embed(
    *,
    route: BusRoute,
    direction_name: str,
    destination: str,
    vehicle_count: int,
    retrieved_at: datetime | None = None,
) -> discord.Embed:
    """Embed for a live vehicle map of one route direction."""
    when = retrieved_at or datetime.now(timezone.utc)
    if vehicle_count:
        buses = (
            f"**{vehicle_count}** bus{'es' if vehicle_count != 1 else ''} "
            "on this direction"
        )
    else:
        buses = "_No live buses reported for this direction right now._"
    embed = discord.Embed(
        title="Aggie Spirit live map",
        description=(
            f"**{route_label(route)}**\n"
            f"Direction: **{direction_label(direction_name, destination)}**\n\n"
            f"{buses}\n"
            "Blue-outlined markers show live vehicle positions."
        ),
        color=AGGIE_MAROON,
        timestamp=when,
    )
    embed.set_footer(text="Retrieved · Aggie Spirit")
    return widen_embed(embed)


def route_label(route: BusRoute) -> str:
    if route.short_name and route.name:
        return f"{route.short_name} — {route.name}"
    return route.name or route.short_name or route.key[:8]


def direction_label(name: str, destination: str) -> str:
    if destination:
        return f"{name} → {destination}"
    return name
