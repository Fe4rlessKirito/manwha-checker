"""Suggestions flow test with fake Discord objects (no token, no network).

Covers: add + dedupe, 10-per-page overflow, vote counts from reactions, page rebuild,
archive refresh, Recapping status + production update ping, list_suggestions filters.

Run:  .venv\\Scripts\\python.exe scripts\\suggestions_flow_test.py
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
from app.service import BotService, SUGGESTION_EMOJIS  # noqa: E402

_ids = iter(range(5000, 9999))


class Reaction:
    def __init__(self, emoji, count):
        self.emoji = emoji
        self.count = count

    def __str__(self):
        return self.emoji


class FakeMessage:
    def __init__(self, embed=None, embeds=None):
        self.id = next(_ids)
        self.embeds = list(embeds) if embeds else ([embed] if embed is not None else [])
        self.embed = self.embeds[0] if self.embeds else None
        self.reactions: list[Reaction] = []
        self.edits = 0

    async def edit(self, embed=None, embeds=None, **kw):
        if embeds is not None:
            self.embeds = list(embeds)
        elif embed is not None:
            self.embeds = [embed]
        self.embed = self.embeds[0] if self.embeds else None
        self.edits += 1
        return self

    async def add_reaction(self, emoji):
        self.reactions.append(Reaction(emoji, 1))  # the bot's seed
        return self

    def vote(self, emoji, count):
        """simulate `count` human votes on emoji."""
        for r in self.reactions:
            if str(r.emoji) == emoji:
                r.count = 1 + count
                return
        self.reactions.append(Reaction(emoji, 1 + count))


class FakeChannel:
    def __init__(self, name, cid):
        self.name = name
        self.id = cid
        self.sent: list[FakeMessage] = []
        self.messages: dict[int, FakeMessage] = {}

    async def send(self, embed=None, embeds=None, files=None, view=None, **kw):
        msg = FakeMessage(embed=embed, embeds=embeds)
        self.sent.append(msg)
        self.messages[msg.id] = msg
        return msg

    async def fetch_message(self, mid):
        if mid in self.messages:
            return self.messages[mid]
        raise ValueError("fake not found")


class FakeGuild:
    def __init__(self, gid, channels):
        self.id = gid
        self.roles = []
        self.text_channels = channels
        self.channels = channels

    def get_channel(self, cid):
        return next((c for c in self.text_channels if c.id == cid), None)

    def get_member(self, uid):
        return None

    def get_role(self, rid):
        return None


async def main() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        settings = Settings(
            discord_token="dummy", guild_id=77, mcp_token="t", mcp_host="127.0.0.1", mcp_port=1,
            db_path=Path(td) / "sug.db", category_name="C", directory_channel_name="d",
            default_youtube_url="", check_interval_minutes=60, log_level="WARNING", auto_sync_on_start=False,
        )
        repo = Repo(settings.db_path)
        repo.init()
        suggestions = FakeChannel("series-suggestions", 9001)
        archive = FakeChannel("suggestion-archive", 9002)
        announcements = FakeChannel("announcements", 9003)
        guild = FakeGuild(settings.guild_id, [suggestions, archive, announcements])
        service = BotService(settings, repo)
        service._guild = lambda: guild  # type: ignore[assignment]

        # 1. add first suggestion
        r1 = await service.create_suggestion("Solo Leveling", site="asura", kind="Manhwa", url="https://asurascans.com/x", note="peak", author_name="tester")
        assert r1["duplicate"] is False and r1["emoji"] == SUGGESTION_EMOJIS[0] and r1["page"] == 1 and r1["slot"] == 1
        assert len(suggestions.sent) == 1
        page_msg = suggestions.sent[0]
        desc = page_msg.embed.to_dict()["description"]
        assert "1️⃣ **Solo Leveling** — 0 votes" in desc, desc
        assert str(page_msg.reactions[0].emoji) == SUGGESTION_EMOJIS[0]
        assert "Solo Leveling" in archive.sent[0].embed.to_dict()["description"]
        print("add + seed reaction + archive: OK")

        # 2. duplicate -> same entry, no new message, points at the emoji
        dup = await service.create_suggestion("solo leveling ", author_name="other")
        assert dup["duplicate"] is True and dup["emoji"] == SUGGESTION_EMOJIS[0] and len(suggestions.sent) == 1
        print("dedupe: OK")

        # 3. votes: 2 human votes on slot 0 -> 2 votes (bot seed not counted)
        page_msg.vote(SUGGESTION_EMOJIS[0], 2)
        await service._rebuild_suggestion_page(0)
        desc = suggestions.messages[int(repo.get_config("suggestion_page_msg:0"))].embed.to_dict()["description"]
        assert "1️⃣ **Solo Leveling** — 2 votes" in desc, desc
        rows = await service.list_suggestions()
        assert rows[0]["title"] == "Solo Leveling" and rows[0]["votes"] == 2
        print("vote counts from reactions: OK")

        # 4. fill page 1 (10 slots), 11th rolls over to page 2 with emoji reset
        for i in range(2, 11):
            r = await service.create_suggestion(f"Series {i}", author_name="tester")
            assert r["page"] == 1 and r["slot"] == i and r["emoji"] == SUGGESTION_EMOJIS[i - 1]
        assert len(suggestions.sent) == 1
        r11 = await service.create_suggestion("Series 11", author_name="tester")
        assert r11["page"] == 2 and r11["slot"] == 1 and r11["emoji"] == SUGGESTION_EMOJIS[0]
        assert len(suggestions.sent) == 2
        assert suggestions.sent[1].embed.to_dict()["title"] == "Series Suggestions (2)"
        print("10 per page + overflow to page 2: OK")

        # 5. status -> Recapping: list line, archive, production update posted once
        upd = await service.set_suggestion_status("Solo Leveling", "Recapping")
        assert upd["status"] == "Recapping"
        desc = suggestions.messages[int(repo.get_config("suggestion_page_msg:0"))].embed.to_dict()["description"]
        assert "1️⃣ **Solo Leveling** — 2 votes · Recapping" in desc, desc
        assert "Recapping" in archive.sent[-1].embed.to_dict()["description"]
        assert len(announcements.sent) == 1
        ann = announcements.sent[0].embed.to_dict()
        assert ann["title"] == "Now in production: Solo Leveling" and "tester" in ann["description"]
        await service.set_suggestion_status("Solo Leveling", "Recapping")
        assert len(announcements.sent) == 1, "production update must post once"
        only = await service.list_suggestions(status="Recapping")
        assert [x["title"] for x in only] == ["Solo Leveling"]
        assert await service.list_suggestions(status="New") and len(await service.list_suggestions(status="New")) == 10
        print("Recapping status + production update + filters: OK")

        # 6. invalid status rejected
        try:
            await service.set_suggestion_status("Solo Leveling", "Done")
            raise AssertionError("should reject unknown status")
        except ValueError:
            pass
        print("validation: OK")
        repo.close()
    print("SUGGESTIONS FLOW TEST PASSED")


if __name__ == "__main__":
    asyncio.run(main())
