# mangarecap-discord

Discord bot + remote MCP server for MangaRecap.

- **One text channel per manhwa/manga**, auto-created and kept in sync, **read-only for @everyone** (the bot posts embeds) with a public **`chat` thread** for people to discuss the series.
- **Series Directory channel** (also read-only) with a hyperlink to every series channel (plus source + latest YouTube link).
- **Hub message** in each series channel (Components V2 container, **edited in place** on every change — no repost, no unread ping): **banner** at top (agent-set `banner_url`, or composed from 2–6 panel image URLs by the bot), then **Title**, **Total Chapters: N**, **Covered Chapters: N of M chapters covered**, then each video in upload order: hyperlinked title, large thumbnail, chapters covered.
- **YouTube link tracking**: agents add/edit/remove videos and the chapters covered; the bot updates the hub + directory and posts an embed alert.
- **Latest-chapter checks** using Hakuneko-style source adapters ported to Python (Asura Scans first; generic WordPress Mangastream theme too). New chapters are announced as embeds; the first check records a silent baseline.
- **Remote MCP server** (Streamable HTTP, Bearer auth) so AI agents can do all of the above.
- **Every bot message is a Discord embed.**

```
mangarecap-discord/
├── app/
│   ├── __main__.py       # runs Discord bot + MCP HTTP server in one process
│   ├── config.py         # .env settings
│   ├── db.py             # SQLite repo (series, youtube_links, chapters, config)
│   ├── discord_bot.py    # discord.py client, slash commands, on_ready sync
│   ├── embeds.py         # embed helpers
│   ├── mcp_server.py     # MCP tools + Streamable HTTP app + bearer auth
│   ├── service.py        # all Discord mutations (channels, hub, directory, alerts)
│   └── sources.py        # chapter adapters (Asura, generic WordPress Mangastream)
├── scripts/              # smoke / flow / MCP HTTP tests
├── deploy/               # DEPLOY.md, systemd unit, Caddyfile
├── third_party/hakuneko/ # shallow sparse clone of github.com/manga-download/hakuneko (connectors + engine)
├── Dockerfile, docker-compose.yml, fly.toml
├── requirements.txt, .env.example
└── README.md
```

---

## 1. Create the Discord bot (walkthrough)

1. Open <https://discord.com/developers/applications> → **New Application** → name it (e.g. `MangaRecap`) → Create.
2. Left menu **Bot**:
   - Click **Reset Token** → copy the token (shown once). This is `DISCORD_TOKEN`.
   - Privileged Gateway Intents: **leave all off** — the bot uses only default intents (slash commands + channels); it never needs Message Content.
3. Left menu **General Information** → copy **Application ID** (needed for the invite URL).
4. Invite the bot to your server:
   - Scopes: `bot` and `applications.commands`
   - Permissions needed: **Manage Channels** (create/delete series channels + read-only overwrites), **View Channels**, **Send Messages**, **Embed Links**, **Read Message History**, **Manage Messages** (delete the old copies before reposting). Administrator works too. The bot does not pin anything.
   - Ready-made URL — replace `YOUR_APP_ID`:
     ```
     https://discord.com/oauth2/authorize?client_id=YOUR_APP_ID&permissions=93200&scope=bot%20applications.commands
     ```
5. Get the server (guild) ID: Discord → **User Settings → Advanced → Developer Mode** on → right-click your server → **Copy Server ID**. This is `DISCORD_GUILD_ID`.
6. Configure the project:
   ```powershell
   cd C:\Users\marko\Downloads\Questions\mangarecap-discord
   Copy-Item .env.example .env
   # edit .env: DISCORD_TOKEN, DISCORD_GUILD_ID, MCP_TOKEN
   ```
   Generate a good `MCP_TOKEN`:
   ```powershell
   .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))"
   ```
   (If `MCP_TOKEN` is empty the app generates an ephemeral one and prints it in the log — fine for a quick local test, set a real one for hosting.)
7. Run it:
   ```powershell
   .\.venv\Scripts\python.exe -m app
   ```
   Expected log: `Logged in as MangaRecap#xxxx`, `Slash commands synced`, `Startup sync complete: 0 series channel(s)`, `MCP endpoint: http://0.0.0.0:8000/mcp`.

The bot creates the category **MangaRecap**, the channel **#series-directory**, and one channel per series as they get registered.

Slash commands (all replies are embeds): `/series`, `/latest <series>`, `/youtube <series>`.

---

## 2. Connect an agent (MCP)

Endpoint: `http://HOST:8000/mcp` (or `https://your-domain/mcp` behind TLS). Auth header: `Authorization: Bearer <MCP_TOKEN>`. Transport is MCP **Streamable HTTP**, stateless (no session setup needed beyond the standard `initialize`).

Client config (Claude Desktop / Cursor / Codex-style remote MCP servers):

```json
{
  "mcpServers": {
    "mangarecap-discord": {
      "type": "http",
      "url": "https://your-host/mcp",
      "headers": { "Authorization": "Bearer YOUR_MCP_TOKEN" }
    }
  }
}
```

Quick curl check:

```bash
curl -sS https://your-host/health
curl -sS -H "Authorization: Bearer $MCP_TOKEN" \
  -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"curl","version":"0.1"}}}' \
  https://your-host/mcp
```

### Tools

| Tool | What it does |
|---|---|
| `list_series()` | All series: channel link, latest chapter, YouTube links |
| `get_series(series)` | One series by id / title / alias |
| `create_series(title, slug?, description?, source_site?, source_url?, cover_url?, banner_url?, banner_panels?, aliases?, status?)` | Registers a series, creates its channel, refreshes hub + directory |
| `update_series(series, ...)` | Edit title/description/source/cover/banner/aliases/status; refreshes hub + directory |
| `set_banner(series, banner_url?, banner_panels?)` | Set the hub banner: one image URL, or 2–6 panel image URLs composed into a 1280×320 banner; neither clears it |
| `delete_series(series, delete_channel=true)` | Removes series (and its channel by default) |
| `add_youtube_link(series, video_url, title?, chapters_covered?, thumbnail_url?, description?, published_at?, announce=true)` | Upserts a video + chapters covered; thumbnail auto-derived for YouTube links or overridden; edits hub/directory in place; when `announce=true` posts one new alert embed (pings `ANNOUNCE_ROLE_ID` if set) |
| `update_youtube_link(series, video_url, title?, chapters_covered?, thumbnail_url?, ...)` | Edit an existing video link (pass `thumbnail_url=""` to re-derive the YouTube thumb) |
| `remove_youtube_link(series, video_url)` | Remove a video link |
| `list_youtube_links(series?)` | All links, or for one series |
| `check_latest_chapters(series?, announce=true)` | Fetch latest chapters from the source; first run = silent baseline, later new chapters = embed alert |
| `list_chapters(series, limit=25)` | Recorded chapters, newest first |
| `list_sources()` | Available chapter adapters |
| `post_embed(series, title, description?, url?, image_url?, fields?, color?)` | Post a custom embed to the series channel (`color`: `brand`/`info`/`success`/`warning`/`youtube` or `#hex`) |
| `sync_channels()` | Reconcile Discord with DB: category, channels, hubs, directory |
| `get_status()` | Counts, ids, check interval, sources, bot_ready |

`series` arguments accept the series id (slug), its title, or an alias (case-insensitive, substring fallback).

### Typical agent flow

```text
create_series(
  title="A Regressor's Tale of Cultivation",
  description="A regressor climbs the immortal path.",
  source_site="asura",
  source_url="https://asurascans.com/comics/a-regressors-tale-of-cultivation",
  cover_url="https://cdn.asurascans.com/asura-images/covers/a-regressors-tale-of-cultivation.0f6de5.webp",
  aliases=["Regressor"]
)
check_latest_chapters(series="Regressor")          # baseline: 42 chapters, nothing announced
add_youtube_link(
  series="Regressor",
  video_url="https://youtu.be/XXXXXXXX",
  title="A Regressor's Tale of Cultivation — Full Recap",
  chapters_covered="Chapters 1–41"
)
# later:
update_youtube_link(series="Regressor", video_url="https://youtu.be/XXXXXXXX",
                    chapters_covered="Chapters 1–42")
check_latest_chapters(series="Regressor")          # announces new chapters as an embed
```

---

## 3. Chapter checking (Hakuneko)

Upstream: <https://github.com/manga-download/hakuneko> (Unlicense). A sparse shallow clone is in `third_party/hakuneko/` — `src/web/mjs/connectors/` has ~1,334 connector definitions and `src/web/mjs/engine/` has the base classes. The Windows electron build is only a shell that loads the remote web app; the scraping logic lives in those `.mjs` connectors.

Adapters are pure Python (`app/sources.py`) so the bot runs headless on a server:

| `source_site` | Site | How it works |
|---|---|---|
| `asura` | asurascans.com | Fetches the series page; reads the Astro `<astro-island>` `ChapterListReact` props JSON (decodes Astro's `[kind, payload]` tuples) → chapter number, title, URL, `published_at`. |
| `wordpress_mangastream` | any WordPress Mangastream-theme site | Same selectors as Hakuneko's `WordPressMangastream.mjs`: `div#chapterlist ul li div.eph-num a > span.chapternum`. |
| `wordpress_madara` | **mangasushi.org** + any WordPress Madara-theme site | Selector `li.wp-manga-chapter > a` (Hakuneko `WordPressMadara.mjs`). Madara lazy-loads the list: if the series page has no chapter anchors, the adapter POSTs to `{series_url}ajax/chapters/`, then falls back to admin-ajax `action=manga_get_chapters` with the `#manga-chapters-holder` data-id. Aliases: `mangasushi`, `madara`, `sushi`. |
| `weebcentral` | **weebcentral.com** | Takes the series URL (`/series/<id>/<slug>`) and fetches `/series/<id>/full-chapter-list`; parses `a[href*="/chapters/"]` titles from `span.grow span` (e.g. `Episode 343` → number `343`). |

Notes:

- If `source_site` is omitted, the adapter is inferred from `source_url`: host contains `asurascans`/`asuratoon` → `asura`, `weebcentral` → `weebcentral`, `mangasushi` → `wordpress_madara`, otherwise `wordpress_mangastream`.
- Hakuneko's upstream `AsuraScans.mjs` still targets the old `asuratoon.com` WordPress theme; the current `asurascans.com` site is an Astro app, so the Python `asura` adapter parses the new markup directly. The plain slug URL (`/comics/a-regressors-tale-of-cultivation`) redirects to the canonical hashed URL and works.
- Chapter alerts: the first successful check inserts rows silently (`announced=1`, `baseline: true`). Later checks post **one embed listing all new chapters** and mark them announced, so re-runs never duplicate.
- Background loop runs `check_latest_chapters(None)` every `CHECK_INTERVAL_MINUTES` (default 60).

### Add another source

1. Add a `ChapterSource` subclass in `app/sources.py` (`name`, `label`, `fetch_chapters(series_url) -> list[ChapterInfo]`).
2. Register it in `SOURCES` and `SOURCE_ALIASES`.
3. Point a series at it with `update_series(series, source_site="myname", source_url="https://...")`.

Use the matching Hakuneko connector in `third_party/hakuneko/src/web/mjs/connectors/` as the selector reference.

---

## 4. How the Discord side is laid out

For each series the bot creates a text channel under the **MangaRecap** category (named after the series slug, e.g. `#a-regressors-tale-of-cultivation`). The category, directory and series channels are **read-only for @everyone** (`READ_ONLY_CHANNELS=1`, default): everyone can view them but only the bot — plus any role id in `ACCESS_ROLE_ID` — can post. Each series channel gets one public thread named **`chat`** (kept unarchived on sync) where everyone who can view the channel can talk about the series — its intro embed is a friendly welcome ("Pull up a chair — this is the place to talk about …"). Inside the channel:

- **Hub message** — one **Components V2 container** (uniform width, no ragged embeds; **not pinned** — reposted on every change), top to bottom:
  1. **Banner** media gallery — the series `banner_url` image, or a 1280×800 PNG composed by the bot from `banner_panels` (attached as `attachment://banner.png`). Full container width; skipped if no banner is set.
  2. **Title** heading (links to the source) + description, then `**Total Chapters:** N` (recorded chapter count) and `**Covered Chapters:** N of M chapters covered` (deduplicated count parsed from every video's `chapters_covered`).
  3. **Video cards**, in upload order (first added on top): separator, `##` title hyperlinked to the video URL + **Chapters covered**, then the thumbnail as a full-width media gallery (auto `i.ytimg.com/vi/<id>/hqdefault.jpg` for YouTube links unless `thumbnail_url` is set). Overflow shows `+N more video(s) on YouTube` (8 videos max per hub).
  The hub is **edited in place** on every change (`PATCH` on the existing message, banner attachment replaced when it changes, stray duplicate hub messages deleted) — so there is no new message, no unread marker and no notification. Nothing is pinned. The directory works the same way. The only new messages the bot posts are the per-event alerts (new video / new chapter).
  **Pings:** hub/directory edits never ping. New-video alerts ping the optional `ANNOUNCE_ROLE_ID` role when set (never `@everyone`); chapter alerts are plain embeds. That gives people a role to opt into instead of pinging everyone on every video.
- **Chapter alert embeds** when new chapters are found.
- **YouTube alert embeds** when a link is added.
- Anything agents post via `post_embed`.

The **#series-directory** channel holds one embed listing every series with a clickable link to its channel, plus `Read` (source) and `YouTube` links. It is also replaced (delete + repost + pin) on every change, so the directory and hubs always sit at the bottom of their channels.

State lives in SQLite: `data/bot.db` (override with `DB_PATH`). Tables: `series`, `youtube_links`, `chapters`, `config` (category/directory/message ids, pinned message ids). Keep that file persistent when hosting.

---

## 5. Run locally / tests

```powershell
cd C:\Users\marko\Downloads\Questions\mangarecap-discord
.\.venv\Scripts\python.exe scripts\smoke_test.py        # live Asura parse + DB + MCP tool registration
.\.venv\Scripts\python.exe scripts\service_flow_test.py  # channel/hub/directory/YouTube flow with fake Discord
.\.venv\Scripts\python.exe scripts\mcp_http_test.py      # auth, initialize, tools/list, tools/call over HTTP
.\.venv\Scripts\python.exe -m app                        # needs .env with real token + guild id
```

---

## 6. Hosting (24/7)

See **[deploy/DEPLOY.md](deploy/DEPLOY.md)**. Short version:

- **Best free + remote MCP:** Oracle Cloud Always Free VM (or Google Cloud e2-micro free tier) + `deploy/mangarecap-discord.service` (systemd) + optional Caddy for TLS.
- **Fly.io:** `fly.toml` + volume included (no free tier for new orgs; tiny machine is a couple $/mo).
- **Free Discord-bot panels** (bot-hosting.net, Wispbyte, Quob, FPS.ms, FadeHost, …): free 24/7, enough RAM, but normally no inbound port — bot only.
  - **FadeHost** in detail: [deploy/FADEHOST.md](deploy/FADEHOST.md). Free = bot 24/7 + a web address that sleeps when idle (so remote MCP on free needs a keep-alive pinger on `/health` or the $3 Starter plan). Root `main.py` and `PORT` env support are included for it.
- Render/Railway/Koyeb free tiers sleep or run on credits — not suitable for an always-on gateway.

Secrets to set on any host: `DISCORD_TOKEN`, `DISCORD_GUILD_ID`, `MCP_TOKEN`. Optional: `MCP_PORT`, `DB_PATH`, `CHECK_INTERVAL_MINUTES`, `CATEGORY_NAME`, `DIRECTORY_CHANNEL_NAME`, `DEFAULT_YOUTUBE_URL`, `READ_ONLY_CHANNELS`, `ACCESS_ROLE_ID`, `ANNOUNCE_ROLE_ID`.
