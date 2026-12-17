# FadeHost free plan + keep-alive pinger (chosen setup)

Plan: **FadeHost free** (1 bot, 256 MB RAM, 0.25 vCPU, 3 GB disk, 1 GB traffic/day, 24/7 without web traffic, verified email, no card) + **web address enabled with a keep-alive pinger** so the container never sleeps. Result: Discord bot online 24/7, chapter checks every hour, remote MCP reachable at `https://<name>.fadehost.app/mcp`.

Why the pinger: FadeHost free includes a web address `https://<name>.fadehost.app`, but on the free tier it **always sleeps when idle** (window 5 min–12 h, default 15 min; cannot be disabled) and sleeping stops the whole container — the Discord bot disconnects too. Any request to the address resets the idle timer (FadeHost's own health probes skip sleeping apps, so only your pinger counts). A free external monitor hitting `/health` every 5 minutes keeps it awake. Traffic cost: ~288 tiny requests/day, effectively zero.

---

## 1. Push the code

The repo is already initialised + committed locally. Create a private GitHub repo and push:

```powershell
cd C:\Users\marko\Downloads\Questions\mangarecap-discord
gh repo create mangarecap-discord --private --source . --remote origin --push
```

(or upload the project through FadeHost's Files tab — exclude `.venv`, `data`, `third_party/hakuneko`; `.gitignore` already handles that for git).

`.gitignore` keeps out `.env`, `.venv/`, `data/`, `third_party/hakuneko/` — FadeHost installs deps from `requirements.txt` and starts from root `main.py`.

## 2. Create the bot on FadeHost

1. Panel → **Bots → Host a bot → Discord bot**.
2. Paste the bot token (stored encrypted as `DISCORD_TOKEN`), pick the free plan, connect the repo.
3. **Environment variables** (Settings → Environment variables) — add:
   ```env
   DISCORD_GUILD_ID=123456789012345678
   MCP_TOKEN=<long random string, e.g. from: python -c "import secrets; print(secrets.token_urlsafe(32))">
   DB_PATH=/data/bot.db
   MCP_HOST=0.0.0.0
   CHECK_INTERVAL_MINUTES=60
   ```
   **Do not set `MCP_PORT`** — FadeHost injects `PORT` (8080 on their platform) and the app uses it automatically; with neither `MCP_PORT` nor `PORT` set it also defaults to `8080`. Setting `MCP_PORT` would make the app listen on the wrong port and the web address would say "Not listening on port N".
   `DB_PATH=/data/bot.db` puts SQLite in the persistent `/data` dir (the app dir is reset to the repo on every deploy).
4. **Start command**: leave blank — FadeHost finds root `main.py`. (Alternatively `python -m app`.)
5. **Deploy**. Live console should show:
   ```
   Logged in as MangaRecap#xxxx ... guilds=1
   Slash commands synced to guild ...
   Startup sync complete: 0 series channel(s)
   MCP endpoint: http://0.0.0.0:<PORT>/mcp (Bearer auth)
   ```

## 3. Enable the web address

1. Bot page → **Settings → Web address** → pick the name, e.g. `mangarecap-discord` → **Enable**.
   URL: `https://mangarecap-discord.fadehost.app`
2. **Health check path**: `/health` (FadeHost saves it under Web address; it restarts the app after 3 failed checks once an hour).
3. **Sleeps when idle**: pick the longest window, **12 hours**.
4. Verify: `curl https://mangarecap-discord.fadehost.app/health` → `{"status":"ok","bot_ready":true}`.

## 4. Add the keep-alive pinger

One free external monitor hitting the health URL every 5 minutes:

**cron-job.org** (recommended — 1-minute granularity, no card)
1. Sign up at <https://cron-job.org>.
2. **Create cronjob** → Title `mangarecap keepalive` → URL `https://mangarecap-discord.fadehost.app/health`
3. Schedule: **every 5 minutes**, execution timezone any (UTC fine).
4. Save → enable → run once ("Test run") and confirm 200 / `{"status":"ok"...}`.

**UptimeRobot** (alternative, 50 monitors free, 5-min checks)
1. <https://uptimerobot.com> → **Add New Monitor** → Monitor Type **HTTP(s)**.
2. Friendly name `mangarecap`, URL `https://mangarecap-discord.fadehost.app/health`, interval **5 minutes**.
3. Create.

**Local fallback** (if the third-party pinger is down, or for testing while your PC is on):
```powershell
.\.venv\Scripts\python.exe scripts\keepalive_ping.py https://mangarecap-discord.fadehost.app/health --every 300
```
(pure stdlib; Ctrl+C to stop)

**Optional GitHub Actions backup** — `.github/workflows/keepalive.yml` pings `vars.FADEHOST_HEALTH_URL` every 5 minutes. Set that repo variable to the health URL. GitHub's cron can be delayed a few minutes and scheduled workflows get disabled after 60 days of repo inactivity — the 12 h window absorbs delays; cron-job.org remains the primary.

### Verify it is actually staying awake

- Leave it ~25 minutes with no other traffic; `/health` should still return `bot_ready:true` (if the container had slept, the request would take several seconds to wake it first).
- FadeHost panel → the app status should say Running, and its **Activity** / console should show the bot still connected (no new "Logged in" line after an idle gap = it never slept).

## 5. Connect an agent

```json
{
  "mcpServers": {
    "mangarecap-discord": {
      "type": "http",
      "url": "https://mangarecap-discord.fadehost.app/mcp",
      "headers": { "Authorization": "Bearer YOUR_MCP_TOKEN" }
    }
  }
}
```

Anyone on the internet can reach the URL, but every MCP call requires the Bearer token (missing/wrong → 401); `/health` only returns `{"status":"ok","bot_ready":bool}`.

## Limits to respect on free

| Limit | Free | Here |
|---|---|---|
| Memory | 256 MB | app idles ~100–130 MB RSS |
| CPU | 0.25 vCPU | hourly fetch + a few embeds |
| Disk | 3 GB (`/data`) | SQLite file is tiny; DB at `/data/bot.db` |
| Traffic | 1 GB/day in+out | gateway + hourly Asura page + pinger ≈ a few MB/day |
| Discord | 2 req/s, bursts to 300 | channel/hub edits are tiny; sync is serialized |
| Outbound | ports 80/443 open to anywhere | Asura on 443 ✅ |
| Traffic relays | not allowed | not used — the pinger is plain HTTPS in |
| Compiled binaries | blocked on free | none needed (pure Python deps) |
| Public port | paid add-on | not used — web address covers MCP |

## If the pinger gets cut off or it feels too cheeky

Move the same bot to FadeHost **Starter ($3/mo)**: 1 GB RAM, 1 vCPU, web address always on, no traffic cap, same env vars minus the pinger. No code changes — just remove the pinger and flip the sleep question (paid plans don't sleep).

## Alternatives if FadeHost changes its rules

- Oracle Cloud Always Free VM + `deploy/mangarecap-discord.service` + Caddy/Tailscale (public port, $0 with card).
- GCP e2-micro free VM with an IPv6 address or a reverse-proxy service (skip paid IPv4, $0 with card).
