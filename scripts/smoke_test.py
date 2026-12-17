"""Offline-ish smoke test: live Asura parse, SQLite chapter logic, MCP tool registration.

Run:  .venv\\Scripts\\python.exe scripts\\smoke_test.py
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from app.db import Repo  # noqa: E402
from app.mcp_server import build_http_app, build_mcp  # noqa: E402
from app.service import BotService  # noqa: E402
from app.sources import AsuraScansSource, list_sources  # noqa: E402

SERIES_URL = "https://asurascans.com/comics/a-regressors-tale-of-cultivation"


def make_settings(db_path: Path) -> Settings:
    return Settings(
        discord_token="dummy",
        guild_id=1,
        mcp_token="test-token",
        mcp_host="127.0.0.1",
        mcp_port=8000,
        db_path=db_path,
        category_name="MangaRecap",
        directory_channel_name="series-directory",
        default_youtube_url="",
        check_interval_minutes=60,
        log_level="INFO",
        auto_sync_on_start=False,
        mcp_token_generated=False,
    )


async def main() -> None:
    print("sources:", [s["name"] for s in list_sources()])

    src = AsuraScansSource()
    chapters = await src.fetch_chapters(SERIES_URL)
    assert len(chapters) >= 10, f"expected chapter list, got {len(chapters)}"
    print(f"asura live parse: {len(chapters)} chapters; latest = {chapters[0].number} {chapters[0].title}")
    assert chapters[0].url.startswith("https://asurascans.com/comics/")

    with tempfile.TemporaryDirectory() as td:
        repo = Repo(Path(td) / "smoke.db")
        repo.init()
        repo.create_series(id="test-series", title="Test Series", source_site="asura", source_url=SERIES_URL)

        r1 = repo.ingest_chapters("test-series", [c.to_dict() for c in chapters])
        assert r1["baseline"] is True and r1["new"] == [] and len(r1["inserted"]) == len(chapters)
        print("baseline ingest: OK", len(r1["inserted"]))

        extra = {"number": "999", "title": "Brand New", "url": "https://example.com/ch/999"}
        r2 = repo.ingest_chapters("test-series", [extra])
        assert r2["baseline"] is False and len(r2["new"]) == 1
        assert repo.latest_chapter("test-series")["number"] == "999"
        repo.mark_chapters_announced([n["id"] for n in r2["new"]])
        print("new chapter ingest: OK")

        link, created = repo.upsert_youtube(
            "test-series", "https://youtu.be/dQw4w9WgXcQ", title="Ep 1", chapters_covered="Chapters 1-10"
        )
        assert created and link["chapters_covered"] == "Chapters 1-10"
        link2, created2 = repo.upsert_youtube(
            "test-series", "https://youtu.be/dQw4w9WgXcQ", title="Ep 1", chapters_covered="Chapters 1-12"
        )
        assert not created2 and link2["chapters_covered"] == "Chapters 1-12"
        print("youtube upsert: OK")

        repo.set_config("k", "v")
        assert repo.get_config("k") == "v"
        repo.close()

        settings = make_settings(Path(td) / "mcp.db")
        repo2 = Repo(settings.db_path)
        repo2.init()
        svc = BotService(settings, repo2)
        server = build_mcp(svc, settings)
        tools = await server.list_tools()
        names = sorted(t.name for t in tools)
        print(f"mcp tools ({len(names)}):", ", ".join(names))
        for required in (
            "create_series",
            "update_series",
            "delete_series",
            "add_youtube_link",
            "update_youtube_link",
            "remove_youtube_link",
            "check_latest_chapters",
            "list_series",
            "list_youtube_links",
            "post_embed",
            "sync_channels",
            "set_banner",
            "add_suggestion",
            "list_suggestions",
            "set_suggestion_status",
        ):
            assert required in names, f"missing tool {required}"
        app = build_http_app(server, settings)
        assert app is not None
        print("mcp http app build: OK")
        repo2.close()

    print("SMOKE TEST PASSED")


if __name__ == "__main__":
    asyncio.run(main())
