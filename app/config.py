from __future__ import annotations

import logging
import os
import secrets
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

log = logging.getLogger("mangarecap.config")


def _int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer, got {raw!r}") from exc


@dataclass(frozen=True)
class Settings:
    discord_token: str
    guild_id: int
    mcp_token: str
    mcp_host: str
    mcp_port: int
    db_path: Path
    category_name: str
    directory_channel_name: str
    default_youtube_url: str
    check_interval_minutes: int
    log_level: str
    auto_sync_on_start: bool
    mcp_token_generated: bool = False
    read_only_channels: bool = True
    access_role_id: int | None = None
    announce_role_id: int | None = None


def load_settings() -> Settings:
    token = (os.getenv("DISCORD_TOKEN") or "").strip()
    if not token:
        raise RuntimeError(
            "DISCORD_TOKEN is missing. Copy .env.example to .env and fill in the bot token "
            "(see README.md -> 'Discord bot setup')."
        )
    guild_id = _int("DISCORD_GUILD_ID", 0)
    if guild_id <= 0:
        raise RuntimeError("DISCORD_GUILD_ID is missing or not a positive integer.")

    mcp_token = (os.getenv("MCP_TOKEN") or "").strip()
    generated = False
    if not mcp_token:
        mcp_token = secrets.token_urlsafe(32)
        generated = True

    db_path = Path(os.getenv("DB_PATH") or (ROOT / "data" / "bot.db"))
    if not db_path.is_absolute():
        db_path = ROOT / db_path

    settings = Settings(
        discord_token=token,
        guild_id=guild_id,
        mcp_token=mcp_token,
        mcp_host=(os.getenv("MCP_HOST") or "0.0.0.0").strip(),
        # FadeHost injects PORT (8080 on their platform); MCP_PORT wins if set.
        mcp_port=_int("MCP_PORT", _int("PORT", 8080)),
        db_path=db_path,
        category_name=(os.getenv("CATEGORY_NAME") or "MangaRecap").strip(),
        directory_channel_name=(os.getenv("DIRECTORY_CHANNEL_NAME") or "series-directory").strip(),
        default_youtube_url=(os.getenv("DEFAULT_YOUTUBE_URL") or "").strip(),
        check_interval_minutes=max(1, _int("CHECK_INTERVAL_MINUTES", 60)),
        log_level=(os.getenv("LOG_LEVEL") or "INFO").strip().upper(),
        auto_sync_on_start=(os.getenv("AUTO_SYNC_ON_START") or "1").strip() not in {"0", "false", "False", "no"},
        mcp_token_generated=generated,
        read_only_channels=(os.getenv("READ_ONLY_CHANNELS") or "1").strip() not in {"0", "false", "False", "no"},
        access_role_id=_int("ACCESS_ROLE_ID", 0) or None,
        announce_role_id=_int("ANNOUNCE_ROLE_ID", 0) or None,
    )
    if generated:
        log.warning("MCP_TOKEN was not set; generated an ephemeral token for this run: %s", mcp_token)
    return settings
