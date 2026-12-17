---
name: mangarecap-discord-bot
description: Sync the MangaRecap Discord server through the mangarecap-discord MCP server — register series and channels, post or edit YouTube video links with the chapters they cover, track latest chapters, and set banners/hub content. Use when an episode or Short is published or updated on YouTube, when a series is added to the pipeline, when chapters are freshly imported or checked, or when the creator asks to refresh/update the Discord bot.
---

# MangaRecap Discord bot (MCP)

Use this skill whenever work in the MangaRecap pipeline should be reflected in the Discord server
(series channels, hub messages, YouTube links, chapter tracking) or when the creator asks about the
bot / MCP. The bot is a separate hosted service; you talk to it only through its MCP endpoint.

## Endpoint and auth

| | |
|---|---|
| MCP URL | `https://manwha-checker.fadehost.app/mcp` (Streamable HTTP, stateless) |
| Auth | `Authorization: Bearer <MCP_TOKEN>` on every MCP call |
| Health | `GET https://manwha-checker.fadehost.app/health` → `{"status":"ok","bot_ready":true}` (no auth) |
| Token location | `MCP_TOKEN` — provided by the creator / read from the environment variable in your agent environment. Never hardcode it in files or commit it |
| Tool count | 19 (`list_sources()` gives the available chapter adapters) |
| Chapter sources | `asura` = asurascans.com ? `wordpress_madara` = mangasushi.org + other Madara sites (aliases `mangasushi`, `madara`) ? `weebcentral` = weebcentral.com ? `wordpress_mangastream` = generic Mangastream theme |

Client entry (Claude Desktop / Cursor / Codex-style remote MCP):

```json
{
  "mcpServers": {
    "mangarecap-discord": {
      "type": "http",
      "url": "https://manwha-checker.fadehost.app/mcp",
      "headers": { "Authorization": "Bearer YOUR_MCP_TOKEN" }
    }
  }
}
```

If `initialize` returns **401**, the token is wrong/missing (check `MCP_TOKEN`). If `/health` is not
200, the hosted app is down or asleep — tell the creator and wait; you cannot start or restart it
from here.

## Server layout (what the bot maintains)

- **Category `MangaRecap`**, channel **`#series-directory`** (one embed listing every series with a
  link to its channel, `Read` source link, latest video link).
- **One text channel per series** (slug of the title, e.g. `#a-regressors-tale-of-cultivation`).
  - **Read-only for @everyone**: people read announcements there but chat in the thread.
  - **`chat` thread** per series for discussion (kept unarchived).
  - **Hub message** — one Components V2 block, **edited in place** (never reposted, not pinned):
    1. **Banner** image gallery (optional; `banner_url` or composed from `banner_panels`)
    2. **Title** (links to the source) + synopsis
    3. `### Total Chapters: N` (count recorded by the chapter checker)
    4. `### Covered Chapters:` then value (deduplicated count parsed from all video `chapters_covered`)
    5. Per video, in upload order (first added on top): `## [title](video_url)`, **Chapters covered:** …,
       then the thumbnail as a full-width gallery (YouTube thumbnail auto-derived; `thumbnail_url` overrides)
- Hub and directory changes are **silent edits**. The only new bot messages are alerts:
  - **new-video alert** — posted in `#new-videos` and pings the opt-in **Video Pings** role; a silent copy also lands in the series channel. (If `#new-videos` is missing it falls back to the series channel with the ping.) Never `@everyone`.
  - **new-chapter alert** — posted in the series channel and pings the opt-in **Chapter Pings** role when the server has it. Never `@everyone`.
- Server layout around the bot: **START HERE** (`#welcome`, `#rules`, `#announcements`, `#pick-your-roles` — read-only), **RETOLD IN INK** (`#new-videos` read-only, `#series-suggestions` read-only suggestion list, `#suggestion-archive` read-only catalogue of every suggestion), **COMMUNITY** (`#general-chat`, `#theories`, `#recommendations`, `#fan-art-and-memes`), **SPOILERS** (`#spoiler-talk` — Spoilers role only), **MangaRecap** (bot-managed directory + series channels), **STAFF** (`#staff-chat`, `#content-plan`, `#pipeline-log`, `#mod-log` — staff only).
- Suggestions: `/suggest` (users) or `add_suggestion` (agents) adds a series once to the list message in `#series-suggestions` (10 per page, emoji 1️⃣–🔟); people vote by reacting with its emoji. `#suggestion-archive` keeps the full catalogue. Status is only `New` or `Recapping`.
- Roles: **Video Pings**, **Chapter Pings**, **Production Pings**, **Spoilers** are self-assigned by reacting on the message in `#pick-your-roles` (remove the reaction to drop it). **Admin**, **Moderator**, **Team** are staff roles.
- State is kept by the hosted bot; you reach it only through the MCP tools.

`series` arguments accept the series id (slug), title, or alias (case-insensitive, substring
fallback). Tool errors come back as MCP errors with the real message — read them and fix the input.

## Tool map — pipeline event → what to call

| Pipeline event | Tool call | Notes |
|---|---|---|
| New series enters the pipeline | `create_series(title, slug?, description, source_site, source_url, cover_url?, banner_url?, banner_panels?, aliases?)` | Creates the channel + hub + directory entry. `source_site` is one of `asura` (asurascans.com), `wordpress_madara`/`mangasushi` (mangasushi.org), `weebcentral` (weebcentral.com), `wordpress_mangastream` (generic); or omit it and it is inferred from `source_url`. `source_url` is the series page. `cover_url` = cover image URL. |
| Series metadata/synopsis/source changed | `update_series(series, ...)` | Same optional fields; hub + directory refresh. |
| First chapter check for a series | `check_latest_chapters(series=...)` | **Silent baseline** (records all current chapters, announces nothing). Run once right after `create_series`. |
| Pipeline imported/checked chapters, or creator asks for latest | `check_latest_chapters(series=...)` (or no argument = all series) | New chapters since last check post one alert embed with links; repeated calls are safe & idempotent (no re-announce). |
| Long-form episode or Short published on YouTube | `add_youtube_link(series, video_url, title, chapters_covered, description?, published_at?, thumbnail_url?, announce=true)` | **`chapters_covered` is mandatory in practice** — it drives Hub **Covered Chapters**. Format `Chapters 1–41` (en dash or hyphen), `Chapters 5, 12–14`, etc. `announce=true` posts the single new-video alert (and optional role ping). |
| Backfilling old videos / silent fix | `add_youtube_link(..., announce=false)` | Updates hub silently, no alert message. |
| Video title, chapters covered or thumbnail corrected; video re-uploaded with new URL | `update_youtube_link(series, video_url, title?, chapters_covered?, thumbnail_url?, description?, published_at?)` | Match by the stored `video_url`. Silent. `thumbnail_url=""` re-derives the YouTube thumbnail. For a new URL use `add_youtube_link` + `remove_youtube_link`. |
| Video removed / unlisted | `remove_youtube_link(series, video_url)` | Silent. |
| Banner needed / refreshed | `set_banner(series, banner_url=...  or  banner_panels=[...])` | `banner_url` = one finished image URL (e.g. produced with image gen or from an episode thumbnail); `banner_panels` = 2–6 panel/crop image URLs, the bot composes a 1280×800 PNG (center-cropped cells, cached). Call with neither to clear. Only set a banner when asked. |
| Series retired | `delete_series(series, delete_channel=true)` | Deletes channel + thread + rows, refreshes directory. **Irreversible — confirm with the creator first.** |
| Rare one-off announcement | `post_embed(series, title, description?, url?, image_url?, fields?, color?)` | Posts a new embed in the series channel. Use sparingly; normal updates go through hub edits. `color`: `brand`/`info`/`success`/`warning`/`youtube` or `#hex`. |
| Discord looks out of sync | `sync_channels()` | Ensures category/channels/threads/hub/directory exist and re-applies read-only overwrites. |
| Community suggestions | `list_suggestions(status?)` | Suggested series with **live vote counts** (most voted first), notes, links, status. `status="New"` = untriaged queue; `"Recapping"` = picked. |
| Add a suggestion (agent) | `add_suggestion(title, site?, kind?, url?, note?, suggested_by?)` | Same as `/suggest`: dedupes by title, returns the vote emoji + list link (or `duplicate: true` with the existing emoji). |
| Suggestion picked for production | `set_suggestion_status(suggestion, "Recapping")` | Marks it `Recapping` on the list + archive and posts a production update in `#announcements` pinging **Production Pings** (once). Use `"New"` to undo. |
| Sanity check | `get_status()`, `list_series()`, `get_series(series)`, `list_youtube_links(series?)`, `list_chapters(series, limit)` | Read-only. `get_series` returns `channel_url`, `banner_url`, `banner_panels`, `youtube_links` (with `thumbnail_url`), `latest_chapter`, `chapter_count`. |

## Rules of use

- **Read before write.** `list_series()` / `get_series(series)` and `list_youtube_links(series)` first;
  video links are keyed by exact `video_url`, so reuse the URL already stored (from `get_series`)
  when calling `update_youtube_link` / `remove_youtube_link`.
- **`chapters_covered` must reflect the actual episode content**, in order. The hub's Covered Chapters
  is the deduplicated union of the numeric ranges across all videos (e.g. Ep1 `Chapters 1–20` + Ep2
  `Chapters 21–42` → `42 of 42 chapters covered`). Shorts use their source chapter(s), e.g.
  `Chapters 5, 12–14`; they will extend the union only within those numbers.
- **New video → `announce=true` exactly once** (the publish event). Everything else is silent
  (`announce=false` / `update_*`). Never ping repeatedly for an existing video.
- **Chapter checks are safe to repeat**; the first call for a series is a silent baseline. Do not
  call with `announce=false` after chapters already exist expecting a baseline — it only suppresses
  the alert while still marking them seen.
- **Don't set or clear banners unprompted**, and don't spam `post_embed`: hub/directory are the
  living documents and stay silent.
- **Confirm before `delete_series`.** It removes the Discord channel and thread.
- Never write `MCP_TOKEN` (or the Discord bot token) into files, commits or chat logs; use only the
  environment variable the creator set up for you.
- After any mutation, verify with `get_series(series)` (or `get_status()`): the hub is one message
  edited in place, channel read-only for @everyone, `chat` thread present.

## Worked examples

Current known series: **`a-regressors-tale-of-cultivation`** ("A Regressor's Tale of Cultivation",
aliases `Regressor`, `A Regressor's Tale`), source `https://asurascans.com/comics/a-regressors-tale-of-cultivation`,
chapter count 42 (latest recorded: Chapter 42 — *Qi Refining Stage (1)*), read-only channel
`#a-regressors-tale-of-cultivation`, `chat` thread, hub banner currently cleared, no YouTube links yet.

**Publish a new episode** (after the video is on YouTube):

```text
get_series("Regressor")                                   # confirm channel + existing links
add_youtube_link(
  series="Regressor",
  video_url="https://youtu.be/<id>",
  title="<exact YouTube title>",
  chapters_covered="Chapters 1–41",
  description="optional one-line note for the alert"
)                                                          # announce=true -> one alert
get_series("Regressor")                                    # verify link + chapter count
```

**Publish a Short later:**

```text
add_youtube_link(series="Regressor", video_url="https://youtu.be/<short-id>",
                 title="<Short title>", chapters_covered="Chapters 5, 12–14")
```

**Fix chapter range on an existing video:**

```text
list_youtube_links(series="Regressor")                    # take exact video_url
update_youtube_link(series="Regressor", video_url="https://youtu.be/<id>",
                    chapters_covered="Chapters 1–42")
```

**Refresh chapters after the pipeline imports new ones:**

```text
check_latest_chapters(series="Regressor")                 # new chapters -> one alert embed
list_chapters(series="Regressor", limit=5)                # inspect what the bot recorded
```

**Register a fresh series + baseline:**

```text
create_series(
  title="<Series Title>",
  description="<short synopsis>",
  source_site="asura",                                   # or "mangasushi" / "wordpress_madara" / "weebcentral"
  source_url="https://asurascans.com/comics/<slug>",     # e.g. https://mangasushi.org/manga/<slug>/ or https://weebcentral.com/series/<id>/<slug>
  cover_url="<cover image URL>",
  banner_panels=["<panel1>", "<panel2>", "<panel3>"],      # or banner_url="<finished banner>"
  aliases=["<short alias>"]
)
check_latest_chapters(series="<slug-or-title>")
```

**Banner:**

```text
set_banner(series="<series>", banner_url="https://.../banner.png")     # finished image
set_banner(series="<series>", banner_panels=["https://.../p1.jpg", "https://.../p2.jpg"])  # composed 1280x800
set_banner(series="<series>")                                          # clear
```

## Hosted service facts (only if the creator asks about hosting/ops)

- The bot + MCP server run as one hosted app at `https://manwha-checker.fadehost.app` (FadeHost free
  plan: 256 MB RAM, 0.25 vCPU, 3 GB disk, 1 GB traffic/day; Python 3.13; state in a SQLite file on
  the host's persistent storage; the app listens on FadeHost's port 8080).
- The free web address sleeps when idle, so an external keep-alive pinger GETs
  `https://manwha-checker.fadehost.app/health` every 5 minutes (12 h sleep window in FadeHost).
- Background chapter check runs every 60 minutes for every series that has a `source_url`; the
  `check_latest_chapters` tool runs the same check on demand.
- You cannot read the host's logs, env table or files from here — only the MCP tools and `/health`
  are available. If `/health` is not 200 (`{"status":"ok","bot_ready":true}`) or tool calls fail
  with connection errors, report it to the creator instead of retrying in a loop.
