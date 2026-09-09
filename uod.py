"""Uniform of the Day fetch + Discord embed builders."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from urllib.parse import unquote, urlparse

import aiohttp
import discord
from bs4 import BeautifulSoup

from config import AGGIE_MAROON, HTTP_HEADERS, UOD_API, log
from embeds import widen_embed

# Legacy Avada/WP class used before the homepage UOD block became a Fusion carousel.
_UOD_IMAGE_CLASS = "wp-image-410"
_WP_MEDIA_API = "https://cadets.tamu.edu/wp-json/wp/v2/media"
_WP_SIZE_SUFFIX_RE = re.compile(r"-(\d+)x(\d+)(?=\.[^.]+$)")


def _clean(value: str | None) -> str:
    if not value:
        return ""
    return value.replace("\\/", "/")


def _find_uod_img(soup: BeautifulSoup):
    """Locate the current UOD <img>, including the Fusion carousel layout."""
    img = soup.find("img", class_=_UOD_IMAGE_CLASS)
    if img:
        return img

    for tag in soup.find_all(["h1", "h2", "h3"]):
        if tag.get_text(strip=True).upper() != "UOD":
            continue
        column = tag.find_parent(class_="fusion-column-wrapper")
        if column:
            found = column.find("img")
            if found:
                return found
        found = tag.find_next("img")
        if found:
            return found
        break

    carousel = soup.find(class_="fusion-image-carousel")
    if carousel:
        return carousel.find("img")
    return None


def _filename_stem(src: str) -> str:
    path = unquote(urlparse(src).path)
    name = path.rsplit("/", 1)[-1]
    stem = name.rsplit(".", 1)[0]
    return _WP_SIZE_SUFFIX_RE.sub("", stem)


def _title_from_filename(src: str) -> str:
    stem = _filename_stem(src)
    spaced = re.sub(r"(?<!^)(?=[A-Z])", " ", stem)
    spaced = spaced.replace("-", " ").replace("_", " ")
    return " ".join(spaced.split())


async def _media_title(session: aiohttp.ClientSession, src: str) -> str:
    """Best-effort WP media title when the <img> has empty title/alt."""
    stem = _filename_stem(src)
    if not stem:
        return ""
    try:
        async with session.get(
            _WP_MEDIA_API,
            params={"search": stem, "per_page": 5},
            timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            resp.raise_for_status()
            items = await resp.json(content_type=None)
    except Exception:
        log.debug("UOD media title lookup failed for %s", stem, exc_info=True)
        return ""
    if not isinstance(items, list):
        return ""

    src_name = unquote(urlparse(_clean(src)).path).rsplit("/", 1)[-1].lower()
    stem_lower = stem.lower()
    for item in items:
        source = _clean(item.get("source_url") or "")
        source_name = unquote(urlparse(source).path).rsplit("/", 1)[-1].lower()
        raw_title = item.get("title")
        title = _clean(
            raw_title.get("rendered") if isinstance(raw_title, dict) else raw_title
        )
        if not title:
            continue
        if source_name == src_name or stem_lower in source_name:
            return title
    return ""


async def fetch_uod() -> dict[str, str] | None:
    """Fetch and parse the current Uniform of the Day from the WP REST API."""
    timeout = aiohttp.ClientTimeout(total=30)
    async with aiohttp.ClientSession(headers=HTTP_HEADERS) as session:
        async with session.get(UOD_API, timeout=timeout) as resp:
            resp.raise_for_status()
            data = await resp.json(content_type=None)

        html = data.get("content", {}).get("rendered", "")
        soup = BeautifulSoup(html, "html.parser")
        img = _find_uod_img(soup)
        if not img:
            log.warning("UOD image not found in page content")
            return None

        src = _clean(img.get("src"))
        if not src:
            log.warning("UOD image tag has no src")
            return None

        title = _clean(img.get("title") or img.get("alt"))
        if not title:
            title = await _media_title(session, src)
        if not title:
            title = _title_from_filename(src) or "Unknown"

        return {"src": src, "title": title}


def _parse_retrieved_at(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def build_uod_embed(
    title: str,
    image_url: str,
    *,
    heading: str = "🪖 Uniform of the Day Update",
    retrieved_at: str | datetime | None = None,
) -> discord.Embed:
    embed = widen_embed(
        discord.Embed(
            title=heading,
            description=f"Current UOD: **{title}**",
            color=AGGIE_MAROON,
        )
    )
    embed.set_image(url=image_url)
    if isinstance(retrieved_at, datetime):
        when = retrieved_at
    else:
        when = _parse_retrieved_at(retrieved_at)
    if when is not None:
        embed.timestamp = when
        embed.set_footer(text="Retrieved")
    return embed
