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

# self-assignable roles via reactions in #pick-your-roles (emoji -> role name)
REACTION_ROLES: dict[str, str] = {
    "\U0001F3AC": "Video Pings",      # 🎬
    "\U0001F4D6": "Chapter Pings",    # 📖
    "\U0001F3A5": "Production Pings",  # 🎥
    "\U0001F648": "Spoilers",         # 🙈
}
ROLES_CHANNEL_NAME = "pick-your-roles"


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

    async def _sync_guild_commands(self) -> None:
        """Register the tree's global commands as guild commands (instant, no 1h global propagation).

        nb: CommandTree.sync(guild=...) only sends commands registered *with guild==guild*, so a tree of
        global commands would sync an empty list and wipe the guild commands. Push the full payload instead.
        """
        guild = self.get_guild(self.settings.guild_id)
        if guild is None:
            return
        payload = [cmd.to_dict(self.tree) for cmd in self.tree.get_commands()]
        try:
            synced = await self.http.bulk_upsert_guild_commands(self.application_id, guild.id, payload=payload)
            self._guild_commands_synced = True
            log.info(
                "Slash commands synced to guild %s (%s)",
                guild.id,
                ", ".join("/" + c.get("name", "?") for c in synced),
            )
        except Exception:
            log.exception("Slash command sync failed")

    async def on_ready(self) -> None:
        log.info("Logged in as %s (id=%s); guilds=%d", self.user, getattr(self.user, "id", "?"), len(self.guilds))
        if not self._guild_commands_synced:
            await self._sync_guild_commands()
        if self.settings.auto_sync_on_start:
            try:
                result = await self.service.sync_channels()
                log.info("Startup sync complete: %d series channel(s)", len(result.get("series", [])))
            except Exception:
                log.exception("Startup sync failed (check bot permissions / GUILD_ID)")
        self.service.start_background_checks()

    # -------------------------------------------------------- reaction roles
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        await self._apply_reaction_role(payload, add=True)
        await self.service.handle_suggestion_reaction(payload)

    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent) -> None:
        await self._apply_reaction_role(payload, add=False)
        await self.service.handle_suggestion_reaction(payload)

    async def _apply_reaction_role(self, payload: discord.RawReactionActionEvent, *, add: bool) -> None:
        try:
            if payload.guild_id != self.settings.guild_id:
                return
            if self.user is not None and payload.user_id == self.user.id:
                return
            guild = self.get_guild(payload.guild_id)
            if guild is None:
                return
            channel = guild.get_channel(payload.channel_id)
            if channel is None or getattr(channel, "name", None) != ROLES_CHANNEL_NAME:
                return
            emoji = getattr(payload.emoji, "name", None) or str(payload.emoji)
            role_name = REACTION_ROLES.get(emoji)
            if not role_name:
                return
            role = discord.utils.get(guild.roles, name=role_name)
            if role is None:
                return
            member = payload.member or guild.get_member(payload.user_id)
            if member is None:
                member = await guild.fetch_member(payload.user_id)
            if member is None or member.bot:
                return
            if add:
                if role not in member.roles:
                    await member.add_roles(role, reason="Self-assigned via reaction role")
                    log.info("Gave %s the %s role", member, role.name)
            else:
                if role in member.roles:
                    await member.remove_roles(role, reason="Self-assigned via reaction role removed")
                    log.info("Removed %s from %s", member, role.name)
        except discord.Forbidden:
            log.warning("Missing permission to update reaction role (bot role must sit above the ping roles)")
        except Exception:
            log.exception("Reaction role update failed")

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

        SITE_CHOICES = [
            app_commands.Choice(name="Asura Scans", value="asura"),
            app_commands.Choice(name="MangaSushi", value="mangasushi"),
            app_commands.Choice(name="WeebCentral", value="weebcentral"),
            app_commands.Choice(name="Other", value="other"),
        ]
        KIND_CHOICES = [
            app_commands.Choice(name="Manhwa", value="Manhwa"),
            app_commands.Choice(name="Manga", value="Manga"),
            app_commands.Choice(name="Manhua", value="Manhua"),
            app_commands.Choice(name="Not sure", value="unsure"),
        ]

        @tree.command(name="suggest", description="Suggest a series for a future recap — it gets added to the list for voting")
        @app_commands.describe(
            title="Series name",
            site="Where to read it",
            kind="Manhwa / Manga / Manhua",
            url="Link to the series page (optional)",
            note="Short pitch (optional)",
        )
        @app_commands.choices(site=SITE_CHOICES, kind=KIND_CHOICES)
        async def suggest_cmd(
            interaction: discord.Interaction,
            title: str,
            site: app_commands.Choice[str] | None = None,
            kind: app_commands.Choice[str] | None = None,
            url: str | None = None,
            note: str = "",
        ) -> None:
            await interaction.response.defer(thinking=True, ephemeral=True)
            try:
                res = await service.create_suggestion(
                    title=title,
                    site=site.value if site else "other",
                    kind=kind.value if kind else "",
                    url=url,
                    note=note,
                    author=interaction.user,
                )
            except Exception as exc:
                await interaction.followup.send(
                    embed=embeds.build("Couldn't add the suggestion", str(exc), color=embeds.WARNING), ephemeral=True
                )
                return
            link = res.get("list_url") or ""
            if res.get("duplicate"):
                embed = embeds.build(
                    "Already suggested",
                    f"**{res['title']}** is already on the list — react {res['emoji']} to vote for it.\n{link}",
                    color=embeds.INFO,
                )
            else:
                embed = embeds.build(
                    "Suggestion added",
                    f"**{res['title']}** → {res['emoji']}\nIt's on the list — vote here: {link}",
                    color=embeds.SUCCESS,
                )
            await interaction.followup.send(embed=embed, ephemeral=True)
