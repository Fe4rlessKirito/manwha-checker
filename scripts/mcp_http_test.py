"""End-to-end check of the MCP Streamable HTTP endpoint (no Discord connection needed).

Run:  .venv\\Scripts\\python.exe scripts\\mcp_http_test.py
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import socket  # noqa: E402

import httpx  # noqa: E402
import uvicorn  # noqa: E402

from app.config import Settings  # noqa: E402
from app.db import Repo  # noqa: E402
from app.mcp_server import build_http_app, build_mcp  # noqa: E402
from app.service import BotService  # noqa: E402

TOKEN = "test-token"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


PORT = free_port()
BASE = f"http://127.0.0.1:{PORT}"


def parse(resp: httpx.Response) -> dict:
    text = resp.text.strip()
    if text.startswith("event:") or text.startswith("data:"):
        for line in text.splitlines():
            if line.startswith("data:"):
                return json.loads(line[5:].strip())
    return resp.json()


async def main() -> None:
    settings = Settings(
        discord_token="dummy",
        guild_id=1,
        mcp_token=TOKEN,
        mcp_host="127.0.0.1",
        mcp_port=PORT,
        db_path=Path(tempfile.mkdtemp()) / "mcp_http.db",
        category_name="MangaRecap",
        directory_channel_name="series-directory",
        default_youtube_url="",
        check_interval_minutes=60,
        log_level="WARNING",
        auto_sync_on_start=False,
        mcp_token_generated=False,
    )
    repo = Repo(settings.db_path)
    repo.init()
    service = BotService(settings, repo)
    server = build_mcp(service, settings)
    app = build_http_app(server, settings)

    uv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning", lifespan="on", access_log=False))
    task = asyncio.create_task(uv.serve())
    for _ in range(100):
        if uv.started:
            break
        await asyncio.sleep(0.05)
    assert uv.started, "uvicorn did not start"

    headers = {
        "Authorization": f"Bearer {TOKEN}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.get(BASE + "/health")
            print("health:", r.status_code, r.json())
            assert r.status_code == 200

            r = await c.post(BASE + "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
            print("no-auth:", r.status_code)
            assert r.status_code == 401

            init = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "smoke", "version": "0.1"},
                },
            }
            r = await c.post(BASE + "/mcp", json=init, headers=headers)
            body = parse(r)
            print("initialize:", r.status_code, "server =", body.get("result", {}).get("serverInfo"))
            assert r.status_code == 200 and "result" in body

            note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
            r = await c.post(BASE + "/mcp", json=note, headers=headers)
            print("initialized notification:", r.status_code)

            r = await c.post(BASE + "/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, headers=headers)
            body = parse(r)
            names = [t["name"] for t in body.get("result", {}).get("tools", [])]
            print("tools/list:", r.status_code, len(names), "tools")
            assert "create_series" in names and "add_youtube_link" in names

            r = await c.post(
                BASE + "/mcp",
                json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_sources", "arguments": {}}},
                headers=headers,
            )
            body = parse(r)
            print("tools/call list_sources:", r.status_code, json.dumps(body)[:260])
            assert body.get("result", {}).get("isError") is not True

            r = await c.post(
                BASE + "/mcp",
                json={"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "get_status", "arguments": {}}},
                headers=headers,
            )
            body = parse(r)
            print("tools/call get_status:", json.dumps(body)[:300])
    finally:
        uv.should_exit = True
        await task
        repo.close()
    print("MCP HTTP TEST PASSED")


if __name__ == "__main__":
    asyncio.run(main())
