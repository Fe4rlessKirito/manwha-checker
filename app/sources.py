"""Chapter checkers modeled on Hakuneko's connectors.

The upstream connector logic lives in third_party/hakuneko/src/web/mjs/connectors.
Two adapters are ported to Python so the bot can run headless on a server:

  * ``asura``  - Asura Scans (asurascans.com). The site is an Astro app that
                 embeds the chapter list as JSON inside an <astro-island> tag
                 (the ChapterListReact component props).
  * ``wordpress_mangastream`` - generic WordPress Mangastream theme
                 (div#chapterlist ... a > span.chapternum), the same selector
                 Hakuneko's WordPressMangastream.mjs uses.
"""

from __future__ import annotations

import html as html_lib
import json
import logging
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

log = logging.getLogger("mangarecap.sources")

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class SourceError(RuntimeError):
    pass


@dataclass
class ChapterInfo:
    number: str | None
    title: str
    url: str
    published_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "number": self.number,
            "title": self.title,
            "url": self.url,
            "published_at": self.published_at,
        }


def _clean_title(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())


def _number_from_text(text: str) -> str | None:
    m = re.search(r"(?:chapter|ch\.?|episode|ep\.?)\s*([0-9]+(?:\.[0-9]+)?)", text, re.I)
    if m:
        return m.group(1)
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)", text)
    return m.group(1) if m else None


def _sort_key(ch: ChapterInfo) -> tuple[float, str]:
    try:
        return (float(ch.number) if ch.number is not None else -1.0, ch.title)
    except ValueError:
        return (-1.0, ch.title)


class ChapterSource:
    name: str = ""
    label: str = ""

    async def fetch_chapters(self, series_url: str) -> list[ChapterInfo]:
        raise NotImplementedError


# --------------------------------------------------------------------------- Asura
def _decode_astro(value: Any) -> Any:
    """Decode Astro's island props serialization: [kind, payload] tuples."""
    if isinstance(value, list):
        if len(value) == 2 and isinstance(value[0], int):
            kind, payload = value
            if kind == 1:  # array
                return [_decode_astro(v) for v in payload]
            if kind == 0:  # plain value
                return _decode_astro(payload)
            if kind == 3:  # Date (already a string in props JSON)
                return payload
            return payload
        return [_decode_astro(v) for v in value]
    if isinstance(value, dict):
        return {k: _decode_astro(v) for k, v in value.items()}
    return value


def parse_asura_chapters(html: str, canonical_url: str) -> list[ChapterInfo]:
    """Extract the ChapterListReact props from an Asura series page."""
    canonical_url = canonical_url.rstrip("/")
    for tag in re.findall(r"<astro-island\b[^>]*>", html):
        if "ChapterListReact" not in tag:
            continue
        m = re.search(r'props="([^"]*)"', tag)
        if not m:
            continue
        props = json.loads(html_lib.unescape(m.group(1)))
        chapters = _decode_astro(props.get("chapters"))
        if not isinstance(chapters, list):
            continue
        out: list[ChapterInfo] = []
        for ch in chapters:
            if not isinstance(ch, dict):
                continue
            number = ch.get("number")
            number_s = str(number) if number is not None else None
            slug = ch.get("slug")
            if number_s is not None:
                url = f"{canonical_url}/chapter/{number_s}"
            elif slug:
                url = f"{canonical_url}/chapter/{slug}"
            else:
                continue
            title = _clean_title(str(ch.get("title") or ""))
            if not title:
                title = f"Chapter {number_s}" if number_s else "Chapter"
            out.append(
                ChapterInfo(
                    number=number_s,
                    title=title,
                    url=url,
                    published_at=ch.get("published_at"),
                )
            )
        out.sort(key=_sort_key, reverse=True)
        return out
    raise SourceError("Asura: ChapterListReact props not found in page (site markup may have changed).")


class AsuraScansSource(ChapterSource):
    name = "asura"
    label = "Asura Scans (asurascans.com)"

    def __init__(self, timeout: float = 30.0):
        self.timeout = timeout

    async def fetch_chapters(self, series_url: str) -> list[ChapterInfo]:
        url = (series_url or "").strip()
        if not url:
            raise SourceError("Asura: series_url is empty")
        if not url.startswith(("http://", "https://")):
            url = "https://asurascans.com/comics/" + url.strip("/")
        headers = {
            "User-Agent": UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        async with httpx.AsyncClient(headers=headers, follow_redirects=True, timeout=self.timeout) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            canonical = str(resp.url).rstrip("/")
            return parse_asura_chapters(resp.text, canonical)


# ----------------------------------------------------- WordPress Mangastream theme
def parse_wordpress_mangastream_chapters(html: str, page_url: str) -> list[ChapterInfo]:
    soup = BeautifulSoup(html, "html.parser")
    anchors = soup.select("div#chapterlist ul li div.eph-num a")
    if not anchors:
        anchors = soup.select("div#chapterlist a")
    out: list[ChapterInfo] = []
    for a in anchors:
        href = a.get("href") or ""
        if not href or href.startswith("javascript:"):
            continue
        title_el = a.select_one("span.chapternum")
        title = _clean_title(title_el.get_text(" ", strip=True) if title_el else a.get_text(" ", strip=True))
        if not title:
            continue
        out.append(
            ChapterInfo(
                number=_number_from_text(title),
                title=title,
                url=urljoin(page_url, href),
            )
        )
    out.sort(key=_sort_key, reverse=True)
    return out


class WordPressMangastreamSource(ChapterSource):
    name = "wordpress_mangastream"
    label = "Generic WordPress Mangastream theme"

    def __init__(self, timeout: float = 30.0):
        self.timeout = timeout

    async def fetch_chapters(self, series_url: str) -> list[ChapterInfo]:
        url = (series_url or "").strip()
        if not url.startswith(("http://", "https://")):
            raise SourceError("wordpress_mangastream: series_url must be a full http(s) URL")
        headers = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}
        async with httpx.AsyncClient(headers=headers, follow_redirects=True, timeout=self.timeout) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            chapters = parse_wordpress_mangastream_chapters(resp.text, str(resp.url))
        if not chapters:
            raise SourceError("wordpress_mangastream: no chapters parsed (selector may not match this site).")
        return chapters


def parse_madara_chapters(html: str, page_url: str) -> list[ChapterInfo]:
    soup = BeautifulSoup(html, "html.parser")
    anchors = (
        soup.select("li.wp-manga-chapter > a")
        or soup.select("li.wp-manga-chapter a")
        or soup.select(".wp-manga-chapter a")
    )
    out: list[ChapterInfo] = []
    for a in anchors:
        href = (a.get("href") or "").strip()
        if not href or href.startswith("javascript:"):
            continue
        title = _clean_title(a.get_text(" ", strip=True))
        if not title:
            continue
        out.append(ChapterInfo(number=_number_from_text(title), title=title, url=urljoin(page_url, href)))
    out.sort(key=_sort_key, reverse=True)
    return out


class WordPressMadaraSource(ChapterSource):
    """WordPress Madara theme (MangaSushi and many similar sites).

    The chapter list is lazy-loaded by the theme: the series page contains
    <div id="manga-chapters-holder" data-id="N"> and JS POSTs to {series_url}ajax/chapters/.
    Older Madara installs use admin-ajax action=manga_get_chapters with that data-id.
    """

    name = "wordpress_madara"
    label = "WordPress Madara theme (MangaSushi & similar)"

    def __init__(self, timeout: float = 30.0):
        self.timeout = timeout

    async def fetch_chapters(self, series_url: str) -> list[ChapterInfo]:
        url = (series_url or "").strip().split("#")[0].split("?")[0]
        if not url.startswith(("http://", "https://")):
            raise SourceError("wordpress_madara: series_url must be a full http(s) URL")
        if not url.endswith("/"):
            url += "/"
        headers = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}
        async with httpx.AsyncClient(headers=headers, follow_redirects=True, timeout=self.timeout) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            page_url = str(resp.url).split("#")[0].split("?")[0]
            if not page_url.endswith("/"):
                page_url += "/"
            chapters = parse_madara_chapters(resp.text, page_url)
            ajax_headers = {"Referer": page_url, "X-Requested-With": "XMLHttpRequest"}
            if not chapters:
                r2 = await client.post(page_url + "ajax/chapters/", headers=ajax_headers)
                if r2.status_code == 200 and r2.text.strip():
                    chapters = parse_madara_chapters(r2.text, page_url)
            if not chapters:
                m = re.search(r'id="manga-chapters-holder"[^>]*data-id="(\d+)"', resp.text) or re.search(
                    r'data-id="(\d+)"[^>]*id="manga-chapters-holder"', resp.text
                )
                if m:
                    host = urlparse(page_url).hostname or ""
                    r3 = await client.post(
                        f"https://{host}/wp-admin/admin-ajax.php",
                        data={"action": "manga_get_chapters", "manga": m.group(1)},
                        headers={**ajax_headers, "Content-Type": "application/x-www-form-urlencoded"},
                    )
                    if r3.status_code == 200 and r3.text.strip():
                        chapters = parse_madara_chapters(r3.text, page_url)
        if not chapters:
            raise SourceError("wordpress_madara: no chapters parsed (check the series URL or the theme may have changed).")
        return chapters


def parse_weebcentral_chapters(html: str, base: str) -> list[ChapterInfo]:
    soup = BeautifulSoup(html, "html.parser")
    out: list[ChapterInfo] = []
    for a in soup.select('a[href*="/chapters/"]'):
        href = (a.get("href") or "").strip()
        if not href:
            continue
        title_el = a.select_one("span.grow span")
        title = _clean_title(title_el.get_text(" ", strip=True) if title_el else a.get_text(" ", strip=True))
        if not title:
            continue
        out.append(ChapterInfo(number=_number_from_text(title), title=title, url=urljoin(base + "/", href)))
    out.sort(key=_sort_key, reverse=True)
    return out


class WeebCentralSource(ChapterSource):
    """Weeb Central — chapter list lives at {base}/series/{id}/full-chapter-list."""

    name = "weebcentral"
    label = "Weeb Central (weebcentral.com)"

    def __init__(self, timeout: float = 30.0):
        self.timeout = timeout

    async def fetch_chapters(self, series_url: str) -> list[ChapterInfo]:
        url = (series_url or "").strip()
        if not url.startswith(("http://", "https://")):
            raise SourceError("weebcentral: series_url must be a full http(s) URL")
        m = re.search(r"/series/([^/?#]+)", url)
        if not m:
            raise SourceError("weebcentral: series_url must contain /series/<id>/<slug>")
        series_id = m.group(1)
        host = urlparse(url).hostname or "weebcentral.com"
        base = f"https://{host}"
        headers = {
            "User-Agent": UA,
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": base + "/",
        }
        async with httpx.AsyncClient(headers=headers, follow_redirects=True, timeout=self.timeout) as client:
            resp = await client.get(f"{base}/series/{series_id}/full-chapter-list")
            resp.raise_for_status()
            chapters = parse_weebcentral_chapters(resp.text, base)
        if not chapters:
            raise SourceError("weebcentral: no chapters parsed (check the series URL).")
        return chapters


SOURCES: dict[str, ChapterSource] = {
    "asura": AsuraScansSource(),
    "wordpress_mangastream": WordPressMangastreamSource(),
    "wordpress_madara": WordPressMadaraSource(),
    "weebcentral": WeebCentralSource(),
}

SOURCE_ALIASES = {
    "asura": "asura",
    "asurascans": "asura",
    "asura-scans": "asura",
    "asura_scans": "asura",
    "wordpress": "wordpress_mangastream",
    "wordpress_mangastream": "wordpress_mangastream",
    "mangastream": "wordpress_mangastream",
    "wordpress_madara": "wordpress_madara",
    "madara": "wordpress_madara",
    "mangasushi": "wordpress_madara",
    "manga-sushi": "wordpress_madara",
    "sushi": "wordpress_madara",
    "weebcentral": "weebcentral",
    "weeb-central": "weebcentral",
    "weeb": "weebcentral",
}


def resolve_source_name(site: str | None, series_url: str | None) -> str | None:
    if site:
        key = site.strip().casefold()
        if key in SOURCE_ALIASES:
            return SOURCE_ALIASES[key]
        if key in SOURCES:
            return key
    host = ""
    try:
        host = (urlparse(series_url or "").hostname or "").casefold()
    except ValueError:
        host = ""
    if "asurascans" in host or "asuratoon" in host:
        return "asura"
    if "weebcentral" in host:
        return "weebcentral"
    if "mangasushi" in host:
        return "wordpress_madara"
    if host:
        return "wordpress_mangastream"
    return None


def get_source(site: str | None, series_url: str | None) -> ChapterSource | None:
    name = resolve_source_name(site, series_url)
    return SOURCES.get(name) if name else None


def list_sources() -> list[dict[str, str]]:
    return [{"name": s.name, "label": s.label} for s in SOURCES.values()]
