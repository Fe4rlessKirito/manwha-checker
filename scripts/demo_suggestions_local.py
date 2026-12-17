"""Local suggestions demo: runs the bot WITHOUT startup channel sync (so it can't touch the hosted bot's
directory/hubs), seeds a few suggestions through the real service code, flips one to Recapping, then stays
online for N seconds so reactions on the list update live.

Usage: python scripts/demo_suggestions_local.py [seconds_to_stay_online]
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
try:  # Windows consoles/files default to cp1252; emojis in logs would raise otherwise
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from app.config import load_settings  # noqa: E402
from app.db import Repo  # noqa: E402
from app.discord_bot import MangaBot  # noqa: E402
from app.service import BotService  # noqa: E402

DEMO = [
    dict(
        title="Solo Leveling",
        site="asura",
        kind="Manhwa",
        url="https://asurascans.com/comics/solo-leveling",
        note="Classic gateway manhwa — easy pick for new viewers.",
    ),
    dict(
        title="Nano Machine",
        site="weebcentral",
        kind="Manhwa",
        url="https://weebcentral.com/series/01J76XYDT7H7ANER8KJG5R9SJV/Nano-Machine",
        note="Martial arts + regression + a very fun protagonist.",
    ),
    dict(
        title="The Beginning After The End",
        site="mangasushi",
        kind="Manhwa",
        url="https://mangasushi.org/manga/the-beginning-after-the-end/",
        note="Long-running isekai favourite.",
    ),
]


async def main() -> None:
    stay = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    settings = replace(load_settings(), auto_sync_on_start=False, check_interval_minutes=99999)
    repo = Repo(settings.db_path)
    repo.init()
    service = BotService(settings, repo)
    bot = MangaBot(settings, repo, service)
    service.bot = bot

    async def demo() -> None:
        for _ in range(400):
            if bot.user is not None and bot.get_guild(settings.guild_id) is not None:
                break
            await asyncio.sleep(0.5)
        await asyncio.sleep(2)
        try:
            for d in DEMO:
                if any(s["title"].casefold() == d["title"].casefold() for s in repo.list_suggestions()):
                    print("already suggested:", d["title"])
                    continue
                res = await service.create_suggestion(**d)
                print("added:", d["title"], "|", res.get("emoji"), "| duplicate:", res.get("duplicate"))
            await service.set_suggestion_status("Nano Machine", "Recapping")
            print("status: Nano Machine -> Recapping")
        except Exception as exc:  # noqa: BLE001
            print("demo error:", repr(exc))
        print(f"staying online {stay}s for live reaction votes")
        await asyncio.sleep(stay)
        await bot.close()

    task = asyncio.create_task(demo())
    try:
        await bot.start(settings.discord_token)
    finally:
        task.cancel()


if __name__ == "__main__":
    asyncio.run(main())
