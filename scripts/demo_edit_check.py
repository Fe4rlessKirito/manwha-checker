"""Small helper for the live demo: edit one video's chapters through the local MCP endpoint."""

import sys

sys.path.insert(0, "scripts")
from mcp_live_test import MCP, load_env  # noqa: E402

env = load_env()
m = MCP("http://127.0.0.1:8000/mcp", env["MCP_TOKEN"])
m.initialize()
res = m.tool(
    "update_youtube_link",
    {"series": "fake-manhwa-test", "video_url": "https://youtu.be/dQw4w9WgXcQ", "chapters_covered": "Chapters 1\u201325"},
)
print("update:", res["chapters_covered"], "| created:", res.get("video_url"))
m.close()
