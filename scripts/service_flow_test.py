"""Service flow test with fake Discord objects (no token needed).

Exercises: create_series -> channel/directory/hub -> check_latest_chapters (live) ->
add/update/remove_youtube_link -> post_embed -> sync_channels.

Run:  .venv\\Scripts\\python.exe scripts\\service_flow_test.py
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
from app.service import BotService  # noqa: E402

SERIES_URL = "https://asurascans.com/comics/a-regressors-tale-of-cultivation"
_ids = iter(range(1000, 9999))


class FakeMessage:
    def __init__(self, embed=None, embeds=None, view=None):
        self.id = next(_ids)
        self.embeds = list(embeds) if embeds else ([embed] if embed is not None else [])
        self.embed = self.embeds[0] if self.embeds else None
        self.view = view
        self.components = view.to_components() if view is not None else []
        self.edits = []
        self.pinned = False
        self.deleted = False
        self.type = None

    async def edit(self, embed=None, embeds=None, view=None, attachments=None, **kwargs):
        if embeds is not None:
            self.embeds = list(embeds)
            self.embed = self.embeds[0] if self.embeds else None
        elif embed is not None:
            self.embeds = [embed]
            self.embed = embed
        if view is not None:
            self.view = view
            self.components = view.to_components()
            self.embeds = []
            self.embed = None
        self.edits.append(embed)
        return self

    async def pin(self, reason=None):
        self.pinned = True

    async def delete(self):
        self.deleted = True
        return self


class FakeThread:
    def __init__(self, name):
        self.id = next(_ids)
        self.name = name
        self.archived = False
        self.sent = []

    async def send(self, embed=None, **kwargs):
        msg = FakeMessage(embed)
        self.sent.append(msg)
        return msg

    async def edit(self, **kwargs):
        if "archived" in kwargs:
            self.archived = kwargs["archived"]
        return self


class FakeChannel:
    def __init__(self, name, channel_id):
        self.name = name
        self.id = channel_id
        self.sent = []
        self.messages = {}
        self.threads = []

    async def create_thread(self, name, type=None, auto_archive_duration=None, reason=None):
        th = FakeThread(name)
        self.threads.append(th)
        return th

    async def send(self, embed=None, embeds=None, files=None, view=None, **kwargs):
        msg = FakeMessage(embed=embed, embeds=embeds, view=view)
        self.sent.append(msg)
        self.messages[msg.id] = msg
        return msg

    async def fetch_message(self, mid):
        if mid in self.messages:
            return self.messages[mid]
        raise ValueError("fake not found")

    async def pins(self):
        return [m for m in self.sent if m.pinned and not m.deleted]

    def history(self, limit=50):
        async def gen():
            for m in reversed(self.sent):
                if not m.deleted:
                    yield m

        return gen()

    def live(self):
        return [m for m in self.sent if not m.deleted]


class FakeGuild:
    def __init__(self, guild_id, channels=None):
        self.id = guild_id
        self.text_channels = list(channels or [])
        self.channels = self.text_channels
        self.roles = []

    def get_thread(self, tid):
        return None

    async def fetch_channel(self, cid):
        raise ValueError("fake not found")


def view_parts(view):
    """Flatten a Components V2 LayoutView: (all text joined, [media urls in order])."""
    texts: list[str] = []
    media: list[str] = []

    def walk(node):
        if isinstance(node, dict):
            t = node.get("type")
            if t == 10:
                texts.append(node.get("content", ""))
            elif t == 12:
                for it in node.get("items") or []:
                    url = (it.get("media") or {}).get("url")
                    if url:
                        media.append(url)
            for c in node.get("components") or []:
                walk(c)
        elif isinstance(node, list):
            for c in node:
                walk(c)

    walk(view.to_components())
    return "\n".join(texts), media


async def main() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        settings = Settings(
            discord_token="dummy",
            guild_id=42,
            mcp_token="t",
            mcp_host="127.0.0.1",
            mcp_port=8000,
            db_path=Path(td) / "flow.db",
            category_name="MangaRecap",
            directory_channel_name="series-directory",
            default_youtube_url="https://youtube.com/@retoldinink",
            check_interval_minutes=60,
            log_level="WARNING",
            auto_sync_on_start=False,
            mcp_token_generated=False,
        )
        repo = Repo(settings.db_path)
        repo.init()
        service = BotService(settings, repo)

        category = type("Cat", (), {"id": 111, "name": "MangaRecap"})()
        series_channels: dict[str, FakeChannel] = {}
        directory = FakeChannel("series-directory", 500)

        def fake_guild():
            return FakeGuild(settings.guild_id)

        async def fake_category():
            return category

        async def fake_series_channel(s, cat):
            ch = series_channels.get(s["id"])
            if ch is None:
                ch = FakeChannel(s["id"], next(_ids))
                series_channels[s["id"]] = ch
            repo.update_series(s["id"], channel_id=ch.id)
            s["channel_id"] = ch.id
            return ch

        async def fake_directory_channel(cat):
            return directory

        service._guild = fake_guild  # type: ignore[assignment]
        service._ensure_category = fake_category  # type: ignore[assignment]
        service._ensure_series_channel = fake_series_channel  # type: ignore[assignment]
        service._ensure_directory_channel = fake_directory_channel  # type: ignore[assignment]

        # 1. create series -> channel + hub + directory
        view = await service.create_series(
            "A Regressor's Tale of Cultivation",
            description="A regressor climbs the immortal path.",
            source_site="asura",
            source_url=SERIES_URL,
            aliases=["Regressor"],
            cover_url="https://cdn.asurascans.com/asura-images/covers/a-regressors-tale-of-cultivation.0f6de5.webp",
            banner_url="https://example.com/banner.png",
        )
        print("created:", view["id"], "| channel:", view["channel_url"], "| site:", view["source_site"])
        assert view["source_site"] == "asura"
        assert view["id"] == "a-regressors-tale-of-cultivation"
        assert view["channel_id"] == series_channels[view["id"]].id
        ch = series_channels[view["id"]]
        directory_msg = next(m for m in directory.sent if m.id == int(repo.get_config("directory_message_id")))
        d = directory_msg.embed.to_dict()
        assert "https://discord.com/channels/42/" in d["description"]
        assert "A Regressor" in d["description"]
        hub_msg0 = ch.sent[0]
        assert hub_msg0.view is not None and hub_msg0.embeds == []
        texts, media = view_parts(hub_msg0.view)
        assert media == ["https://example.com/banner.png"], media
        assert "# [A Regressor's Tale of Cultivation]" in texts
        assert "### Total Chapters: —" in texts and "### Covered Chapters:\n—" in texts
        assert len(ch.threads) == 1 and ch.threads[0].name == "chat"
        assert repo.get_config(f"chat_thread_id:{view['id']}") == str(ch.threads[0].id)
        assert len(ch.threads[0].sent) == 1 and "chat" in (ch.threads[0].sent[0].embed.to_dict().get("title") or "").lower()
        assert "Pull up a chair" in (ch.threads[0].sent[0].embed.to_dict().get("description") or "")
        print("directory embed + hub view (banner/title/stats) + chat thread: OK")

        # 2. live chapter check -> baseline, no alert spam
        res = await service.check_latest_chapters("Regressor")
        assert res["baseline"] is True and res["new"] == []
        latest = res["latest"]
        print("baseline:", res["fetched"], "chapters; latest:", latest["number"], latest["title"])
        assert latest["number"] and float(latest["number"]) >= 42
        hub_msg_obj = ch.messages[int(repo.get_config(f"hub_message_id:{view['id']}"))]
        texts, media = view_parts(hub_msg_obj.view)
        total_line = texts.split("### Total Chapters: ")[1].split("\n")[0]
        assert int(total_line) >= 42
        assert "### Covered Chapters:\n—" in texts
        assert not any(
            any((e.to_dict().get("title") or "").startswith("New chapter") for e in m.embeds)
            for m in ch.live()
        ), "baseline must not post a chapter alert"
        # edit-in-place: the original hub message is edited, never reposted/deleted/pinned
        assert ch.sent[0].deleted is False and ch.sent[0].pinned is False
        assert int(repo.get_config(f"hub_message_id:{view['id']}")) == hub_msg0.id
        assert hub_msg_obj.pinned is False, "hub must not be pinned"

        def is_hub(m):
            return getattr(m, "view", None) is not None and not m.embeds

        hubs_live = [m for m in ch.live() if is_hub(m)]
        assert len(hubs_live) == 1 and hubs_live[0].pinned is False
        print("hub edited in place (no repost, no pin): OK")

        # 3. youtube link -> alert embed + hub update + directory link
        yt = await service.add_youtube_link(
            "Regressor",
            "https://youtu.be/abc123XYZ",
            title="A Regressor's Tale of Cultivation — Full Recap",
            chapters_covered="Chapters 1–41",
            description="The complete story so far.",
        )
        assert yt["created"] is True
        assert ch.sent[-1].embed.to_dict()["color"] == 0xFF0033
        assert "Chapters 1–41" in str(ch.sent[-1].embed.to_dict())
        assert ch.sent[-1].embed.to_dict()["image"]["url"] == "https://i.ytimg.com/vi/abc123XYZ/hqdefault.jpg"
        assert "Watch on YouTube" not in (ch.sent[-1].embed.to_dict().get("description") or "")
        hub_msg_obj = ch.messages[int(repo.get_config(f"hub_message_id:{view['id']}"))]
        texts, media = view_parts(hub_msg_obj.view)
        assert media == ["https://example.com/banner.png", "https://i.ytimg.com/vi/abc123XYZ/hqdefault.jpg"], media
        assert "## [A Regressor's Tale of Cultivation — Full Recap](https://youtu.be/abc123XYZ)" in texts
        assert "**Chapters covered:** Chapters 1–41" in texts
        assert "### Covered Chapters:\n41 of " in texts and " chapters covered" in texts

        # 3a. a second, earlier-added video stays above the later one (upload order)
        await service.add_youtube_link(
            "Regressor", "https://youtu.be/zzz000ZZZ", title="Ep 0", chapters_covered="Chapters 1–5", announce=False
        )
        texts2, media2 = view_parts(ch.messages[int(repo.get_config(f"hub_message_id:{view['id']}"))].view)
        assert texts2.index("## [A Regressor's Tale of Cultivation — Full Recap]") < texts2.index("## [Ep 0]")
        await service.remove_youtube_link("Regressor", "https://youtu.be/zzz000ZZZ")
        directory_msg = directory.messages[int(repo.get_config("directory_message_id"))]
        assert "youtu.be/abc123XYZ" in directory_msg.embed.to_dict()["description"]
        print("youtube add + hub view (banner/covered/video cards/thumbs) + directory refresh: OK")

        # 3b. banner from panel URLs gets composed and attached
        composed = await service.set_banner(
            "Regressor",
            banner_panels=[
                "https://cdn.asurascans.com/asura-images/covers/a-regressors-tale-of-cultivation.0f6de5.webp",
                "https://cdn.asurascans.com/asura-images/banners/a-regressors-tale-of-cultivation.jpg",
            ],
        )
        assert composed["banner_panels"] and composed["banner_url"] == ""
        banner_dir = settings.db_path.parent / "banners"
        pngs = list(banner_dir.glob("*.png"))
        assert len(pngs) == 1 and pngs[0].stat().st_size > 1000
        from PIL import Image

        assert Image.open(pngs[0]).size == (1280, 800)
        _, media_b = view_parts(ch.messages[int(repo.get_config(f"hub_message_id:{view['id']}"))].view)
        assert media_b[0] == "attachment://banner.png", media_b
        print("banner composition from panels: OK", pngs[0].name, "1280x800")
        await service.set_banner("Regressor", banner_url="https://example.com/banner.png")

        # 4. update + list + remove
        upd = await service.update_youtube_link("Regressor", "https://youtu.be/abc123XYZ", chapters_covered="Chapters 1–42")
        assert upd["chapters_covered"] == "Chapters 1–42"
        assert len(service.list_youtube_links("Regressor")) == 1
        rm = await service.remove_youtube_link("Regressor", "https://youtu.be/abc123XYZ")
        assert rm["removed"] is True
        print("youtube update/list/remove: OK")

        # 5. custom embed
        posted = await service.post_embed(
            "Regressor",
            "Channel update",
            "New recap is coming.",
            fields=[{"name": "When", "value": "Friday"}],
            color="#ff0000",
        )
        assert posted["message_id"] in ch.messages
        assert ch.messages[posted["message_id"]].embed.to_dict()["color"] == 0xFF0000
        print("post_embed: OK")

        # 6. new chapter announcement path (fake source returns a new chapter after baseline)
        import json

        import app.service as service_module
        from app.sources import ChapterInfo

        class FakeSource:
            name = "fake"
            label = "fake"

            async def fetch_chapters(self, url):
                return [
                    ChapterInfo(number="44", title="Another", url="https://asurascans.com/x/44"),
                    ChapterInfo(
                        number="42",
                        title="Qi Refining Stage (1)",
                        url="https://asurascans.com/comics/a-regressors-tale-of-cultivation-a2cee785/chapter/42",
                    ),
                ]

        def alerts():
            return [
                m for m in ch.live()
                if any((e.to_dict().get("title") or "").startswith("New chapter") for e in m.embeds)
            ]

        real_get_source = service_module.get_source
        service_module.get_source = lambda site, url: FakeSource()
        try:
            res2 = await service.check_latest_chapters("Regressor")
            assert len(res2["new"]) == 1 and res2["new"][0]["number"] == "44"
            assert len(alerts()) == 1, "should post one chapter alert embed"
            alert = alerts()[0].embed.to_dict()
            assert "https://asurascans.com/x/44" in json.dumps(alert)
            res3 = await service.check_latest_chapters("Regressor")
            assert res3["new"] == [] and len(alerts()) == 1, "must not re-announce"
            live_hubs = [m for m in ch.live() if is_hub(m)]
            assert len(live_hubs) == 1, "only one live hub at a time"
            print("new chapter alert + no-repeat + single live hub: OK")
        finally:
            service_module.get_source = real_get_source

        # 6b. orphan/duplicate pinned embeds with the marker are cleaned up on refresh
        dup = await ch.send(view=ch.messages[int(repo.get_config(f"hub_message_id:{view['id']}"))].view)
        await dup.pin()
        # the real hub message is tracked; dup is not. Next refresh must delete dup.
        await service.sync_channels()
        assert dup.deleted is True, "duplicate pinned hub should be removed on refresh"
        directory_dups = [m for m in directory.sent if not m.deleted]
        assert len(directory_dups) == 1, "only one live directory embed"
        print("duplicate pinned embed cleanup: OK")

        # 7. sync + status
        sync = await service.sync_channels()
        assert sync["directory_channel_id"] == directory.id
        st = service.status()
        assert st["series_count"] == 1 and st["bot_ready"] is False
        print("sync + status: OK")

        # 8. with a #new-videos feed present, the alert goes there only (hub already lists the video)
        feed = FakeChannel("new-videos", 9009)
        service._guild = lambda: FakeGuild(settings.guild_id, [feed])  # type: ignore
        await service.add_youtube_link(
            "Regressor", "https://youtu.be/feedtestXYZ", title="Feed Test", chapters_covered="Chapters 42", announce=True
        )
        assert any(e.to_dict().get("title") == "Feed Test" for m in feed.sent for e in m.embeds), "alert must land in #new-videos"
        assert not any(e.to_dict().get("title") == "Feed Test" for m in ch.sent for e in m.embeds), "series channel must stay alert-free"
        print("alert routes to #new-videos only: OK")
        # 8. validation errors
        try:
            await service.create_series("A Regressor's Tale of Cultivation")
            raise AssertionError("duplicate should fail")
        except ValueError:
            pass
        try:
            await service.get_series("nope")
            raise AssertionError("unknown should fail")
        except ValueError:
            pass
        print("validation: OK")

        repo.close()
    print("SERVICE FLOW TEST PASSED")


if __name__ == "__main__":
    asyncio.run(main())
