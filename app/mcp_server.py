"""Remote MCP server exposing the Discord bot to AI agents.

Transport: Streamable HTTP at ``/mcp`` (stateless JSON-RPC), protected by a
Bearer token (``MCP_TOKEN``). ``GET /health`` is unauthenticated for host probes.
"""

from __future__ import annotations

import inspect
import json
import logging
from functools import wraps
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from starlette.datastructures import Headers
from starlette.responses import JSONResponse

from .config import Settings
from .service import BotService

log = logging.getLogger("mangarecap.mcp")


def _tool_errors(fn: Any) -> Any:
    """Surface the real error message to the agent (mcp hides non-ToolError tracebacks)."""
    if inspect.iscoroutinefunction(fn):

        @wraps(fn)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            try:
                return await fn(*args, **kwargs)
            except ToolError:
                raise
            except Exception as exc:
                raise ToolError(str(exc)) from exc

        return async_wrapper

    @wraps(fn)
    def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except ToolError:
            raise
        except Exception as exc:
            raise ToolError(str(exc)) from exc

    return sync_wrapper

INSTRUCTIONS = """\
Discord bot for MangaRecap (manhwa/manga series channels). Register each series
with create_series(); the bot creates a text channel for it, refreshes the
hyperlinked 'Series Directory' channel, and keeps a pinned hub embed per series.

Typical agent flow:
  1. create_series(title="...", source_site="asura", source_url="https://asurascans.com/comics/...",
                   description="...", cover_url="...", aliases=[...])
  2. check_latest_chapters(series="...")   # first run records a silent baseline
  3. add_youtube_link(series="...", video_url="https://youtu.be/...",
                      title="...", chapters_covered="Chapters 1-10")
  4. update_youtube_link(...) when titles/chapters change; remove_youtube_link(...) to delete.
All bot messages are Discord embeds. Use list_series()/get_series() to discover ids.
Every tool returns JSON-serializable data; errors raise and come back as MCP errors.
"""


class BearerAuthMiddleware:
    """Pure ASGI bearer-token gate for the MCP endpoint."""

    def __init__(self, app: Any, token: str, open_paths: tuple[str, ...] = ("/health",)):
        self.app = app
        self.token = token
        self.open_paths = open_paths

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] == "http":
            path = scope.get("path", "")
            if path not in self.open_paths:
                auth = Headers(scope=scope).get("authorization", "")
                if auth != f"Bearer {self.token}":
                    body = json.dumps({"error": "unauthorized"}).encode()
                    await send(
                        {
                            "type": "http.response.start",
                            "status": 401,
                            "headers": [
                                (b"content-type", b"application/json"),
                                (b"content-length", str(len(body)).encode()),
                            ],
                        }
                    )
                    await send({"type": "http.response.body", "body": body})
                    return
        await self.app(scope, receive, send)


def build_mcp(service: BotService, settings: Settings) -> MCPServer:
    server = MCPServer(
        name="mangarecap-discord",
        instructions=INSTRUCTIONS,
        description="Discord series-channel manager for MangaRecap (channels, embeds, YouTube links, chapter checks).",
    )

    @server.custom_route("/health", methods=["GET"])
    async def health(_request: Any) -> JSONResponse:
        return JSONResponse({"status": "ok", "bot_ready": service.status()["bot_ready"]})

    # ------------------------------------------------------------------ series
    @server.tool()
    @_tool_errors
    def list_series() -> list[dict[str, Any]]:
        """List every registered series with its channel link, latest chapter, and YouTube links."""
        return service.list_series()

    @server.tool()
    @_tool_errors
    def get_series(series: str) -> dict[str, Any]:
        """Get one series by id, title, or alias. Returns channel link, YouTube links, latest chapter."""
        return service.get_series(series)

    @server.tool()
    @_tool_errors
    async def create_series(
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
        """Register a series. Creates its Discord channel (if missing), refreshes the directory and pinned hub.

        Hub layout: banner image -> title -> Total chapters -> Covered chapters -> one embed per video
        (title link, thumbnail, chapters covered).
        banner_url: one image URL used as the hub banner (e.g. made by the agent with image generation).
        banner_panels: 2-6 panel image URLs; the bot composes them into a 1280x800 banner automatically.
        source_site examples: "asura" (asurascans.com), "wordpress_mangastream" (generic theme),
        or omit it and set source_url - the adapter is inferred from the domain.
        """
        return await service.create_series(
            title=title,
            slug=slug,
            description=description,
            source_site=source_site,
            source_url=source_url,
            cover_url=cover_url,
            banner_url=banner_url,
            banner_panels=banner_panels,
            aliases=aliases,
            status=status,
        )

    @server.tool()
    @_tool_errors
    async def update_series(
        series: str,
        title: str | None = None,
        description: str | None = None,
        source_site: str | None = None,
        source_url: str | None = None,
        cover_url: str | None = None,
        banner_url: str | None = None,
        banner_panels: list[str] | None = None,
        aliases: list[str] | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        """Update fields on an existing series and refresh its hub message + directory.

        For the hub banner pass either banner_url (one image) or banner_panels (2-6 panel image URLs
        composed into a wide banner); passing a non-empty one clears the other.
        """
        return await service.update_series(
            series,
            title=title,
            description=description,
            source_site=source_site,
            source_url=source_url,
            cover_url=cover_url,
            banner_url=banner_url,
            banner_panels=banner_panels,
            aliases=aliases,
            status=status,
        )

    @server.tool()
    @_tool_errors
    async def set_banner(
        series: str,
        banner_url: str | None = None,
        banner_panels: list[str] | None = None,
    ) -> dict[str, Any]:
        """Set the series hub banner and repost the hub.

        Use banner_url for a finished banner image (e.g. an image the agent generated), or banner_panels
        with 2-6 panel/crop image URLs and the bot composes a 1280x800 banner from them.
        Call with neither argument to clear the banner.
        """
        return await service.set_banner(series, banner_url=banner_url, banner_panels=banner_panels)

    @server.tool()
    @_tool_errors
    async def delete_series(series: str, delete_channel: bool = True) -> dict[str, Any]:
        """Remove a series (and by default its Discord channel), then refresh the directory."""
        return await service.delete_series(series, delete_channel=delete_channel)

    # ----------------------------------------------------------------- youtube
    @server.tool()
    @_tool_errors
    async def add_youtube_link(
        series: str,
        video_url: str,
        title: str = "",
        chapters_covered: str = "",
        thumbnail_url: str | None = None,
        description: str = "",
        published_at: str | None = None,
        announce: bool = True,
    ) -> dict[str, Any]:
        """Attach a YouTube video to a series (with the chapters it covers).

        Upserts by (series, video_url). Refreshes the hub (video card: title link, thumbnail,
        chapters covered) and posts an embed alert in the series channel when announce=True.
        thumbnail_url is optional - YouTube thumbnails are derived automatically when possible.
        """
        return await service.add_youtube_link(
            series,
            video_url,
            title=title,
            chapters_covered=chapters_covered,
            thumbnail_url=thumbnail_url,
            description=description,
            published_at=published_at,
            announce=announce,
        )

    @server.tool()
    @_tool_errors
    async def update_youtube_link(
        series: str,
        video_url: str,
        title: str | None = None,
        chapters_covered: str | None = None,
        thumbnail_url: str | None = None,
        description: str | None = None,
        published_at: str | None = None,
    ) -> dict[str, Any]:
        """Edit an existing YouTube link (match by video_url) and refresh the hub.

        Pass thumbnail_url to override the video thumbnail; an empty string re-derives the YouTube default.
        """
        return await service.update_youtube_link(
            series,
            video_url,
            title=title,
            chapters_covered=chapters_covered,
            thumbnail_url=thumbnail_url,
            description=description,
            published_at=published_at,
        )

    @server.tool()
    @_tool_errors
    async def remove_youtube_link(series: str, video_url: str) -> dict[str, Any]:
        """Remove a YouTube link from a series and refresh the hub."""
        return await service.remove_youtube_link(series, video_url)

    @server.tool()
    @_tool_errors
    def list_youtube_links(series: str | None = None) -> list[dict[str, Any]]:
        """List YouTube links (for one series if given, otherwise all)."""
        return service.list_youtube_links(series)

    # ------------------------------------------------------------- suggestions
    @server.tool()
    @_tool_errors
    async def add_suggestion(
        title: str,
        site: str = "other",
        kind: str = "",
        url: str = "",
        note: str = "",
        suggested_by: str = "",
    ) -> dict[str, Any]:
        """Add a series to the community suggestions list (same as /suggest). Dedupes by title.

        site: asura | mangasushi | weebcentral | other. kind: Manhwa | Manga | Manhua.
        Returns the assigned vote emoji + list message link, or duplicate=true with the existing emoji.
        """
        return await service.create_suggestion(
            title=title, site=site, kind=kind, url=url, note=note, author_name=suggested_by or "agent"
        )

    @server.tool()
    @_tool_errors
    async def list_suggestions(status: str | None = None) -> list[dict[str, Any]]:
        """List community-suggested series with live vote counts (most voted first).

        Fields: id, title, status, votes, emoji, site, kind, url, note, suggested_by, created_at, page, list_url.
        status filter: "New" (untriaged) or "Recapping" (picked / in production); omit for all.
        """
        return await service.list_suggestions(status)

    @server.tool()
    @_tool_errors
    async def set_suggestion_status(suggestion: str, status: str) -> dict[str, Any]:
        """Set a suggestion's status: "New" or "Recapping".

        suggestion: suggestion id or title. Switching to "Recapping" marks it on the list + archive and
        posts a production update in #announcements pinging the Production Pings role (once).
        """
        return await service.set_suggestion_status(suggestion, status)

    # ---------------------------------------------------------------- chapters
    @server.tool()
    @_tool_errors
    async def check_latest_chapters(series: str | None = None, announce: bool = True) -> dict[str, Any]:
        """Fetch latest chapters from the source (Hakuneko-style adapters) and announce new ones.

        With no series argument, checks every series that has a source_url.
        The first check for a series records a silent baseline (nothing is announced);
        later checks post an embed for newly seen chapters.
        """
        return await service.check_latest_chapters(series, announce=announce)

    @server.tool()
    @_tool_errors
    def list_chapters(series: str, limit: int = 25) -> list[dict[str, Any]]:
        """List the most recent chapters recorded for a series (newest first)."""
        return service.list_chapters(series, limit=limit)

    @server.tool()
    @_tool_errors
    def list_sources() -> list[dict[str, str]]:
        """List available chapter-check source adapters (name + label)."""
        return service.list_sources()

    # ----------------------------------------------------------------- discord
    @server.tool()
    @_tool_errors
    async def post_embed(
        series: str,
        title: str,
        description: str = "",
        url: str | None = None,
        image_url: str | None = None,
        fields: list[dict[str, Any]] | None = None,
        color: str | None = None,
    ) -> dict[str, Any]:
        """Post a custom embed into a series channel.

        fields: list of {"name": str, "value": str, "inline": bool}.
        color: brand|info|success|warning|youtube (or hex string like "#913fe2").
        """
        return await service.post_embed(
            series,
            title,
            description=description,
            url=url,
            image_url=image_url,
            fields=fields or [],
            color=color,
        )

    @server.tool()
    @_tool_errors
    async def sync_channels() -> dict[str, Any]:
        """Reconcile Discord with the database: ensure the category, every series channel, hubs and directory."""
        return await service.sync_channels()

    @server.tool()
    @_tool_errors
    def get_status() -> dict[str, Any]:
        """Bot/MCP status: series count, channel count, category/directory ids, check interval, sources."""
        return service.status()

    return server


def build_http_app(server: MCPServer, settings: Settings) -> Any:
    app = server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    app.add_middleware(BearerAuthMiddleware, token=settings.mcp_token)
    return app
