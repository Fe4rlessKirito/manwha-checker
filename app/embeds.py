from __future__ import annotations

from typing import Any

import discord

BRAND = 0x913FE2
INFO = 0x5865F2
SUCCESS = 0x57F287
WARNING = 0xFEE75C
YOUTUBE = 0xFF0033
MUTED = 0x2B2D31


def clip(text: Any, limit: int) -> str:
    if text is None:
        return ""
    s = str(text)
    if len(s) <= limit:
        return s
    return s[: limit - 1].rstrip() + "…"


def field(name: str, value: Any, inline: bool = False) -> dict[str, Any]:
    return {"name": clip(name, 256) or "—", "value": clip(value, 1024) or "—", "inline": inline}


def build(
    title: str,
    description: Any = "",
    *,
    url: str | None = None,
    color: int = BRAND,
    fields: list[dict[str, Any]] | None = None,
    image_url: str | None = None,
    thumbnail_url: str | None = None,
    footer: str | None = None,
) -> discord.Embed:
    embed = discord.Embed(
        title=clip(title, 256) or None,
        description=clip(description, 4096) or None,
        url=_safe_url(url),
        color=color,
    )
    for f in fields or []:
        if f and f.get("value") not in (None, ""):
            embed.add_field(name=clip(f.get("name", "—"), 256), value=clip(f["value"], 1024), inline=bool(f.get("inline")))
    if image_url and _safe_url(image_url):
        embed.set_image(url=image_url)
    if thumbnail_url and _safe_url(thumbnail_url):
        embed.set_thumbnail(url=thumbnail_url)
    if footer:
        embed.set_footer(text=clip(footer, 2048))
    return embed


def _safe_url(url: str | None) -> str | None:
    if not url:
        return None
    u = str(url).strip()
    if u.startswith(("http://", "https://")):
        return u
    return None


def series_channel_url(guild_id: int, channel_id: int | None) -> str | None:
    if not channel_id:
        return None
    return f"https://discord.com/channels/{guild_id}/{channel_id}"
