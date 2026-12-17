# Deploying mangarecap-discord (free / cheap 24/7)

The process has two jobs in one Python app:

1. **Discord bot** — outbound WebSocket gateway connection (no inbound port needed).
2. **MCP server** — inbound HTTPS on `MCP_PORT` (default `8000`), path `/mcp`, Bearer-token auth.

So the host must stay online 24/7 and, for *remote* agents, expose one HTTPS port. Below are the real options (specs/prices change; check the provider before signing up).

## Quick comparison

| Option | Cost | Always-on? | Public port for MCP? | Verdict |
|---|---|---|---|---|
| **Oracle Cloud Always Free VM** (Ampere A1 ARM or AMD micro) | free forever (card for signup) | yes | yes, public IP | **best for bot + remote MCP** |
| **Google Cloud e2-micro free tier** (us-central1 / us-west1 / us-east1) | free tier | yes | yes, public IP | good alternative |
| **Fly.io** | no free tier for new orgs (a tiny `shared-cpu-1x` 256MB machine is a couple $/mo + ~$0.15/mo for a 1GB volume) | yes | yes, HTTPS built in | easiest; `fly.toml` included |
| Free Discord-bot panels (bot-hosting.net, Wispbyte, Quob, FPS.ms, FadeHost, Pella, …) | free, no card | yes (some want a panel login every 14 days) | usually **no** inbound ports | fine for the bot; MCP needs a tunnel |
| Render / Railway / Koyeb free tiers | trial credits / sleep | no (spin down) | partial | not for an always-on gateway bot |

**Recommendation:** run the whole thing on a tiny always-free VM (Oracle or GCP). If you use a free bot panel instead, keep the bot there and expose the MCP with a Cloudflare Tunnel (last section).

---

## Option A — Oracle Cloud Always Free VM (recommended)

1. Create an Oracle Cloud account and a Compute instance:
   - Shape: `VM.Standard.A1.Flex` (ARM, 1 OCPU / 6 GB is plenty) or `VM.Standard.E2.1.Micro` (x86, 1 GB).
   - Image: Ubuntu 24.04. Save the SSH key.
2. **Network:** in the VCN security list add an ingress rule for TCP `8000` (or skip and bind only localhost + use Caddy/TLS, below). For testing you can open `8000` to `0.0.0.0/0`; lock it down later.
3. SSH in and install:
   ```bash
   sudo apt update && sudo apt install -y python3 python3-venv git rsync
   sudo useradd --system --create-home --shell /usr/sbin/nologin mangarecap
   sudo mkdir -p /opt/mangarecap-discord && sudo chown mangarecap: /opt/mangarecap-discord
   ```
4. Copy the project up (from Windows, adjust the key path):
   ```powershell
   scp -i $HOME\.ssh\oracle.key -r .\app .\requirements.txt .\deploy .\.env.example ubuntu@YOUR_IP:/tmp/mrd/
   ssh -i $HOME\.ssh\oracle.key ubuntu@YOUR_IP
   sudo rsync -a /tmp/mrd/ /opt/mangarecap-discord/
   sudo chown -R mangarecap: /opt/mangarecap-discord
   ```
5. On the server, create `.env` (copy `.env.example`), then:
   ```bash
   cd /opt/mangarecap-discord
   sudo -u mangarecap python3 -m venv .venv
   sudo -u mangarecap .venv/bin/pip install -r requirements.txt
   sudo cp deploy/mangarecap-discord.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now mangarecap-discord
   journalctl -u mangarecap-discord -f
   ```
6. Verify: `curl http://YOUR_IP:8000/health` → `{"status":"ok","bot_ready":true}`.

### TLS with Caddy (optional but recommended for remote agents)

Agents should send the Bearer token over HTTPS only. Point a domain's A record at the VM, install Caddy (`sudo apt install -y caddy`), put `deploy/Caddyfile` in `/etc/caddy/Caddyfile`, replace `bot.example.com`, then set `MCP_HOST=127.0.0.1` in `.env` and restart the service. MCP URL becomes `https://bot.example.com/mcp`.

---

## Option B — Fly.io

Fly no longer has a true free tier for new orgs, but a tiny machine is cheap and gives HTTPS + a persistent volume.

```powershell
# from the project folder
fly launch --no-deploy --copy-config      # uses fly.toml (edit app name / region)
fly volumes create botdata --size 1       # persistent SQLite at /data/bot.db
fly secrets set DISCORD_TOKEN=... DISCORD_GUILD_ID=... MCP_TOKEN=...
fly deploy
fly logs
```

- `fly.toml` keeps `min_machines_running = 1` and `auto_stop_machines = "off"` so the gateway never idles out.
- Health check hits `/health` (unauthenticated).
- MCP URL: `https://<your-app>.fly.dev/mcp`.
- If you want it cheaper, scale with `fly scale vm shared-cpu-1x --memory 256` (check current pricing).

---

## Option C — Free Discord bot panel (bot only) + Cloudflare Tunnel for MCP

Panels like **bot-hosting.net**, **Wispbyte**, **Quob**, **FPS.ms**, **FadeHost** give free 24/7 containers (128–512 MB RAM is enough for this app; idle RAM is ~70–120 MB). Typical setup:

1. Push this project to a GitHub repo (`.env` is gitignored — never commit it).
2. On the panel: create a Python bot, link/upload the repo, start command `python -m app`, add environment variables from `.env.example`.
3. Most panels do **not** expose a public HTTP port. To reach the MCP endpoint remotely, run a Cloudflare Tunnel next to the bot:
   - Quick tunnel (random URL, no domain): `cloudflared tunnel --url http://localhost:8000` → use the printed `https://<random>.trycloudflare.com/mcp`.
   - Stable tunnel: create a named tunnel in the Cloudflare dashboard, route `mcp.yourdomain.com` → `http://localhost:8000`.
   - This only works if the panel lets you run an extra binary/process. If it doesn't, use Option A/B for the MCP half, or run the MCP locally on your PC behind the tunnel (agents reach the tunnel URL; the bot inside the panel and the MCP share nothing then — so run everything on the VM/tunnel side instead).
4. Panel-only mode: set `MCP_HOST=127.0.0.1` and ignore the MCP endpoint; the bot and chapter checker still work.

> Note: panels that skip running while you're logged out or require "keep online" clicks (e.g. Enzonic free) are not truly 24/7. Check the panel's terms.

---

## Post-deploy checks

```bash
curl https://YOUR_HOST/health
# → {"status":"ok","bot_ready":true}
```

Then from an agent or curl, `initialize` + `tools/list` against `https://YOUR_HOST/mcp` with `Authorization: Bearer $MCP_TOKEN`. See README → "Connect an agent".
