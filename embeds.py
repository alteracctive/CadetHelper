"""Shared Discord embed helpers."""

from __future__ import annotations

import discord

# Discord sizes embeds to content; a trailing figure-space line widens the card
# so it lines up better with full-width selects/buttons (and reads less cramped).
_EMBED_WIDTH_PAD = "\u2007" * 100


def widen_embed(embed: discord.Embed) -> discord.Embed:
    """Force a wider embed layout (matches component row width more closely)."""
    pad_line = f"\n{_EMBED_WIDTH_PAD}"
    if embed.description:
        if _EMBED_WIDTH_PAD not in embed.description:
            embed.description = f"{embed.description}{pad_line}"
    else:
        embed.description = _EMBED_WIDTH_PAD
    return embed
