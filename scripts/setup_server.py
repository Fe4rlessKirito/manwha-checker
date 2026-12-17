"""Plan + build the Retold in Ink Discord server layout (idempotent).

Creates roles, categories, channels, permission overwrites, and posts the
welcome / rules / pick-your-roles embeds + reaction-role emojis.

Run:  .venv\\Scripts\\python.exe scripts\\setup_server.py
Reads DISCORD_TOKEN and DISCORD_GUILD_ID from .env. The bot needs Administrator
(or Manage Roles + Manage Channels + Send Messages).
"""

from __future__ import annotations

import os
import sys
import time
import urllib.parse
from pathlib import Path

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

TOKEN = (os.getenv("DISCORD_TOKEN") or "").strip()
GUILD = int(os.getenv("DISCORD_GUILD_ID") or "0")
API = "https://discord.com/api/v10"

# permission bits
VIEW = 1 << 10
SEND = 1 << 11
READ = 1 << 16
REACT = 1 << 6
EMBED = 1 << 14
ATTACH = 1 << 15
MANAGE_MSGS = 1 << 13
MANAGE_CHANNELS = 1 << 4
MANAGE_THREADS = 1 << 34
CREATE_THREADS = 1 << 35
SEND_THREADS = 1 << 38
ADMIN = 1 << 3
KICK = 1 << 1
BAN = 1 << 2
AUDIT = 1 << 7
MODERATE = 1 << 40

BOT_NAME = "Manwha Maintainer"
EMOJI_VIDEO = "\U0001F3AC"    # 🎬
EMOJI_CHAPTER = "\U0001F4D6"  # 📖
EMOJI_PRODUCTION = "\U0001F3A5"  # 🎥
EMOJI_SPOILERS = "\U0001F648"  # 🙈

CHAT_ALLOW = VIEW | SEND | READ | REACT | EMBED | ATTACH | CREATE_THREADS | SEND_THREADS
READONLY_ALLOW = VIEW | READ | REACT
READONLY_DENY = SEND | EMBED | ATTACH | CREATE_THREADS | SEND_THREADS
POST_ALLOW = VIEW | SEND | READ | REACT | EMBED | ATTACH | CREATE_THREADS | SEND_THREADS | MANAGE_MSGS
BOT_ALLOW = VIEW | SEND | READ | REACT | EMBED | ATTACH | MANAGE_MSGS | MANAGE_CHANNELS | MANAGE_THREADS | CREATE_THREADS | SEND_THREADS
MOD_ALLOW = VIEW | SEND | READ | REACT | EMBED | ATTACH | CREATE_THREADS | SEND_THREADS | MANAGE_MSGS | MANAGE_THREADS | KICK | BAN | AUDIT | MODERATE


class Client:
    def __init__(self, token: str):
        self.http = httpx.Client(headers={"Authorization": f"Bot {token}"}, timeout=30)

    def req(self, method: str, path: str, **kwargs):
        for attempt in range(4):
            r = self.http.request(method, API + path, **kwargs)
            if r.status_code == 429:
                time.sleep(float(r.json().get("retry_after", 1)) + 0.5)
                continue
            if r.status_code >= 400:
                raise RuntimeError(f"{method} {path} -> {r.status_code}: {r.text[:300]}")
            return r
        raise RuntimeError(f"{method} {path}: rate limited")

    def get(self, path: str, **kw):
        return self.req("GET", path, **kw).json()

    def send(self, method: str, path: str, payload=None):
        r = self.req(method, path, json=payload if payload is not None else {})
        return r.json() if r.content and r.status_code not in (204,) else None


def ow(target_id, allow=0, deny=0, target_type=0):
    return {"id": str(target_id), "type": int(target_type), "allow": str(int(allow)), "deny": str(int(deny))}


def main() -> None:
    if not TOKEN or not GUILD:
        raise SystemExit("DISCORD_TOKEN / DISCORD_GUILD_ID missing in .env")
    c = Client(TOKEN)
    guild = c.get(f"/guilds/{GUILD}")
    owner_id = guild["owner_id"]
    bot_user = c.get("/users/@me")
    print(f"guild: {guild['name']} | owner: {owner_id} | bot: {bot_user['username']}")

    # ------------------------------------------------------------- roles
    roles = {r["name"]: r for r in c.get(f"/guilds/{GUILD}/roles")}
    role_specs = [
        ("Admin", ADMIN, 0xE74C3C, True, False),
        ("Moderator", MOD_ALLOW, 0x3498DB, True, False),
        ("Team", VIEW | SEND | READ | REACT | EMBED | ATTACH | CREATE_THREADS | SEND_THREADS, 0x1ABC9C, True, True),
        ("Video Pings", 0, 0xE67E22, False, True),
        ("Chapter Pings", 0, 0x9B59B6, False, True),
        ("Production Pings", 0, 0xF1C40F, False, True),
        ("Spoilers", 0, 0x7F8C8D, False, False),
    ]
    for name, perms, color, hoist, mentionable in role_specs:
        payload = {"name": name, "permissions": str(perms), "color": color, "hoist": hoist, "mentionable": mentionable}
        if name in roles:
            c.send("PATCH", f"/guilds/{GUILD}/roles/{roles[name]['id']}", payload)
            print("role updated:", name)
        else:
            roles[name] = c.send("POST", f"/guilds/{GUILD}/roles", payload)
            print("role created:", name, roles[name]["id"])
        time.sleep(0.25)

    # hierarchy: bot (top, so it can hand out the opt-in roles) > Admin > Moderator > Team > pings > Spoilers > @everyone.
    # A bot can only reorder roles below its own highest role, so move its own role up first.
    fresh = {r["name"]: r for r in c.get(f"/guilds/{GUILD}/roles")}
    bot_role = next((r for r in fresh.values() if r.get("managed") and r["name"] == BOT_NAME), None)
    if bot_role:
        try:
            c.send("PATCH", f"/guilds/{GUILD}/roles", [{"id": bot_role["id"], "position": 8}])
        except Exception as exc:  # noqa: BLE001
            print("warn: could not raise the bot role:", exc)
        time.sleep(0.4)
    order = [("Admin", 7), ("Moderator", 6), ("Team", 5), ("Video Pings", 4), ("Chapter Pings", 3), ("Production Pings", 2), ("Spoilers", 1)]
    fresh = {r["name"]: r for r in c.get(f"/guilds/{GUILD}/roles")}
    positions = [{"id": fresh[n]["id"], "position": p} for n, p in order if n in fresh]
    try:
        c.send("PATCH", f"/guilds/{GUILD}/roles", positions)
    except Exception as exc:  # noqa: BLE001
        print("warn: role ordering partially failed:", exc)
    # give the owner the Admin role (display + explicit perms)
    c.req("PUT", f"/guilds/{GUILD}/members/{owner_id}/roles/{fresh['Admin']['id']}")
    print("role hierarchy set; Admin assigned to owner")
    time.sleep(0.3)

    # bot's own member id for overwrites (role targets are simpler: bot role)
    bot_role_id = bot_role["id"] if bot_role else None

    def overwrites_readonly():
        return [
            ow(GUILD, READONLY_ALLOW, READONLY_DENY),
            ow(roles["Admin"]["id"], POST_ALLOW),
            ow(roles["Moderator"]["id"], POST_ALLOW),
            ow(roles["Team"]["id"], POST_ALLOW),
        ] + ([ow(bot_role_id, BOT_ALLOW)] if bot_role_id else [])

    def overwrites_staff():
        return [
            ow(GUILD, 0, VIEW | SEND | READ | REACT | EMBED | ATTACH),
            ow(roles["Admin"]["id"], POST_ALLOW),
            ow(roles["Moderator"]["id"], POST_ALLOW),
            ow(roles["Team"]["id"], POST_ALLOW),
        ] + ([ow(bot_role_id, BOT_ALLOW)] if bot_role_id else [])

    def overwrites_spoilers():
        return [
            ow(GUILD, 0, VIEW | SEND | READ | REACT | EMBED | ATTACH | CREATE_THREADS | SEND_THREADS),
            ow(roles["Spoilers"]["id"], CHAT_ALLOW),
            ow(roles["Admin"]["id"], POST_ALLOW),
            ow(roles["Moderator"]["id"], POST_ALLOW),
            ow(roles["Team"]["id"], POST_ALLOW),
        ] + ([ow(bot_role_id, BOT_ALLOW)] if bot_role_id else [])

    def overwrites_open():
        return [ow(GUILD, CHAT_ALLOW, 0)]

    def overwrites_readonly_channel():
        # channel-level variant (needed when the parent category is open)
        return [
            ow(GUILD, READONLY_ALLOW, READONLY_DENY),
            ow(roles["Admin"]["id"], POST_ALLOW),
            ow(roles["Moderator"]["id"], POST_ALLOW),
            ow(roles["Team"]["id"], POST_ALLOW),
        ] + ([ow(bot_role_id, BOT_ALLOW)] if bot_role_id else [])

    # ---------------------------------------------------------- channels
    chans = c.get(f"/guilds/{GUILD}/channels")

    def find_channel(ctype: int, name: str):
        for ch in c.get(f"/guilds/{GUILD}/channels"):
            if ch["type"] == ctype and ch["name"] == name:
                return ch
        return None

    def ensure_category(name: str, position: int, overwrites):
        ch = find_channel(4, name)
        if ch is None:
            ch = c.send("POST", f"/guilds/{GUILD}/channels",
                        {"name": name, "type": 4, "position": position, "permission_overwrites": overwrites or []})
            print("category created:", name, ch["id"])
        else:
            c.send("PATCH", f"/channels/{ch['id']}", {"position": position, "permission_overwrites": overwrites or []})
            print("category updated:", name, ch["id"])
        time.sleep(0.25)
        return ch

    def ensure_text(name: str, parent_id: str, position: int, topic: str, overwrites=None):
        ch = find_channel(0, name)
        payload = {"name": name, "type": 0, "parent_id": parent_id, "position": position, "topic": topic}
        if overwrites is not None:
            payload["permission_overwrites"] = overwrites
        if ch is None:
            ch = c.send("POST", f"/guilds/{GUILD}/channels", payload)
            print("channel created: #" + name, ch["id"])
        else:
            patch = {"parent_id": parent_id, "position": position, "topic": topic}
            if overwrites is not None:
                patch["permission_overwrites"] = overwrites
            c.send("PATCH", f"/channels/{ch['id']}", patch)
            print("channel updated: #" + name)
        time.sleep(0.25)
        return ch

    # --- START HERE
    cat_start = ensure_category("START HERE", 0, overwrites_readonly())
    ch_welcome = ensure_text("welcome", cat_start["id"], 0, "Welcome to Retold in Ink — start here", overwrites_readonly_channel())
    ch_rules = ensure_text("rules", cat_start["id"], 1, "Server rules", overwrites_readonly_channel())
    ch_announce = ensure_text("announcements", cat_start["id"], 2, "Big updates only (new recaps, channel news)", overwrites_readonly_channel())
    ch_roles = ensure_text("pick-your-roles", cat_start["id"], 3, "React to pick your ping / spoiler roles", overwrites_readonly_channel())

    # --- RETOLD IN INK
    cat_ink = ensure_category("RETOLD IN INK", 1, None)
    old_forum = find_channel(15, "series-suggestions")
    if old_forum is not None:
        c.req("DELETE", f"/channels/{old_forum['id']}")
        print("removed old forum channel: series-suggestions")
    ch_new_videos = ensure_text("new-videos", cat_ink["id"], 0, "Every new recap + Short lands here (pings Video Pings)", overwrites_readonly_channel())
    ensure_text("series-suggestions", cat_ink["id"], 1, "Vote on what gets recapped next — /suggest to add a series, react with its emoji to vote", overwrites_readonly_channel())
    ensure_text("suggestion-archive", cat_ink["id"], 2, "Archive of every suggested series", overwrites_readonly_channel())

    # --- COMMUNITY (reuse the default "Text Channels" category + #general)
    default_cat = find_channel(4, "Text Channels")
    if default_cat is not None and find_channel(4, "COMMUNITY") is None:
        c.send("PATCH", f"/channels/{default_cat['id']}", {"name": "COMMUNITY"})
        print("category renamed: Text Channels -> COMMUNITY")
    cat_comm = ensure_category("COMMUNITY", 2, None)
    general = find_channel(0, "general") or find_channel(0, "general-chat")
    if general is not None:
        c.send("PATCH", f"/channels/{general['id']}", {"name": "general-chat", "parent_id": cat_comm["id"], "position": 0,
                                                        "permission_overwrites": overwrites_open(), "topic": "General chat"})
        print("channel updated: #general-chat (was #general)")
    else:
        ensure_text("general-chat", cat_comm["id"], 0, "General chat", overwrites_open())
    ensure_text("theories", cat_comm["id"], 1, "Theories & speculation — tag spoilers", overwrites_open())
    ensure_text("recommendations", cat_comm["id"], 2, "What are you reading / recommending?", overwrites_open())
    ensure_text("fan-art-and-memes", cat_comm["id"], 3, "Fan art and memes", overwrites_open())

    # --- SPOILERS
    cat_spoilers = ensure_category("SPOILERS", 3, overwrites_spoilers())
    ensure_text("spoiler-talk", cat_spoilers["id"], 0, "Anything past the latest recap — Spoilers role only")

    # --- MANGARECAP (existing category; bot manages its children)
    cat_mr = find_channel(4, "MangaRecap")
    if cat_mr is not None:
        c.send("PATCH", f"/channels/{cat_mr['id']}", {"position": 4})
        print("category position: MangaRecap -> 4")

    # --- STAFF
    cat_staff = ensure_category("STAFF", 5, overwrites_staff())
    ensure_text("staff-chat", cat_staff["id"], 0, "Staff chat")
    ensure_text("content-plan", cat_staff["id"], 1, "What's being scripted / rendered next")
    ensure_text("pipeline-log", cat_staff["id"], 2, "Agent notes, publish checklist, QA links")
    ensure_text("mod-log", cat_staff["id"], 3, "Moderation actions")

    # ---------------------------------------------------------- messages
    def post_once(channel_id: str, title: str, embed: dict, reactions: list[str] | None = None):
        msgs = c.get(f"/channels/{channel_id}/messages", params={"limit": 20})
        existing = next(
            (m for m in msgs if m.get("author", {}).get("id") == bot_user["id"] and m.get("embeds")
             and m["embeds"][0].get("title") == title),
            None,
        )
        if existing is None:
            existing = c.send("POST", f"/channels/{channel_id}/messages", {"embeds": [embed]})
            print("posted:", title)
        else:
            c.send("PATCH", f"/channels/{channel_id}/messages/{existing['id']}", {"embeds": [embed]})
            print("updated:", title)
        for emoji in reactions or []:
            c.req("PUT", f"/channels/{channel_id}/messages/{existing['id']}/reactions/{urllib.parse.quote(emoji)}/@me")
            time.sleep(0.25)
        return existing["id"]

    welcome_embed = {
        "title": "Welcome to Retold in Ink",
        "description": (
            "Long-form **manhwa & manga recaps**, Shorts, and the community around them.\n\n"
            "▶ **New videos** — every recap and Short lands in <#%s>.\n"
            "📚 **Series hubs** — every series we cover has its own channel under **MangaRecap**. "
            "The hub shows total & covered chapters plus every video; talk about that series in its thread.\n"
            "🎭 **Pings & spoilers** — pick roles in <#%s>.\n"
            "💬 **Chat** — <#general-chat-id> for general talk, <#series-suggestions-id> for requests."
        ) % (ch_new_videos["id"], ch_roles["id"]),
        "color": 0x913FE2,
        "footer": {"text": "Retold in Ink"},
    }
    # fill the last two channel ids now that community channels exist
    channels_now = {ch["name"]: ch["id"] for ch in c.get(f"/guilds/{GUILD}/channels")}
    welcome_embed["description"] = welcome_embed["description"].replace(
        "<#general-chat-id>", f"<#{channels_now.get('general-chat', '')}>"
    ).replace("<#series-suggestions-id>", f"<#{channels_now.get('series-suggestions', '')}>")

    rules_embed = {
        "title": "Rules",
        "description": (
            "**1. Be decent.** No harassment, hate speech, or personal attacks.\n\n"
            "**2. Keep spoilers contained.** Anything past the latest recap goes in <#%s> or behind spoiler tags. "
            "`#general-chat` and the series threads stay spoiler-free.\n\n"
            "**3. No spam or self-promo** without a moderator's OK.\n\n"
            "**4. Post in the right place.** Series talk → that series' `chat` thread · general → `#general-chat` · "
            "requests → `#series-suggestions`.\n\n"
            "**5. Staff word is final.** If something's unclear, ask a moderator."
        ) % channels_now.get("spoiler-talk", ""),
        "color": 0x913FE2,
        "footer": {"text": "Retold in Ink · be kind, have fun"},
    }
    roles_embed = {
        "title": "Pick your roles",
        "description": (
            "React to this message to toggle a role — remove your reaction to drop it.\n\n"
            f"{EMOJI_VIDEO} **Video Pings** — pinged when a new recap or Short drops\n"
            f"{EMOJI_CHAPTER} **Chapter Pings** — pinged when a tracked series gets a new chapter\n"
            f"{EMOJI_PRODUCTION} **Production Pings** — pinged when a suggested series enters production\n"
            f"{EMOJI_SPOILERS} **Spoilers** — unlocks <#{channels_now.get('spoiler-talk', '')}>"
        ),
        "color": 0x913FE2,
        "footer": {"text": "Retold in Ink · roles update instantly"},
    }

    post_once(ch_welcome["id"], "Welcome to Retold in Ink", welcome_embed)
    post_once(ch_rules["id"], "Rules", rules_embed)
    post_once(ch_roles["id"], "Pick your roles", roles_embed, reactions=[EMOJI_VIDEO, EMOJI_CHAPTER, EMOJI_PRODUCTION, EMOJI_SPOILERS])

    print("\nDone. Server layout:")
    for cat in sorted(c.get(f"/guilds/{GUILD}/channels"), key=lambda x: (x.get("position", 0), x["id"])):
        if cat["type"] == 4:
            print("  [" + cat["name"] + "]")
            for ch in c.get(f"/guilds/{GUILD}/channels"):
                if ch.get("parent_id") == cat["id"]:
                    print("     #" + ch["name"])


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("SETUP FAILED:", exc, file=sys.stderr)
        raise SystemExit(1)
