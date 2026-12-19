from __future__ import annotations

import asyncio
import logging
import re
import unicodedata
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import discord

from . import embeds
from .banner import compose_banner
from .config import Settings
from .db import Repo, now_iso
from .sources import SOURCES, get_source, list_sources, resolve_source_name

log = logging.getLogger("mangarecap.service")

SUGGESTIONS_CHANNEL_NAME = "series-suggestions"
SUGGESTION_ARCHIVE_CHANNEL_NAME = "suggestion-archive"
SUGGESTION_STATUSES = ["New", "Recapping"]
SUGGESTION_TYPE_TAGS = ["Manhwa", "Manga", "Manhua"]
SUGGESTION_SITE_LABELS = {
    "asura": "Asura Scans",
    "mangasushi": "MangaSushi",
    "weebcentral": "WeebCentral",
    "other": "Other link",
}
PRODUCTION_PING_ROLE_NAME = "Production Pings"
SUGGESTION_EMOJIS = [
    "1\ufe0f\u20e3", "2\ufe0f\u20e3", "3\ufe0f\u20e3", "4\ufe0f\u20e3", "5\ufe0f\u20e3",
    "6\ufe0f\u20e3", "7\ufe0f\u20e3", "8\ufe0f\u20e3", "9\ufe0f\u20e3", "\U0001F51F",
]


def _norm_emoji(value: str) -> str:
    return (value or "").replace("\ufe0f", "").strip()


COLOR_MAP = {
    "brand": embeds.BRAND,
    "info": embeds.INFO,
    "success": embeds.SUCCESS,
    "warning": embeds.WARNING,
    "youtube": embeds.YOUTUBE,
    "red": embeds.YOUTUBE,
    "purple": embeds.BRAND,
    "blue": embeds.INFO,
    "green": embeds.SUCCESS,
}


def slugify(text: str) -> str:
    s = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii")
    s = s.lower().replace("'", "").replace("\u2019", "")
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    s = re.sub(r"-{2,}", "-", s)
    s = s[:90].strip("-")
    if len(s) < 2:
        s = (s + "-series") if s else "series"
    return s


def _chapter_label(ch: dict[str, Any]) -> str:
    number = ch.get("number")
    title = (ch.get("title") or "").strip()
    if number and title:
        return f"Chapter {number} — {title}"
    if number:
        return f"Chapter {number}"
    return title or "Chapter"


def _chapter_view(ch: dict[str, Any] | None) -> dict[str, Any] | None:
    if ch is None:
        return None
    return {
        "id": ch.get("id"),
        "number": ch.get("number"),
        "title": ch.get("title"),
        "url": ch.get("url"),
        "published_at": ch.get("published_at"),
        "first_seen_at": ch.get("first_seen_at"),
    }


def _yt_view(y: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": y.get("id"),
        "series_id": y.get("series_id"),
        "video_url": y.get("video_url"),
        "title": y.get("title") or "",
        "chapters_covered": y.get("chapters_covered") or "",
        "thumbnail_url": y.get("thumbnail_url") or youtube_thumbnail(y.get("video_url") or ""),
        "description": y.get("description") or "",
        "published_at": y.get("published_at"),
        "added_at": y.get("added_at"),
        "updated_at": y.get("updated_at"),
    }


def youtube_thumbnail(video_url: str) -> str:
    """Best-effort YouTube thumbnail from a watch / youtu.be / shorts / embed / live URL."""
    if not video_url:
        return ""
    try:
        u = urlparse(video_url)
    except ValueError:
        return ""
    host = (u.hostname or "").lower()
    vid = ""
    if host in {"youtu.be", "www.youtu.be"}:
        vid = u.path.strip("/").split("/")[0]
    elif "youtube.com" in host:
        if u.path == "/watch":
            vid = parse_qs(u.query).get("v", [""])[0]
        else:
            parts = [p for p in u.path.strip("/").split("/") if p]
            if len(parts) >= 2 and parts[0] in {"shorts", "embed", "live", "v"}:
                vid = parts[1]
    if re.fullmatch(r"[A-Za-z0-9_-]{6,}", vid or ""):
        return f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
    return ""


def covered_summary(links: list[dict[str, Any]], total: int) -> str:
    """Combine every video's chapters_covered text into one deduplicated count."""
    covered: set[int] = set()
    texts: list[str] = []
    for y in links:
        text = (y.get("chapters_covered") or "").strip()
        if not text:
            continue
        texts.append(text)
        for m in re.finditer(r"(\d+)\s*(?:[-‑–—]|to|through)\s*(\d+)", text, re.I):
            a, b = int(m.group(1)), int(m.group(2))
            if a <= b and b - a <= 2000:
                covered.update(range(a, b + 1))
        stripped = re.sub(r"(\d+)\s*(?:[-‑–—]|to|through)\s*(\d+)", " ", text, flags=re.I)
        for m in re.finditer(r"\b(\d+)\b", stripped):
            n = int(m.group(1))
            if n <= 5000:
                covered.add(n)
    if covered:
        if total:
            return f"{len(covered)} of {total} chapters covered"
        return f"{len(covered)} chapter(s) covered"
    if texts:
        return embeds.clip("; ".join(texts), 1024)
    return "—"


class BotService:
    """All Discord mutations live here so the bot and MCP server share one code path."""

    def __init__(self, settings: Settings, repo: Repo):
        self.settings = settings
        self.repo = repo
        self.bot: discord.Client | None = None
        self._lock = asyncio.Lock()
        self._bg_task: asyncio.Task | None = None

    # ------------------------------------------------------------- plumbing
    def _guild(self) -> discord.Guild:
        if self.bot is None or self.bot.user is None:
            raise RuntimeError("Discord bot is not ready yet.")
        guild = self.bot.get_guild(self.settings.guild_id)
        if guild is None:
            raise RuntimeError(
                "Guild not found. Check DISCORD_GUILD_ID and that the bot was invited with "
                "Manage Channels + Send Messages permissions."
            )
        return guild

    def _resolve(self, series: str) -> dict[str, Any]:
        s = self.repo.find_series(series)
        if s is None:
            raise ValueError(f"Unknown series {series!r}. Call list_series() to see registered series.")
        return s

    # ------------------------------------------------------ conventional names
    def _role_by_name(self, name: str) -> discord.Role | None:
        try:
            guild = self._guild()
        except Exception:
            return None
        return discord.utils.get(getattr(guild, "roles", None) or [], name=name)

    def _text_channel_by_name(self, name: str) -> discord.TextChannel | None:
        try:
            guild = self._guild()
        except Exception:
            return None
        return discord.utils.get(getattr(guild, "text_channels", None) or [], name=name)

    def _forum_channel_by_name(self, name: str) -> discord.ForumChannel | None:
        try:
            guild = self._guild()
        except Exception:
            return None
        ch = discord.utils.get(getattr(guild, "channels", None) or [], name=name)
        return ch if isinstance(ch, discord.ForumChannel) else None

    def _ping_kwargs(self, role: Any) -> dict[str, Any]:
        if role is None:
            return {}
        return {
            "content": f"<@&{role.id}>",
            "allowed_mentions": discord.AllowedMentions(roles=True, everyone=False, users=False),
        }

    def _series_view(self, s: dict[str, Any]) -> dict[str, Any]:
        yt = self.repo.list_youtube(s["id"])
        latest = self.repo.latest_chapter(s["id"])
        ch_id = s.get("channel_id")
        return {
            "id": s["id"],
            "title": s["title"],
            "description": s.get("description") or "",
            "source_site": s.get("source_site") or "",
            "source_url": s.get("source_url") or "",
            "cover_url": s.get("cover_url") or "",
            "banner_url": s.get("banner_url") or "",
            "banner_panels": s.get("banner_panels") or [],
            "aliases": s.get("aliases") or [],
            "status": s.get("status") or "active",
            "channel_id": ch_id,
            "channel_url": embeds.series_channel_url(self.settings.guild_id, ch_id),
            "youtube_links": [_yt_view(y) for y in yt],
            "latest_chapter": _chapter_view(latest),
            "chapter_count": self.repo.count_chapters(s["id"]),
            "created_at": s.get("created_at"),
            "updated_at": s.get("updated_at"),
        }

    # ----------------------------------------------------------- discord bits
    def _readonly_overwrites(self, guild: discord.Guild) -> dict[Any, discord.PermissionOverwrite]:
        """@everyone can read the channel but not type; they can chat in the threads. Bot + optional role can post."""
        overwrites: dict[Any, discord.PermissionOverwrite] = {
            guild.default_role: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=False,
                create_public_threads=False,
                send_messages_in_threads=True,
                add_reactions=True,
            )
        }
        me = guild.me
        if me is not None:
            overwrites[me] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                embed_links=True,
                attach_files=True,
                read_message_history=True,
                manage_messages=True,
                manage_threads=True,
                create_public_threads=True,
                send_messages_in_threads=True,
                manage_channels=True,
            )
        if self.settings.access_role_id:
            role = guild.get_role(int(self.settings.access_role_id))
            if role is not None:
                overwrites[role] = discord.PermissionOverwrite(
                    view_channel=True,
                    send_messages=True,
                    embed_links=True,
                    attach_files=True,
                    read_message_history=True,
                    create_public_threads=True,
                    send_messages_in_threads=True,
                    add_reactions=True,
                )
        return overwrites

    async def _apply_readonly(self, channel: Any) -> None:
        if not self.settings.read_only_channels:
            return
        guild = self._guild()
        try:
            await channel.edit(
                overwrites=self._readonly_overwrites(guild),
                reason="MangaRecap read-only announcements channel",
            )
        except (discord.Forbidden, discord.HTTPException):
            log.exception("Could not set read-only overwrites on #%s", getattr(channel, "name", channel))

    async def _ensure_category(self) -> discord.CategoryChannel:
        guild = self._guild()
        cid = self.repo.get_config("category_id")
        cat = guild.get_channel(int(cid)) if cid else None
        if not isinstance(cat, discord.CategoryChannel):
            cat = discord.utils.get(guild.categories, name=self.settings.category_name)
        if cat is None:
            cat = await guild.create_category(
                self.settings.category_name,
                overwrites=self._readonly_overwrites(guild) if self.settings.read_only_channels else None,
                reason="MangaRecap bot category",
            )
            log.info("Created category %r (%s)", cat.name, cat.id)
        self.repo.set_config("category_id", str(cat.id))
        await self._apply_readonly(cat)
        return cat

    async def _ensure_series_channel(self, s: dict[str, Any], category: discord.CategoryChannel) -> discord.TextChannel:
        guild = self._guild()
        existing = s.get("channel_id")
        ch = guild.get_channel(int(existing)) if existing else None
        if not isinstance(ch, discord.TextChannel):
            name = slugify(s["id"])
            ch = discord.utils.get(guild.text_channels, name=name)
            if ch is None:
                topic = embeds.clip(f"{s['title']} — chapters, YouTube links, and updates", 1024)
                ch = await guild.create_text_channel(
                    name=name,
                    category=category,
                    topic=topic,
                    reason="MangaRecap bot series channel",
                )
                log.info("Created series channel #%s (%s) for %s", ch.name, ch.id, s["id"])
            self.repo.update_series(s["id"], channel_id=ch.id)
        s["channel_id"] = ch.id
        await self._apply_readonly(ch)
        return ch

    async def _ensure_directory_channel(self, category: discord.CategoryChannel) -> discord.TextChannel:
        guild = self._guild()
        did = self.repo.get_config("directory_channel_id")
        ch = guild.get_channel(int(did)) if did else None
        if not isinstance(ch, discord.TextChannel):
            name = slugify(self.settings.directory_channel_name)
            ch = discord.utils.get(guild.text_channels, name=name)
            if ch is None:
                ch = await guild.create_text_channel(
                    name=name,
                    category=category,
                    topic="Hyperlinked directory of every series",
                    reason="MangaRecap bot directory channel",
                )
                log.info("Created directory channel #%s (%s)", ch.name, ch.id)
            self.repo.set_config("directory_channel_id", str(ch.id))
        await self._apply_readonly(ch)
        return ch

    async def _ensure_chat_thread(self, s: dict[str, Any], channel: discord.TextChannel) -> discord.Thread | None:
        """One public chat thread per series channel; people can talk there (the channel itself is read-only)."""
        try:
            guild = self._guild()
            key = f"chat_thread_id:{s['id']}"
            tid = self.repo.get_config(key)
            thread: Any = None
            if tid:
                try:
                    thread = guild.get_thread(int(tid)) or await guild.fetch_channel(int(tid))
                except (discord.NotFound, discord.Forbidden, discord.HTTPException, ValueError):
                    thread = None
            if thread is None:
                thread = next((t for t in channel.threads if t.name == "chat"), None)
            if thread is None:
                thread = await channel.create_thread(
                    name="chat",
                    type=discord.ChannelType.public_thread,
                    auto_archive_duration=10080,
                    reason="MangaRecap series chat thread",
                )
                self.repo.set_config(key, str(thread.id))
                log.info("Created chat thread for %s (%s)", s["id"], thread.id)
                try:
                    await thread.send(
                        embed=embeds.build(
                            f"{s['title']} — chat",
                            f"Pull up a chair — this is the place to talk about **{s['title']}**. "
                            "Share your theories, favourite moments and chapter reactions. "
                            "Be kind, have fun, and enjoy the story!",
                            color=embeds.INFO,
                            footer="MangaRecap · series chat",
                        )
                    )
                except discord.HTTPException:
                    pass
            else:
                self.repo.set_config(key, str(thread.id))
                if getattr(thread, "archived", False):
                    try:
                        await thread.edit(archived=False, reason="MangaRecap series chat kept open")
                    except discord.HTTPException:
                        pass
            return thread
        except Exception:
            log.exception("Could not ensure chat thread for %s", s.get("id"))
            return None

    async def _history_and_pins(self, channel: discord.TextChannel) -> list[discord.Message]:
        candidates: list[discord.Message] = []
        try:
            candidates.extend(await channel.pins())
        except Exception:
            pass
        try:
            async for m in channel.history(limit=50):
                candidates.append(m)
        except Exception:
            pass
        return candidates

    async def _upsert_message(
        self,
        channel: discord.TextChannel,
        config_key: str,
        embeds_list: list[discord.Embed],
        marker: str,
    ) -> discord.Message:
        """Edit the tracked embed message in place (no repost -> no unread ping).

        marker is a footer fragment (" · directory · ") used to adopt an existing copy
        when the DB has no stored message id and to delete stray duplicates.
        """
        bot_id = getattr(getattr(self.bot, "user", None), "id", None)

        def is_ours(message: discord.Message) -> bool:
            if bot_id is not None and getattr(getattr(message, "author", None), "id", None) != bot_id:
                return False
            for e in getattr(message, "embeds", None) or []:
                footer = e.footer.text if getattr(e, "footer", None) else ""
                if footer and marker in footer:
                    return True
            return False

        existing: discord.Message | None = None
        mid = self.repo.get_config(config_key)
        if mid:
            try:
                existing = await channel.fetch_message(int(mid))
            except (discord.NotFound, discord.Forbidden, discord.HTTPException, ValueError):
                existing = None
        copies = [m for m in await self._history_and_pins(channel) if is_ours(m)]
        if existing is None and copies:
            existing = copies[0]
        keep_id = existing.id if existing is not None else None
        for m in copies:
            if m.id != keep_id:
                try:
                    await m.delete()
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    log.warning("Could not delete duplicate embed %s in #%s", m.id, channel.name)

        if existing is not None:
            try:
                msg = await existing.edit(embeds=embeds_list)
                self.repo.set_config(config_key, str(msg.id))
                return msg
            except discord.HTTPException:
                log.exception("Could not edit message %s in #%s; sending a new one", existing.id, channel.name)

        msg = await channel.send(embeds=embeds_list)
        self.repo.set_config(config_key, str(msg.id))
        return msg

    def _directory_embed(self, series_list: list[dict[str, Any]]) -> discord.Embed:
        lines: list[str] = []
        for s in series_list:
            ch_url = embeds.series_channel_url(self.settings.guild_id, s.get("channel_id"))
            head = f"[**{s['title']}**]({ch_url})" if ch_url else f"**{s['title']}**"
            extras: list[str] = []
            if s.get("source_url"):
                extras.append(f"[Read]({s['source_url']})")
            yt = self.repo.list_youtube(s["id"])
            if yt:
                extras.append(f"[YouTube]({yt[0]['video_url']})")
            elif self.settings.default_youtube_url:
                extras.append(f"[YouTube]({self.settings.default_youtube_url})")
            lines.append(head + (" — " + " · ".join(extras) if extras else ""))
        desc = "\n".join(lines) if lines else "No series registered yet."
        footer = f"MangaRecap · directory · {len(series_list)} series · synced {now_iso()}"
        return embeds.build("Series Directory", desc, color=embeds.BRAND, footer=footer)

    def _hub_view(self, s: dict[str, Any], banner_path: Path | None = None) -> discord.ui.LayoutView:
        """Hub message as a Components V2 container (one uniform-width block):

        [BANNER media gallery] -> title + description + TOTAL CHAPTERS + COVERED CHAPTERS
        -> for each video (upload order): title hyperlink + chapters covered, then a large thumbnail gallery.
        """
        yt = self.repo.list_youtube(s["id"])
        # hub shows videos in upload order: first added on top (_seq = insertion order tiebreaker)
        yt = sorted(yt, key=lambda y: (y.get("added_at") or "", y.get("_seq") or 0))
        total = self.repo.count_chapters(s["id"])

        container = discord.ui.Container(accent_colour=discord.Colour(embeds.BRAND))

        if banner_path is not None:
            container.add_item(discord.ui.MediaGallery(discord.MediaGalleryItem("attachment://banner.png")))
        elif s.get("banner_url"):
            container.add_item(discord.ui.MediaGallery(discord.MediaGalleryItem(s["banner_url"])))

        src = s.get("source_url")
        title_md = f"# [{s['title']}]({src})" if src else f"# {s['title']}"
        text = title_md
        if s.get("description"):
            text += f"\n{s['description']}"
        # headings make the two labels big; the values stay regular-size text
        text += (
            "\n\n### Total Chapters: "
            + (str(total) if total else "—")
            + "\n\n### Covered Chapters:\n"
            + covered_summary(yt, total)
        )
        container.add_item(discord.ui.TextDisplay(embeds.clip(text, 3900)))

        videos = yt[:8]
        for y in videos:
            thumb = y.get("thumbnail_url") or youtube_thumbnail(y.get("video_url") or "")
            container.add_item(discord.ui.Separator())
            vtitle = y.get("title") or y["video_url"]
            md = f"## [{vtitle}]({y['video_url']})\n**Chapters covered:** {y.get('chapters_covered') or '—'}"
            container.add_item(discord.ui.TextDisplay(embeds.clip(md, 1500)))
            if thumb:
                container.add_item(discord.ui.MediaGallery(discord.MediaGalleryItem(thumb)))
        hidden = len(yt) - len(videos)
        if hidden > 0:
            container.add_item(discord.ui.TextDisplay(embeds.clip(f"*+{hidden} more video(s) on YouTube*", 500)))

        view = discord.ui.LayoutView(timeout=None)
        view.add_item(container)
        return view

    async def _upsert_view_message(
        self,
        channel: discord.TextChannel,
        config_key: str,
        view: discord.ui.LayoutView,
        files: list[discord.File] | None = None,
    ) -> discord.Message:
        """Edit the tracked Components V2 hub in place (no repost -> no unread ping).

        Adopts an existing hub message if the DB lost the id and deletes stray duplicate hubs.
        When `files` is given the banner attachment is replaced; when None any old banner attachment is cleared.
        """
        bot_id = getattr(getattr(self.bot, "user", None), "id", None)

        def is_hub(message: discord.Message) -> bool:
            if getattr(message, "type", None) not in (None, discord.MessageType.default):
                return False
            if bot_id is not None and getattr(getattr(message, "author", None), "id", None) != bot_id:
                return False
            return bool(getattr(message, "components", None)) and not getattr(message, "embeds", None)

        existing: discord.Message | None = None
        mid = self.repo.get_config(config_key)
        if mid:
            try:
                existing = await channel.fetch_message(int(mid))
            except (discord.NotFound, discord.Forbidden, discord.HTTPException, ValueError):
                existing = None
        hubs = [m for m in await self._history_and_pins(channel) if is_hub(m)]
        if existing is None and hubs:
            existing = hubs[0]
        keep_id = existing.id if existing is not None else None
        for m in hubs:
            if m.id != keep_id:
                try:
                    await m.delete()
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    log.warning("Could not delete duplicate hub %s in #%s", m.id, channel.name)

        if existing is not None:
            try:
                if files:
                    msg = await existing.edit(view=view, attachments=files)
                else:
                    msg = await existing.edit(view=view, attachments=[])
                self.repo.set_config(config_key, str(msg.id))
                return msg
            except discord.HTTPException:
                log.exception("Could not edit hub %s in #%s; sending a new one", existing.id, channel.name)

        msg = await channel.send(view=view, files=files) if files else await channel.send(view=view)
        self.repo.set_config(config_key, str(msg.id))
        return msg

    async def _refresh_hub_locked(self, s: dict[str, Any], category: discord.CategoryChannel) -> discord.TextChannel:
        ch = await self._ensure_series_channel(s, category)
        await self._ensure_chat_thread(s, ch)
        banner_path: Path | None = None
        panels = s.get("banner_panels") or []
        if panels:
            try:
                banner_path = await compose_banner(panels, self.settings.db_path.parent / "banners", s["id"])
            except Exception:
                log.exception("Could not compose banner for %s; falling back to banner_url/none", s["id"])
                banner_path = None
        view = self._hub_view(s, banner_path)
        files = [discord.File(banner_path, filename="banner.png")] if banner_path is not None else None
        await self._upsert_view_message(ch, f"hub_message_id:{s['id']}", view, files=files)
        return ch

    async def _refresh_directory_locked(self, category: discord.CategoryChannel) -> discord.TextChannel:
        ch = await self._ensure_directory_channel(category)
        series_list = self.repo.list_series(include_inactive=False)
        await self._upsert_message(ch, "directory_message_id", [self._directory_embed(series_list)], " · directory · ")
        return ch

    # ---------------------------------------------------------- public reads
    def list_series(self) -> list[dict[str, Any]]:
        return [self._series_view(s) for s in self.repo.list_series()]

    def get_series(self, series: str) -> dict[str, Any]:
        return self._series_view(self._resolve(series))

    def list_sources(self) -> list[dict[str, str]]:
        return list_sources()

    def list_youtube_links(self, series: str | None = None) -> list[dict[str, Any]]:
        if series is None:
            return [_yt_view(y) for y in self.repo.list_youtube()]
        s = self._resolve(series)
        return [_yt_view(y) for y in self.repo.list_youtube(s["id"])]

    def list_chapters(self, series: str, limit: int = 25) -> list[dict[str, Any]]:
        s = self._resolve(series)
        return [_chapter_view(c) for c in self.repo.list_chapters(s["id"], limit=limit) if c]  # type: ignore[misc]

    def status(self) -> dict[str, Any]:
        series = self.repo.list_series()
        return {
            "series_count": len(series),
            "youtube_link_count": len(self.repo.list_youtube()),
            "channel_count": sum(1 for s in series if s.get("channel_id")),
            "category_id": self.repo.get_config("category_id"),
            "directory_channel_id": self.repo.get_config("directory_channel_id"),
            "check_interval_minutes": self.settings.check_interval_minutes,
            "default_youtube_url": self.settings.default_youtube_url,
            "sources": [s["name"] for s in list_sources()],
            "bot_ready": bool(self.bot is not None and self.bot.user is not None),
            "db_path": str(self.settings.db_path),
        }

    # --------------------------------------------------------------- mutations
    async def create_series(
        self,
        title: str,
        slug: str | None = None,
        description: str = "",
        source_site: str | None = None,
        source_url: str | None = None,
        cover_url: str | None = None,
        banner_url: str | None = None,
        banner_panels: list[str] | None = None,
        aliases: list[str] | None = None,
        status: str = "active",
    ) -> dict[str, Any]:
        title = (title or "").strip()
        if not title:
            raise ValueError("title is required")
        series_id = slugify(slug or title)
        if self.repo.get_series(series_id):
            raise ValueError(f"Series {series_id!r} already exists. Use update_series() instead.")
        site = resolve_source_name(source_site, source_url) or (source_site or "").strip()
        panels = [str(u).strip() for u in (banner_panels or []) if str(u).strip()]
        s = self.repo.create_series(
            id=series_id,
            title=title,
            description=description or "",
            source_site=site,
            source_url=(source_url or "").strip(),
            cover_url=(cover_url or "").strip(),
            banner_url="" if panels else (banner_url or "").strip(),
            banner_panels=panels,
            aliases=aliases or [],
            status=status or "active",
        )
        async with self._lock:
            category = await self._ensure_category()
            await self._refresh_hub_locked(s, category)
            await self._refresh_directory_locked(category)
        return self.get_series(series_id)

    async def update_series(self, series: str, **fields: Any) -> dict[str, Any]:
        s = self._resolve(series)
        allowed = {
            "title",
            "description",
            "source_site",
            "source_url",
            "cover_url",
            "banner_url",
            "banner_panels",
            "aliases",
            "status",
        }
        clean = {k: v for k, v in fields.items() if k in allowed and v is not None}
        if "banner_panels" in clean:
            clean["banner_panels"] = [str(u).strip() for u in (clean["banner_panels"] or []) if str(u).strip()]
            if clean["banner_panels"]:
                clean["banner_url"] = ""
        if "banner_url" in clean:
            clean["banner_url"] = (clean["banner_url"] or "").strip()
            if clean["banner_url"]:
                clean["banner_panels"] = []
        if "source_site" in clean or "source_url" in clean:
            site = clean.get("source_site") or s.get("source_site")
            url = clean.get("source_url") or s.get("source_url")
            resolved = resolve_source_name(site, url)
            if resolved:
                clean["source_site"] = resolved
        if not clean:
            return self.get_series(s["id"])
        updated = self.repo.update_series(s["id"], **clean)
        if updated is None:
            raise ValueError("Series vanished while updating")
        async with self._lock:
            category = await self._ensure_category()
            await self._refresh_hub_locked(updated, category)
            await self._refresh_directory_locked(category)
        return self.get_series(s["id"])

    async def set_banner(
        self,
        series: str,
        banner_url: str | None = None,
        banner_panels: list[str] | None = None,
    ) -> dict[str, Any]:
        """Set/clear the hub banner. Panel URLs are composed into one 1280x800 image; banner_url is used as-is."""
        s = self._resolve(series)
        if banner_url is None and banner_panels is None:
            fields: dict[str, Any] = {"banner_url": "", "banner_panels": []}
        elif banner_panels:
            fields = {
                "banner_url": "",
                "banner_panels": [str(u).strip() for u in banner_panels if str(u).strip()],
            }
        else:
            fields = {"banner_url": (banner_url or "").strip(), "banner_panels": []}
        updated = self.repo.update_series(s["id"], **fields)
        if updated is None:
            raise ValueError("Series vanished while updating")
        async with self._lock:
            category = await self._ensure_category()
            await self._refresh_hub_locked(updated, category)
        return self.get_series(s["id"])

    async def delete_series(self, series: str, delete_channel: bool = True) -> dict[str, Any]:
        s = self._resolve(series)
        guild = self._guild()
        removed_channel = None
        if delete_channel and s.get("channel_id"):
            ch = guild.get_channel(int(s["channel_id"]))
            if isinstance(ch, discord.TextChannel):
                try:
                    await ch.delete(reason="MangaRecap series removed")
                    removed_channel = ch.id
                except discord.HTTPException:
                    log.exception("Could not delete channel for %s", s["id"])
        self.repo.delete_series(s["id"])
        self.repo.delete_config(f"hub_message_id:{s['id']}")
        async with self._lock:
            category = await self._ensure_category()
            await self._refresh_directory_locked(category)
        return {"deleted": s["id"], "removed_channel_id": removed_channel}

    async def add_youtube_link(
        self,
        series: str,
        video_url: str,
        title: str = "",
        chapters_covered: str = "",
        thumbnail_url: str | None = None,
        description: str = "",
        published_at: str | None = None,
        announce: bool = True,
    ) -> dict[str, Any]:
        s = self._resolve(series)
        video_url = (video_url or "").strip()
        if not video_url.startswith(("http://", "https://")):
            raise ValueError("video_url must be a full http(s) URL")
        thumb = (thumbnail_url or "").strip() or youtube_thumbnail(video_url)
        link, created = self.repo.upsert_youtube(
            s["id"],
            video_url,
            title=title or "",
            chapters_covered=chapters_covered or "",
            thumbnail_url=thumb,
            description=description or "",
            published_at=published_at,
        )
        async with self._lock:
            category = await self._ensure_category()
            ch = await self._refresh_hub_locked(s, category)
            await self._refresh_directory_locked(category)
            if announce:
                fields = []
                if chapters_covered:
                    fields.append(embeds.field("Chapters covered", chapters_covered))
                if description:
                    fields.append(embeds.field("About", description))
                embed = embeds.build(
                    title or f"New YouTube upload — {s['title']}",
                    f"A new video for **{s['title']}** is live.",
                    url=video_url,
                    color=embeds.YOUTUBE,
                    fields=fields,
                    footer="MangaRecap · YouTube",
                )
                thumb = (link.get("thumbnail_url") if link else "") or youtube_thumbnail(video_url)
                if thumb:
                    embed.set_image(url=thumb)
                # new-video alert: Posted in #new-videos (pings the opt-in "Video Pings" role)
                # when that channel exists; the series channel gets a silent copy.
                ping_role = self._role_by_name("Video Pings")
                if ping_role is None and self.settings.announce_role_id:
                    ping_role = discord.Object(id=self.settings.announce_role_id)  # type: ignore[assignment]
                ping_kwargs = self._ping_kwargs(ping_role)
                feed = self._text_channel_by_name("new-videos")
                # the hub already lists every video in the series channel, so the alert only
                # goes to #new-videos (the feed with the ping). Fallback to the series channel
                # only if #new-videos is missing, so the notify path never disappears.
                if feed is not None:
                    await feed.send(embed=embed, **ping_kwargs)
                else:
                    await ch.send(embed=embed, **ping_kwargs)
        return {"created": created, "link": _yt_view(link), "series_id": s["id"]}

    async def update_youtube_link(
        self,
        series: str,
        video_url: str,
        title: str | None = None,
        chapters_covered: str | None = None,
        thumbnail_url: str | None = None,
        description: str | None = None,
        published_at: str | None = None,
    ) -> dict[str, Any]:
        s = self._resolve(series)
        existing = self.repo.get_youtube_by_url(s["id"], (video_url or "").strip())
        if existing is None:
            raise ValueError("No YouTube link with that URL is registered for this series.")
        changes: dict[str, Any] = {}
        if title is not None:
            changes["title"] = title
        if chapters_covered is not None:
            changes["chapters_covered"] = chapters_covered
        if thumbnail_url is not None:
            changes["thumbnail_url"] = thumbnail_url.strip() or youtube_thumbnail(existing["video_url"])
        if description is not None:
            changes["description"] = description
        if published_at is not None:
            changes["published_at"] = published_at
        updated = self.repo.update_youtube(existing["id"], **changes)
        async with self._lock:
            category = await self._ensure_category()
            await self._refresh_hub_locked(s, category)
            await self._refresh_directory_locked(category)
        return _yt_view(updated or existing)

    async def remove_youtube_link(self, series: str, video_url: str) -> dict[str, Any]:
        s = self._resolve(series)
        removed = self.repo.delete_youtube(s["id"], (video_url or "").strip())
        async with self._lock:
            category = await self._ensure_category()
            await self._refresh_hub_locked(s, category)
            await self._refresh_directory_locked(category)
        return {"removed": removed, "series_id": s["id"], "video_url": video_url}

    async def post_embed(
        self,
        series: str,
        title: str,
        description: str = "",
        url: str | None = None,
        image_url: str | None = None,
        fields: list[dict[str, Any]] | None = None,
        color: str | None = None,
    ) -> dict[str, Any]:
        s = self._resolve(series)
        if color and isinstance(color, str) and color.strip().startswith("#"):
            try:
                color_int = int(color.strip().lstrip("#"), 16)
            except ValueError:
                color_int = embeds.BRAND
        else:
            color_int = COLOR_MAP.get((color or "brand").lower(), embeds.BRAND)
        embed = embeds.build(
            title,
            description,
            url=url,
            image_url=image_url,
            color=color_int,
            fields=fields or [],
            footer="MangaRecap",
        )
        async with self._lock:
            category = await self._ensure_category()
            ch = await self._ensure_series_channel(s, category)
            msg = await ch.send(embed=embed)
        return {"message_id": msg.id, "channel_id": ch.id, "series_id": s["id"]}

    async def sync_channels(self) -> dict[str, Any]:
        async with self._lock:
            category = await self._ensure_category()
            series = self.repo.list_series()
            synced = []
            for s in series:
                ch = await self._refresh_hub_locked(s, category)
                synced.append({"series_id": s["id"], "channel_id": ch.id})
            directory = await self._refresh_directory_locked(category)
        return {
            "category_id": category.id,
            "directory_channel_id": directory.id,
            "series": synced,
        }

    # ------------------------------------------------------------ suggestions
    def _suggestions_channel(self) -> discord.TextChannel | None:
        return self._text_channel_by_name(SUGGESTIONS_CHANNEL_NAME)

    def _suggestion_vote_counts(self, message: discord.Message) -> dict[str, int]:
        """normalized emoji -> votes (reaction count minus the bot's own seed reaction)."""
        counts: dict[str, int] = {}
        for r in getattr(message, "reactions", None) or []:
            key = _norm_emoji(str(r.emoji))
            counts[key] = max(0, int(r.count) - 1)
        return counts

    def _suggestion_page_embed(self, page: int, items: list[dict[str, Any]], counts: dict[str, int], total: int) -> discord.Embed:
        lines: list[str] = []
        for s in items:
            emoji = SUGGESTION_EMOJIS[min(int(s.get("slot", 0)), len(SUGGESTION_EMOJIS) - 1)]
            votes = counts.get(_norm_emoji(emoji), 0)
            line = f"{emoji} **{s['title']}** — {votes} vote{'s' if votes != 1 else ''}"
            if (s.get("status") or "New") != "New":
                line += f" · {s['status']}"
            lines.append(line)
        title = "Series Suggestions" + (f" ({page + 1})" if page else "")
        footer = f"use /suggest <series> to add one · react with its emoji to vote · {total} series suggested"
        return embeds.build(title, "\n".join(lines) or "No suggestions yet — use /suggest.", color=embeds.INFO, footer=footer)

    def _suggestion_page_items(self, page: int) -> list[dict[str, Any]]:
        return [s for s in self.repo.list_suggestions() if int(s.get("page", 0)) == page]

    async def _rebuild_suggestion_page(self, page: int) -> None:
        channel = self._suggestions_channel()
        if channel is None:
            return
        mid = self.repo.get_config(f"suggestion_page_msg:{page}")
        if not mid:
            return
        try:
            msg = await channel.fetch_message(int(mid))
        except (discord.NotFound, discord.Forbidden, discord.HTTPException, ValueError):
            return
        items = self._suggestion_page_items(page)
        if not items:
            return
        counts = self._suggestion_vote_counts(msg)
        embed = self._suggestion_page_embed(page, items, counts, len(self.repo.list_suggestions()))
        try:
            await msg.edit(embed=embed)
        except discord.HTTPException:
            log.exception("Could not update suggestion page %s", page)

    def schedule_suggestion_refresh(self, page: int) -> None:
        """Debounced refresh after vote reactions settle."""
        tasks: dict[int, asyncio.Task] = self.__dict__.setdefault("_suggestion_tasks", {})
        old = tasks.get(page)
        if old is not None and not old.done():
            old.cancel()

        async def worker() -> None:
            try:
                await asyncio.sleep(1.5)
                await self._rebuild_suggestion_page(page)
                await self.refresh_suggestion_archive()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Suggestion refresh failed for page %s", page)

        tasks[page] = asyncio.create_task(worker(), name=f"suggestion-refresh-{page}")

    async def handle_suggestion_reaction(self, payload: Any) -> None:
        """Called from the bot for raw reaction add/remove; schedules a debounced list refresh."""
        try:
            channel = self._suggestions_channel()
            if channel is None or payload.channel_id != channel.id:
                return
            if self.bot is not None and getattr(self.bot, "user", None) is not None and payload.user_id == self.bot.user.id:
                return
            emoji = _norm_emoji(str(payload.emoji))
            if emoji not in {_norm_emoji(e) for e in SUGGESTION_EMOJIS}:
                return
            page: int | None = None
            for p in range(0, 50):
                mid = self.repo.get_config(f"suggestion_page_msg:{p}")
                if mid and int(mid) == int(payload.message_id):
                    page = p
                    break
            if page is None:
                return
            self.schedule_suggestion_refresh(page)
        except Exception:
            log.exception("Suggestion reaction handling failed")

    async def _suggestion_rows_with_votes(self) -> list[dict[str, Any]]:
        """All suggestions with live vote counts from the page messages' reactions."""
        rows = self.repo.list_suggestions()
        if not rows:
            return []
        channel = self._suggestions_channel()
        counts_by_page: dict[int, dict[str, int]] = {}
        if channel is not None:
            for page in sorted({int(r.get("page", 0)) for r in rows}):
                mid = self.repo.get_config(f"suggestion_page_msg:{page}")
                if not mid:
                    continue
                try:
                    msg = await channel.fetch_message(int(mid))
                    counts_by_page[page] = self._suggestion_vote_counts(msg)
                except (discord.NotFound, discord.Forbidden, discord.HTTPException, ValueError):
                    pass
        guild_id = self.settings.guild_id
        out: list[dict[str, Any]] = []
        for s in rows:
            page = int(s.get("page", 0))
            slot = int(s.get("slot", 0))
            emoji = SUGGESTION_EMOJIS[min(slot, len(SUGGESTION_EMOJIS) - 1)]
            votes = counts_by_page.get(page, {}).get(_norm_emoji(emoji), 0)
            mid = self.repo.get_config(f"suggestion_page_msg:{page}")
            out.append(
                {
                    "id": s["id"],
                    "title": s["title"],
                    "status": s.get("status") or "New",
                    "votes": votes,
                    "emoji": emoji,
                    "site": s.get("site") or "other",
                    "kind": s.get("kind") or "",
                    "url": s.get("url") or "",
                    "note": s.get("note") or "",
                    "suggested_by": s.get("author_name") or "",
                    "created_at": s.get("created_at"),
                    "page": page + 1,
                    "list_url": f"https://discord.com/channels/{guild_id}/{channel.id}/{mid}" if channel is not None and mid else "",
                }
            )
        out.sort(key=lambda x: (-x["votes"], x["title"].casefold()))
        return out

    async def refresh_suggestion_archive(self) -> None:
        """Keep #suggestion-archive as a complete catalogue of every suggested series (edited in place)."""
        channel = self._text_channel_by_name(SUGGESTION_ARCHIVE_CHANNEL_NAME)
        if channel is None:
            return
        rows = await self._suggestion_rows_with_votes()
        lines: list[str] = []
        for s in sorted(rows, key=lambda x: x["title"].casefold()):
            bits = [f"**{s['title']}**", s["status"], f"{s['votes']} vote{'s' if s['votes'] != 1 else ''}"]
            bits.append(SUGGESTION_SITE_LABELS.get((s["site"] or "other").casefold(), "Other link"))
            if s.get("kind"):
                bits.append(s["kind"])
            if s.get("created_at"):
                bits.append(str(s["created_at"])[:10])
            lines.append("• " + " · ".join(bits))
        chunks: list[str] = []
        current = ""
        for line in lines:
            if len(current) + len(line) + 1 > 3800:
                chunks.append(current)
                current = ""
            current += line + "\n"
        if current.strip():
            chunks.append(current)
        if not chunks:
            chunks = ["No suggestions yet — use /suggest in #series-suggestions."]
        for i, chunk in enumerate(chunks):
            key = f"suggestion_archive_msg:{i}"
            embed = embeds.build("Suggestion Archive", chunk, color=embeds.MUTED, footer=f"every suggested series · {len(rows)} total")
            mid = self.repo.get_config(key)
            msg: discord.Message | None = None
            if mid:
                try:
                    msg = await channel.fetch_message(int(mid))
                except (discord.NotFound, discord.Forbidden, discord.HTTPException, ValueError):
                    msg = None
            try:
                if msg is not None:
                    await msg.edit(embed=embed)
                else:
                    sent = await channel.send(embed=embed)
                    self.repo.set_config(key, str(sent.id))
            except discord.HTTPException:
                log.exception("Could not update suggestion archive message %s", i)
        i = len(chunks)
        while True:
            key = f"suggestion_archive_msg:{i}"
            mid = self.repo.get_config(key)
            if not mid:
                break
            try:
                old = await channel.fetch_message(int(mid))
                await old.delete()
            except (discord.NotFound, discord.Forbidden, discord.HTTPException, ValueError):
                pass
            self.repo.delete_config(key)
            i += 1

    async def create_suggestion(
        self,
        title: str,
        site: str = "other",
        kind: str | None = None,
        url: str | None = None,
        note: str = "",
        author: Any = None,
        author_name: str = "",
    ) -> dict[str, Any]:
        """Append a series to the community suggestion list (dedupe by title); seeds its vote reaction."""
        channel = self._suggestions_channel()
        if channel is None:
            raise ValueError(
                f"Suggestion channel #{SUGGESTIONS_CHANNEL_NAME} not found. Create it (read-only text channel) or run scripts/setup_server.py."
            )
        clean_title = " ".join((title or "").split())[:100]
        if not clean_title:
            raise ValueError("title is required")
        existing = next((s for s in self.repo.list_suggestions() if s["title"].casefold() == clean_title.casefold()), None)
        if existing is not None:
            mid = self.repo.get_config(f"suggestion_page_msg:{int(existing.get('page', 0))}")
            emoji = SUGGESTION_EMOJIS[min(int(existing.get("slot", 0)), len(SUGGESTION_EMOJIS) - 1)]
            return {
                "duplicate": True,
                "id": existing["id"],
                "title": existing["title"],
                "emoji": emoji,
                "status": existing.get("status") or "New",
                "list_url": f"https://discord.com/channels/{self.settings.guild_id}/{channel.id}/{mid}" if mid else "",
            }

        rows = self.repo.list_suggestions()
        if rows:
            last_page = max(int(s.get("page", 0)) for s in rows)
            on_last = [s for s in rows if int(s.get("page", 0)) == last_page]
        else:
            last_page, on_last = -1, []
        if last_page < 0 or len(on_last) >= len(SUGGESTION_EMOJIS):
            page, slot, new_page = last_page + 1, 0, True
        else:
            page, slot, new_page = last_page, len(on_last), False

        sid = slugify(clean_title)
        base, n = sid, 2
        while any(s["id"] == sid for s in rows):
            sid = f"{base}-{n}"
            n += 1

        clean_url = (url or "").strip()
        if not clean_url.startswith(("http://", "https://")):
            clean_url = ""
        site_key = (site or "other").strip().casefold()
        if site_key not in SUGGESTION_SITE_LABELS:
            site_key = "other"
        kind_clean = next((k for k in SUGGESTION_TYPE_TAGS if k.casefold() == (kind or "").strip().casefold()), "")
        who_name = (getattr(author, "display_name", None) or getattr(author, "name", None) or author_name or "").strip()
        self.repo.add_suggestion(
            id=sid,
            title=clean_title,
            site=site_key,
            kind=kind_clean,
            url=clean_url,
            note=(note or "").strip(),
            author_id=str(getattr(author, "id", "") or ""),
            author_name=who_name,
            status="New",
            page=page,
            slot=slot,
        )

        emoji = SUGGESTION_EMOJIS[slot]
        page_key = f"suggestion_page_msg:{page}"
        total = len(rows) + 1
        items = self._suggestion_page_items(page)
        if new_page:
            msg = await channel.send(embed=self._suggestion_page_embed(page, items, {}, total))
            self.repo.set_config(page_key, str(msg.id))
        else:
            mid = self.repo.get_config(page_key)
            if not mid:
                msg = await channel.send(embed=self._suggestion_page_embed(page, items, {}, total))
                self.repo.set_config(page_key, str(msg.id))
            else:
                msg = await channel.fetch_message(int(mid))
                counts = self._suggestion_vote_counts(msg)
                await msg.edit(embed=self._suggestion_page_embed(page, items, counts, total))
        try:
            await msg.add_reaction(emoji)
        except discord.HTTPException:
            log.exception("Could not seed vote reaction %s", emoji)
        await self.refresh_suggestion_archive()
        return {
            "duplicate": False,
            "id": sid,
            "title": clean_title,
            "emoji": emoji,
            "page": page + 1,
            "slot": slot + 1,
            "list_url": f"https://discord.com/channels/{self.settings.guild_id}/{channel.id}/{msg.id}",
        }

    async def list_suggestions(self, status: str | None = None) -> list[dict[str, Any]]:
        """List suggested series with live vote counts, most voted first."""
        rows = await self._suggestion_rows_with_votes()
        if status:
            wanted = status.strip().casefold()
            rows = [r for r in rows if r["status"].casefold() == wanted]
        return rows

    async def set_suggestion_status(self, suggestion: str, status: str) -> dict[str, Any]:
        """Change a suggestion's status: New or Recapping. Recapping posts a production update (pings Production Pings)."""
        desired = next((s for s in SUGGESTION_STATUSES if s.casefold() == (status or "").strip().casefold()), None)
        if desired is None:
            raise ValueError(f"status must be one of: {', '.join(SUGGESTION_STATUSES)}")
        row = self.repo.get_suggestion(suggestion)
        if row is None:
            known = ", ".join(f"{s['title']} ({s['id']})" for s in self.repo.list_suggestions()[:25]) or "none"
            raise ValueError(f"No suggestion matching {suggestion!r}. Known suggestions: {known}")
        old_status = row.get("status") or "New"
        self.repo.update_suggestion(row["id"], status=desired)
        await self._rebuild_suggestion_page(int(row.get("page", 0)))
        await self.refresh_suggestion_archive()
        if desired == "Recapping" and old_status != "Recapping":
            await self._post_production_update(row)
        rows = await self._suggestion_rows_with_votes()
        return next((r for r in rows if r["id"] == row["id"]), {"id": row["id"], "title": row["title"], "status": desired})

    async def _post_production_update(self, row: dict[str, Any]) -> None:
        try:
            channel = self._text_channel_by_name("announcements") or self._text_channel_by_name("new-videos")
            if channel is None:
                return
            channel_link = ""
            series = self.repo.find_series(row["title"])
            if series is not None and series.get("channel_id"):
                channel_link = embeds.series_channel_url(self.settings.guild_id, series.get("channel_id")) or ""
            desc_parts: list[str] = []
            if row.get("note"):
                desc_parts.append(embeds.clip(row["note"], 500))
            if channel_link:
                desc_parts.append(f"▶ [Series channel]({channel_link})")
            desc = "\n\n".join(desc_parts) or f"**{row['title']}** is now in production for a future recap."
            embed = embeds.build(
                f"Now in production: {row['title']}",
                desc,
                color=embeds.BRAND,
                footer="Retold in Ink · production update",
            )
            await channel.send(embed=embed, **self._ping_kwargs(self._role_by_name(PRODUCTION_PING_ROLE_NAME)))
        except Exception:
            log.exception("Could not post production update for %s", row.get("id"))

    # ----------------------------------------------------------- chapter check
    async def _check_one(self, s: dict[str, Any], announce: bool) -> dict[str, Any]:
        source = get_source(s.get("source_site"), s.get("source_url"))
        if source is None or not s.get("source_url"):
            return {
                "series_id": s["id"],
                "title": s["title"],
                "error": "No chapter source configured. Set source_url (and optionally source_site) via update_series().",
            }
        try:
            chapters = await source.fetch_chapters(s["source_url"])
        except Exception as exc:  # network / markup errors are returned to the caller
            log.warning("chapter check failed for %s: %s", s["id"], exc)
            return {"series_id": s["id"], "title": s["title"], "source": source.name, "error": str(exc)}

        items = [c.to_dict() for c in chapters]
        result = self.repo.ingest_chapters(s["id"], items)
        new_items: list[dict[str, Any]] = result["new"]
        if announce and new_items:
            try:
                async with self._lock:
                    category = await self._ensure_category()
                    ch = await self._ensure_series_channel(s, category)
                    lines = []
                    for n in new_items[:20]:
                        label = _chapter_label(n)
                        lines.append(f"[{label}]({n['url']})" if n.get("url") else f"**{label}**")
                    if len(new_items) > 20:
                        lines.append(f"+{len(new_items) - 20} more")
                    embed = embeds.build(
                        f"New chapter{'s' if len(new_items) > 1 else ''} — {s['title']}",
                        "\n".join(lines),
                        color=embeds.SUCCESS,
                        footer="MangaRecap · chapter check",
                    )
                    # opt-in chapter ping role (if the server has one); never @everyone
                    await ch.send(embed=embed, **self._ping_kwargs(self._role_by_name("Chapter Pings")))
                self.repo.mark_chapters_announced([n["id"] for n in new_items])
            except Exception:
                log.exception("Could not announce new chapters for %s", s["id"])

        try:
            async with self._lock:
                category = await self._ensure_category()
                await self._refresh_hub_locked(s, category)
        except Exception:
            log.exception("Could not refresh hub for %s", s["id"])

        return {
            "series_id": s["id"],
            "title": s["title"],
            "source": source.name,
            "fetched": len(chapters),
            "baseline": result["baseline"],
            "new": [_chapter_view(n) for n in new_items],
            "latest": _chapter_view(self.repo.latest_chapter(s["id"])),
        }

    async def check_latest_chapters(self, series: str | None = None, announce: bool = True) -> dict[str, Any]:
        if series is not None:
            s = self._resolve(series)
            return await self._check_one(s, announce)
        results = []
        for s in self.repo.list_series(include_inactive=False):
            if not s.get("source_url"):
                continue
            results.append(await self._check_one(s, announce))
        return {"checked": len(results), "results": results}

    def start_background_checks(self) -> None:
        if self._bg_task is not None and not self._bg_task.done():
            return

        async def loop() -> None:
            interval = self.settings.check_interval_minutes * 60
            while True:
                await asyncio.sleep(interval)
                try:
                    res = await self.check_latest_chapters(None, announce=True)
                    log.info("Background chapter check: %s series checked", res.get("checked"))
                except Exception:
                    log.exception("Background chapter check failed")

        self._bg_task = asyncio.create_task(loop(), name="mangarecap-chapter-checks")
