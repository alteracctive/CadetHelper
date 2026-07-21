"""Uniform of the Day fetch + Discord embed builders."""

from __future__ import annotations

from datetime import datetime, timezone

import aiohttp
import discord
from bs4 import BeautifulSoup

from config import AGGIE_MAROON, HTTP_HEADERS, UOD_API, log
from embeds import widen_embed


def _clean(value: str | None) -> str:
    if not value:
        return ""
    return value.replace("\\/", "/")


async def fetch_uod() -> dict[str, str] | None:
    """Fetch and parse the current Uniform of the Day from the WP REST API."""
    async with aiohttp.ClientSession(headers=HTTP_HEADERS) as session:
        async with session.get(UOD_API, timeout=aiohttp.ClientTimeout(total=30)) as resp:
            resp.raise_for_status()
            data = await resp.json(content_type=None)

    html = data.get("content", {}).get("rendered", "")
    soup = BeautifulSoup(html, "html.parser")
    img = soup.find("img", class_="wp-image-410")
    if not img:
        log.warning("UOD image (wp-image-410) not found in page content")
        return None

    src = _clean(img.get("src"))
    title = _clean(img.get("title") or img.get("alt") or "Unknown")
    if not src:
        log.warning("UOD image tag has no src")
        return None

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
