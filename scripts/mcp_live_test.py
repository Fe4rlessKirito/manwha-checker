"""Drive the running app's MCP endpoint over Streamable HTTP (local or remote).

Creates a fake series, exercises the tools end-to-end, and optionally deletes it.
Usage:
  python scripts/mcp_live_test.py                 # uses .env MCP_TOKEN, http://127.0.0.1:8000/mcp
  python scripts/mcp_live_test.py --url https://name.fadehost.app/mcp --token TOKEN
  python scripts/mcp_live_test.py --cleanup       # delete the fake series at the end
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent

ASURA_URL = "https://asurascans.com/comics/a-regressors-tale-of-cultivation"
COVER = "https://cdn.asurascans.com/asura-images/covers/a-regressors-tale-of-cultivation.0f6de5.webp"


def load_env() -> dict[str, str]:
    data: dict[str, str] = {}
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                data[k.strip()] = v.strip()
    data.update({k: v for k, v in os.environ.items() if k.startswith(("MCP_", "DISCORD_"))})
    return data


class MCP:
    def __init__(self, url: str, token: str):
        self.url = url
        self._id = 0
        self.client = httpx.Client(timeout=120)
        self.headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }

    def close(self) -> None:
        self.client.close()

    def _parse(self, resp: httpx.Response) -> dict:
        text = resp.text.strip()
        if text.startswith(("event:", "data:")):
            for line in text.splitlines():
                if line.startswith("data:"):
                    return json.loads(line[5:].strip())
        return resp.json() if text else {}

    def rpc(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        resp = self.client.post(
            self.url,
            json={"jsonrpc": "2.0", "id": self._id, "method": method, "params": params or {}},
            headers=self.headers,
        )
        if resp.status_code == 401:
            raise RuntimeError("401 unauthorized - check MCP_TOKEN")
        resp.raise_for_status()
        body = self._parse(resp)
        if "error" in body:
            raise RuntimeError(f"RPC error: {body['error']}")
        return body.get("result", {})

    def initialize(self) -> dict:
        res = self.rpc(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "mcp-live-test", "version": "1.0"},
            },
        )
        note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        self.client.post(self.url, json=note, headers=self.headers)
        return res

    def list_tools(self) -> list[str]:
        return [t["name"] for t in self.rpc("tools/list").get("tools", [])]

    def tool(self, name: str, arguments: dict | None = None):
        res = self.rpc("tools/call", {"name": name, "arguments": arguments or {}})
        texts = [c.get("text", "") for c in res.get("content", []) if c.get("type") == "text"]
        if res.get("isError"):
            raise RuntimeError(f"{name} failed: {texts[0][:600] if texts else res}")
        sc = res.get("structuredContent")
        if isinstance(sc, dict) and set(sc.keys()) == {"result"}:
            return sc["result"]
        if sc is not None:
            return sc
        parsed: list = []
        for t in texts:
            try:
                parsed.append(json.loads(t))
            except json.JSONDecodeError:
                parsed.append(t)
        if len(parsed) == 1:
            return parsed[0]
        return parsed


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=None)
    ap.add_argument("--token", default=None)
    ap.add_argument("--cleanup", action="store_true", help="Delete the fake series at the end")
    ap.add_argument("--title", default="Fake Manhwa: Test Arc")
    ap.add_argument("--slug", default="fake-manhwa-test")
    args = ap.parse_args()

    env = load_env()
    url = args.url or env.get("MCP_URL") or "http://127.0.0.1:8000/mcp"
    token = args.token or env.get("MCP_TOKEN") or ""
    if not token:
        raise SystemExit("MCP_TOKEN missing (pass --token or set it in .env)")

    mcp = MCP(url, token)
    try:
        init = mcp.initialize()
        info = init.get("serverInfo", {})
        print(f"initialize: {info.get('name')} | url: {url}")

        tools = mcp.list_tools()
        print(f"tools/list: {len(tools)} tools -> {', '.join(sorted(tools))}")

        try:
            view = mcp.tool(
                "create_series",
                {
                    "title": args.title,
                    "slug": args.slug,
                    "description": "Temporary test series created by the MCP live test.",
                    "source_site": "asura",
                    "source_url": ASURA_URL,
                    "cover_url": COVER,
                    "banner_url": COVER,
                    "aliases": ["fake test", "fakey"],
                },
            )
            print(f"create_series: id={view['id']} | channel={view['channel_url']} | banner={view.get('banner_url')}")
        except RuntimeError as exc:
            if "already exists" not in str(exc) and "Error executing tool" not in str(exc):
                raise
            view = mcp.tool("get_series", {"series": args.slug})
            print(f"create_series: already exists -> id={view['id']} | channel={view['channel_url']}")

        got = mcp.tool("get_series", {"series": "fake test"})
        print(f"get_series('fake test'): id={got['id']} | channel_id={got['channel_id']}")

        yt = mcp.tool(
            "add_youtube_link",
            {
                "series": "fake test",
                "video_url": "https://youtu.be/dQw4w9WgXcQ",
                "title": "Fake Manhwa — Full Recap",
                "chapters_covered": "Chapters 1–10",
                "description": "Test upload from the MCP live test.",
            },
        )
        print(
            f"add_youtube_link: created={yt['created']} | id={yt['link']['id']} "
            f"| chapters={yt['link']['chapters_covered']} | thumb={yt['link']['thumbnail_url']}"
        )

        chk = mcp.tool("check_latest_chapters", {"series": "fake test"})
        print(
            f"check_latest_chapters: fetched={chk.get('fetched')} baseline={chk.get('baseline')} "
            f"new={len(chk.get('new') or [])} latest={chk.get('latest', {}).get('number')} "
            f"{chk.get('latest', {}).get('title')}"
        )
        if chk.get("error"):
            print("  check error:", chk["error"])

        chapters = mcp.tool("list_chapters", {"series": "fake test", "limit": 3})
        print("list_chapters(top3):", [f"{c.get('number')} {c.get('title')}" for c in chapters])

        upd = mcp.tool(
            "update_youtube_link",
            {"series": "fake test", "video_url": "https://youtu.be/dQw4w9WgXcQ", "chapters_covered": "Chapters 1–42"},
        )
        print(f"update_youtube_link: chapters={upd['chapters_covered']}")

        links = mcp.tool("list_youtube_links", {"series": "fake test"})
        print(f"list_youtube_links: {len(links)} link(s)")

        banner = mcp.tool(
            "set_banner",
            {
                "series": "fake test",
                "banner_panels": [
                    COVER,
                    "https://cdn.asurascans.com/asura-images/banners/a-regressors-tale-of-cultivation.jpg",
                ],
            },
        )
        print(f"set_banner(panels): panels={len(banner.get('banner_panels') or [])} | banner_url={banner.get('banner_url')!r}")

        posted = mcp.tool(
            "post_embed",
            {
                "series": "fake test",
                "title": "MCP test embed",
                "description": "If you can read this, the MCP post_embed tool works.",
                "fields": [{"name": "Source", "value": "MCP live test"}],
                "color": "brand",
            },
        )
        print(f"post_embed: message_id={posted['message_id']} channel_id={posted['channel_id']}")

        status = mcp.tool("get_status")
        print(f"get_status: series={status['series_count']} channels={status['channel_count']} bot_ready={status['bot_ready']}")

        if args.cleanup:
            deleted = mcp.tool("delete_series", {"series": "fake test", "delete_channel": True})
            print(f"delete_series: {deleted}")
            print("cleanup done: fake series channel/thread removed, directory refreshed")
        else:
            print("fake series left in place (pass --cleanup to delete it)")

        print("MCP LIVE TEST PASSED")
    finally:
        mcp.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"MCP LIVE TEST FAILED: {exc}", file=sys.stderr)
        raise SystemExit(1)
