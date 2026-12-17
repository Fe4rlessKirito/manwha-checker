from __future__ import annotations

import logging
from typing import Any

import discord
from discord import app_commands

from . import embeds
from .config import Settings
from .db import Repo
from .service import BotService, _chapter_label

log = logging.getLogger("mangarecap.bot")


class MangaBot(discord.Client):
    def __init__(self, settings: Settings, repo: Repo, service: BotService):
        intents = discord.Intents.default()
        super().__init__(intents=intents)
        self.settings = settings
        self.repo = repo
        self.service = service
        self._guild_commands_synced = False
        self.tree = app_commands.CommandTree(self)
        self.tree.on_error = self._on_tree_error  # type: ignore[assignment]
        self._register_commands()

    async def on_ready(self) -> None:
        log.info("Logged in as %s (id=%s); guilds=%d", self.user, getattr(self.user, "id", "?"), len(self.guilds))
        if not self._guild_commands_synced:
            guild = self.get_guild(self.settings.guild_id)
            try:
                if guild is not None:
                    await self.tree.sync(guild=guild)
                    self._guild_commands_synced = True
                    log.info("Slash commands synced to guild %s", guild.id)
            except Exception:
                log.exception("Slash command sync failed")
        if self.settings.auto_sync_on_start:
            try:
                result = await self.service.sync_channels()
                log.info("Startup sync complete: %d series channel(s)", len(result.get("series", [])))
            except Exception:
                log.exception("Startup sync failed (check bot permissions / GUILD_ID)")
        self.service.start_background_checks()

    async def _on_tree_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
        log.exception("Slash command error", exc_info=error)
        embed = embeds.build("Command failed", str(getattr(error, "original", error)), color=embeds.WARNING)
        try:
            if interaction.response.is_done():
                await interaction.followup.send(embed=embed, ephemeral=True)
            else:
                await interaction.response.send_message(embed=embed, ephemeral=True)
        except Exception:
            pass

    def _register_commands(self) -> None:
        tree = self.tree
        service = self.service

        @tree.command(name="series", description="List every series and its channel link")
        async def series_cmd(interaction: discord.Interaction) -> None:
            items = service.list_series()
            if not items:
                embed = embeds.build("Series Directory", "No series registered yet.", color=embeds.BRAND)
            else:
                lines = []
                for s in items:
                    title = s["title"]
                    head = f"[**{title}**]({s['channel_url']})" if s["channel_url"] else f"**{title}**"
                    yt = s["youtube_links"]
                    tail = f" — {len(yt)} YouTube link(s)" if yt else ""
                    latest = s.get("latest_chapter")
                    if latest:
                        tail += f" · latest: {_chapter_label(latest)}"
                    lines.append(head + tail)
                embed = embeds.build(
                    "Series Directory",
                    "\n".join(lines),
                    color=embeds.BRAND,
                    footer=f"{len(items)} series",
                )
            await interaction.response.send_message(embed=embed)

        @tree.command(name="latest", description="Check a series for new chapters")
        @app_commands.describe(series="Series id, title, or alias")
        async def latest_cmd(interaction: discord.Interaction, series: str) -> None:
            await interaction.response.defer(thinking=True)
            try:
                res: dict[str, Any] = await service.check_latest_chapters(series)
            except Exception as exc:
                await interaction.followup.send(
                    embed=embeds.build("Chapter check failed", str(exc), color=embeds.WARNING)
                )
                return
            if res.get("error"):
                embed = embeds.build(
                    "Chapter check failed",
                    res["error"],
                    color=embeds.WARNING,
                    footer=str(res.get("series_id") or ""),
                )
            else:
                new = res.get("new") or []
                latest = res.get("latest") or {}
                if res.get("baseline"):
                    desc = f"Baseline recorded: {res.get('fetched', 0)} chapter(s) seen. Nothing announced yet."
                elif new:
                    desc = "\n".join(
                        f"[{_chapter_label(n)}]({n['url']})" if n.get("url") else f"**{_chapter_label(n)}**"
                        for n in new[:15]
                    )
                else:
                    desc = "No new chapters."
                embed = embeds.build(
                    f"Chapter check — {res.get('title', series)}",
                    desc,
                    color=embeds.SUCCESS,
                    footer=f"latest: {_chapter_label(latest)}" if latest else f"source: {res.get('source', '?')}",
                )
            await interaction.followup.send(embed=embed)

        @tree.command(name="youtube", description="List YouTube videos linked to a series")
        @app_commands.describe(series="Series id, title, or alias")
        async def youtube_cmd(interaction: discord.Interaction, series: str) -> None:
            try:
                s = service.get_series(series)
            except Exception as exc:
                await interaction.response.send_message(
                    embed=embeds.build("Unknown series", str(exc), color=embeds.WARNING), ephemeral=True
                )
                return
            yt = s["youtube_links"]
            if not yt:
                embed = embeds.build(f"YouTube — {s['title']}", "No YouTube links yet.", color=embeds.YOUTUBE)
            else:
                lines = []
                for y in yt[:15]:
                    title = y.get("title") or y["video_url"]
                    line = f"[{title}]({y['video_url']})"
                    if y.get("chapters_covered"):
                        line += f" — {y['chapters_covered']}"
                    lines.append(line)
                embed = embeds.build(f"YouTube — {s['title']}", "\n".join(lines), color=embeds.YOUTUBE)
            await interaction.response.send_message(embed=embed)
