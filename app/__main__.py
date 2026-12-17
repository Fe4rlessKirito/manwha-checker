from __future__ import annotations

import asyncio
import logging
import sys

import uvicorn

from .config import load_settings
from .db import Repo
from .discord_bot import MangaBot
from .mcp_server import build_http_app, build_mcp
from .service import BotService

log = logging.getLogger("mangarecap")


async def amain() -> None:
    settings = load_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    repo = Repo(settings.db_path)
    repo.init()
    service = BotService(settings, repo)
    bot = MangaBot(settings, repo, service)
    service.bot = bot

    mcp = build_mcp(service, settings)
    app = build_http_app(mcp, settings)

    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=settings.mcp_host,
            port=settings.mcp_port,
            log_level=settings.log_level.lower(),
            lifespan="on",
            access_log=False,
        )
    )

    log.info("Discord bot starting; MCP endpoint: http://%s:%s/mcp (Bearer auth)", settings.mcp_host, settings.mcp_port)
    if settings.mcp_token_generated:
        log.warning("Ephemeral MCP_TOKEN: %s", settings.mcp_token)

    async def run_bot() -> None:
        try:
            await bot.start(settings.discord_token, reconnect=True)
        finally:
            server.should_exit = True

    async def run_http() -> None:
        await server.serve()

    tasks = [
        asyncio.create_task(run_bot(), name="discord-bot"),
        asyncio.create_task(run_http(), name="mcp-http"),
    ]
    done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    for task in pending:
        task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)
    for task in done:
        if not task.cancelled() and task.exception() is not None:
            log.error("Task %s stopped with error: %r", task.get_name(), task.exception())

    await bot.close()
    repo.close()


def main() -> None:
    try:
        asyncio.run(amain())
    except KeyboardInterrupt:
        pass
    except RuntimeError as exc:
        # config/startup failure: keep it readable on hosting panels
        print(f"startup error: {exc}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
