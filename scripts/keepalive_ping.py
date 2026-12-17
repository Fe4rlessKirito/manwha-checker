"""Local fallback keep-alive pinger for the FadeHost free web address.

The free web address sleeps after its idle window; any request resets it.
Use a hosted monitor (cron-job.org / UptimeRobot) for 24/7; this script is a
stdlib-only fallback that runs while your PC is on.

Usage:
  python scripts/keepalive_ping.py https://name.fadehost.app/health --every 300
  python scripts/keepalive_ping.py https://name.fadehost.app/health --once
"""

from __future__ import annotations

import argparse
import datetime
import time
import urllib.request


def ping(url: str, timeout: float = 20.0) -> tuple[int, str]:
    req = urllib.request.Request(url, headers={"User-Agent": "mangarecap-keepalive/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - explicit user-supplied URL
        return int(resp.status), resp.read(200).decode("utf-8", "replace")


def main() -> None:
    ap = argparse.ArgumentParser(description="Ping a health URL on a fixed interval.")
    ap.add_argument("url", help="Health endpoint, e.g. https://name.fadehost.app/health")
    ap.add_argument("--every", type=int, default=300, help="Seconds between pings (default 300 = 5 min)")
    ap.add_argument("--once", action="store_true", help="Ping once and exit")
    args = ap.parse_args()

    while True:
        ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            status, body = ping(args.url)
            print(f"{ts}  {status}  {body.strip()[:120]}")
        except Exception as exc:
            print(f"{ts}  FAILED  {exc}")
        if args.once:
            break
        time.sleep(max(30, args.every))


if __name__ == "__main__":
    main()
