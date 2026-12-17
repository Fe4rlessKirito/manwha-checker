"""Create (or refresh) a visible demo series through the local MCP endpoint so the hub layout can be inspected in Discord.

Leaves the series in place (does not clean up). Run the app first:
  python -m app
then:
  python scripts/demo_fake_series.py
Remove it later with:
  python scripts/demo_fake_series.py --delete
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from mcp_live_test import ASURA_URL, COVER, MCP, load_env  # noqa: E402

BANNER = "https://cdn.asurascans.com/asura-images/banners/a-regressors-tale-of-cultivation.jpg"
SLUG = "fake-manhwa-test"

VIDEOS = [
    {
        "video_url": "https://youtu.be/dQw4w9WgXcQ",
        "title": "Fake Manhwa — Full Recap (Part 1)",
        "chapters_covered": "Chapters 1–20",
    },
    {
        "video_url": "https://youtu.be/9bZkp7q19f0",
        "title": "Fake Manhwa — Full Recap (Part 2)",
        "chapters_covered": "Chapters 21–42",
    },
    {
        "video_url": "https://youtu.be/kJQP7kiw5Fk",
        "title": "Fake Manhwa — Best Moments Short",
        "chapters_covered": "Chapters 5, 12–14",
    },
]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--delete", action="store_true", help="Delete the demo series instead of creating it")
    ap.add_argument("--url", default=None)
    ap.add_argument("--token", default=None)
    args = ap.parse_args()

    env = load_env()
    mcp = MCP(args.url or env.get("MCP_URL") or "http://127.0.0.1:8000/mcp", args.token or env.get("MCP_TOKEN") or "")
    try:
        mcp.initialize()
        if args.delete:
            try:
                print(mcp.tool("delete_series", {"series": SLUG, "delete_channel": True}))
            except RuntimeError as exc:
                print("delete:", exc)
            return

        # start clean if it already exists
        try:
            mcp.tool("delete_series", {"series": SLUG, "delete_channel": True})
            print("removed previous demo series")
        except RuntimeError:
            pass

        series = mcp.tool(
            "create_series",
            {
                "title": "Fake Manhwa: Test Arc",
                "slug": SLUG,
                "description": "Demo series showing the hub layout: banner, title, total/covered chapters, and video cards.",
                "source_site": "asura",
                "source_url": ASURA_URL,
                "cover_url": COVER,
                "banner_panels": [COVER, BANNER, COVER],
                "aliases": ["fake test", "fakey"],
            },
        )
        print("series:", series["id"], "| channel:", series["channel_url"])

        chk = mcp.tool("check_latest_chapters", {"series": SLUG})
        print("chapters:", chk.get("fetched"), "| baseline:", chk.get("baseline"), "| latest:", (chk.get("latest") or {}).get("number"))

        for v in VIDEOS:
            res = mcp.tool("add_youtube_link", {"series": SLUG, **v, "announce": False})
            print("video:", v["title"], "| thumb:", res["link"]["thumbnail_url"])

        got = mcp.tool("get_series", {"series": SLUG})
        print("banner_panels:", len(got.get("banner_panels") or []), "| banner_url:", repr(got.get("banner_url")))
        print(json.dumps({"hub": {"channel": got["channel_url"], "youtube": len(got["youtube_links"]), "chapters": got["chapter_count"]}}, indent=1))
        print("demo series left in place — inspect #fake-manhwa-test in Discord")
    finally:
        mcp.close()


if __name__ == "__main__":
    main()
