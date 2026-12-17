from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS series (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    source_site TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL DEFAULT '',
    cover_url TEXT NOT NULL DEFAULT '',
    banner_url TEXT NOT NULL DEFAULT '',
    banner_panels TEXT NOT NULL DEFAULT '[]',
    aliases TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'active',
    channel_id INTEGER,
    hub_message_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS youtube_links (
    id TEXT PRIMARY KEY,
    series_id TEXT NOT NULL,
    video_url TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    chapters_covered TEXT NOT NULL DEFAULT '',
    thumbnail_url TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    published_at TEXT,
    added_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(series_id, video_url)
);

CREATE TABLE IF NOT EXISTS chapters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    series_id TEXT NOT NULL,
    number TEXT,
    title TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    published_at TEXT,
    first_seen_at TEXT NOT NULL,
    announced INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_chapters_series_url ON chapters(series_id, url);

CREATE TABLE IF NOT EXISTS config (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS suggestions (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    site TEXT NOT NULL DEFAULT 'other',
    kind TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    author_id TEXT NOT NULL DEFAULT '',
    author_name TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'New',
    page INTEGER NOT NULL DEFAULT 0,
    slot INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
"""

SERIES_COLUMNS = {
    "title",
    "description",
    "source_site",
    "source_url",
    "cover_url",
    "banner_url",
    "banner_panels",
    "aliases",
    "status",
    "channel_id",
    "hub_message_id",
}
YOUTUBE_COLUMNS = {"title", "chapters_covered", "thumbnail_url", "description", "published_at", "video_url"}
JSON_SERIES_COLUMNS = {"aliases", "banner_panels"}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def _series(row: sqlite3.Row | None) -> dict[str, Any] | None:
    d = _row(row)
    if d is None:
        return None
    for key in ("aliases", "banner_panels"):
        try:
            d[key] = json.loads(d.get(key) or "[]")
        except json.JSONDecodeError:
            d[key] = []
    return d


class Repo:
    """SQLite repository. One connection, guarded by an RLock (single process)."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def init(self) -> None:
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._migrate()
            self._conn.commit()

    def _migrate(self) -> None:
        """Add columns introduced after the first schema to existing databases."""
        series_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(series)")}
        if "banner_url" not in series_cols:
            self._conn.execute("ALTER TABLE series ADD COLUMN banner_url TEXT NOT NULL DEFAULT ''")
        if "banner_panels" not in series_cols:
            self._conn.execute("ALTER TABLE series ADD COLUMN banner_panels TEXT NOT NULL DEFAULT '[]'")
        yt_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(youtube_links)")}
        if "thumbnail_url" not in yt_cols:
            self._conn.execute("ALTER TABLE youtube_links ADD COLUMN thumbnail_url TEXT NOT NULL DEFAULT ''")

    # ------------------------------------------------------------------ config
    def get_config(self, key: str, default: str | None = None) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT value FROM config WHERE key=?", (key,)).fetchone()
        return row["value"] if row is not None else default

    def set_config(self, key: str, value: str | None) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO config (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
            self._conn.commit()

    def delete_config(self, key: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM config WHERE key=?", (key,))
            self._conn.commit()

    # ------------------------------------------------------------------ series
    def get_series(self, series_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM series WHERE id=?", (series_id,)).fetchone()
        return _series(row)

    def list_series(self, include_inactive: bool = True) -> list[dict[str, Any]]:
        sql = "SELECT * FROM series"
        if not include_inactive:
            sql += " WHERE status != 'archived'"
        sql += " ORDER BY title COLLATE NOCASE"
        with self._lock:
            rows = self._conn.execute(sql).fetchall()
        return [_series(r) for r in rows if r is not None]  # type: ignore[misc]

    def find_series(self, query: str) -> dict[str, Any] | None:
        q = (query or "").strip()
        if not q:
            return None
        lowered = q.casefold()
        for s in self.list_series():
            if s["id"].casefold() == lowered or s["title"].casefold() == lowered:
                return s
        for s in self.list_series():
            if any(str(a).casefold() == lowered for a in s.get("aliases") or []):
                return s
        # substring fallback (id, title, alias)
        for s in self.list_series():
            hay = " ".join([s["id"], s["title"], *map(str, s.get("aliases") or [])]).casefold()
            if lowered in hay:
                return s
        return None

    def create_series(
        self,
        *,
        id: str,
        title: str,
        description: str = "",
        source_site: str = "",
        source_url: str = "",
        cover_url: str = "",
        banner_url: str = "",
        banner_panels: Iterable[str] | None = None,
        aliases: Iterable[str] | None = None,
        status: str = "active",
    ) -> dict[str, Any]:
        now = now_iso()
        with self._lock:
            self._conn.execute(
                "INSERT INTO series (id, title, description, source_site, source_url, cover_url, banner_url, banner_panels, "
                "aliases, status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    id,
                    title,
                    description,
                    source_site,
                    source_url,
                    cover_url,
                    banner_url,
                    json.dumps(list(banner_panels or [])),
                    json.dumps(list(aliases or [])),
                    status,
                    now,
                    now,
                ),
            )
            self._conn.commit()
        return self.get_series(id)  # type: ignore[return-value]

    def update_series(self, series_id: str, **fields: Any) -> dict[str, Any] | None:
        updates: dict[str, Any] = {}
        for k, v in fields.items():
            if k not in SERIES_COLUMNS or v is None:
                continue
            if k in JSON_SERIES_COLUMNS:
                v = json.dumps(list(v))
            updates[k] = v
        if not updates:
            return self.get_series(series_id)
        updates["updated_at"] = now_iso()
        cols = ", ".join(f"{k}=?" for k in updates)
        with self._lock:
            self._conn.execute(f"UPDATE series SET {cols} WHERE id=?", (*updates.values(), series_id))
            self._conn.commit()
        return self.get_series(series_id)

    def delete_series(self, series_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM series WHERE id=?", (series_id,))
            self._conn.execute("DELETE FROM youtube_links WHERE series_id=?", (series_id,))
            self._conn.execute("DELETE FROM chapters WHERE series_id=?", (series_id,))
            self._conn.commit()
        return cur.rowcount > 0

    # ------------------------------------------------------------ suggestions
    SUGGESTION_COLUMNS = {"title", "site", "kind", "url", "note", "author_id", "author_name", "status", "page", "slot"}

    def list_suggestions(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT rowid AS _seq, * FROM suggestions ORDER BY page ASC, slot ASC").fetchall()
        return [dict(r) for r in rows]

    def get_suggestion(self, query: str) -> dict[str, Any] | None:
        q = (query or "").strip()
        if not q:
            return None
        lowered = q.casefold()
        rows = self.list_suggestions()
        for s in rows:
            if s["id"].casefold() == lowered or s["title"].casefold() == lowered:
                return s
        for s in rows:
            if lowered in s["title"].casefold():
                return s
        return None

    def add_suggestion(
        self,
        *,
        id: str,
        title: str,
        site: str = "other",
        kind: str = "",
        url: str = "",
        note: str = "",
        author_id: str = "",
        author_name: str = "",
        status: str = "New",
        page: int = 0,
        slot: int = 0,
    ) -> dict[str, Any]:
        now = now_iso()
        with self._lock:
            self._conn.execute(
                "INSERT INTO suggestions (id, title, site, kind, url, note, author_id, author_name, status, page, slot, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (id, title, site, kind, url, note, author_id, author_name, status, int(page), int(slot), now),
            )
            self._conn.commit()
        return self.get_suggestion(id)  # type: ignore[return-value]

    def update_suggestion(self, suggestion_id: str, **fields: Any) -> dict[str, Any] | None:
        updates = {k: v for k, v in fields.items() if k in self.SUGGESTION_COLUMNS and v is not None}
        if updates:
            cols = ", ".join(f"{k}=?" for k in updates)
            with self._lock:
                self._conn.execute(f"UPDATE suggestions SET {cols} WHERE id=?", (*updates.values(), suggestion_id))
                self._conn.commit()
        with self._lock:
            row = self._conn.execute("SELECT * FROM suggestions WHERE id=?", (suggestion_id,)).fetchone()
        return _row(row)

    # ------------------------------------------------------------ youtube links
    def get_youtube_by_url(self, series_id: str, video_url: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM youtube_links WHERE series_id=? AND video_url=?", (series_id, video_url)
            ).fetchone()
        return _row(row)

    def get_youtube(self, youtube_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM youtube_links WHERE id=?", (youtube_id,)).fetchone()
        return _row(row)

    def upsert_youtube(
        self,
        series_id: str,
        video_url: str,
        *,
        title: str = "",
        chapters_covered: str = "",
        thumbnail_url: str = "",
        description: str = "",
        published_at: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        now = now_iso()
        existing = self.get_youtube_by_url(series_id, video_url)
        with self._lock:
            if existing:
                self._conn.execute(
                    "UPDATE youtube_links SET title=?, chapters_covered=?, thumbnail_url=?, description=?, published_at=?, updated_at=? WHERE id=?",
                    (title, chapters_covered, thumbnail_url, description, published_at, now, existing["id"]),
                )
                self._conn.commit()
                created = False
                yid = existing["id"]
            else:
                yid = uuid.uuid4().hex
                self._conn.execute(
                    "INSERT INTO youtube_links (id, series_id, video_url, title, chapters_covered, thumbnail_url, description, published_at, added_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (yid, series_id, video_url, title, chapters_covered, thumbnail_url, description, published_at, now, now),
                )
                self._conn.commit()
                created = True
        return self.get_youtube(yid), created  # type: ignore[return-value]

    def update_youtube(self, youtube_id: str, **fields: Any) -> dict[str, Any] | None:
        updates: dict[str, Any] = {}
        for k, v in fields.items():
            if k in YOUTUBE_COLUMNS and v is not None:
                updates[k] = v
        if not updates:
            return self.get_youtube(youtube_id)
        updates["updated_at"] = now_iso()
        cols = ", ".join(f"{k}=?" for k in updates)
        with self._lock:
            self._conn.execute(f"UPDATE youtube_links SET {cols} WHERE id=?", (*updates.values(), youtube_id))
            self._conn.commit()
        return self.get_youtube(youtube_id)

    def delete_youtube(self, series_id: str, video_url: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM youtube_links WHERE series_id=? AND video_url=?", (series_id, video_url)
            )
            self._conn.commit()
        return cur.rowcount > 0

    def list_youtube(self, series_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if series_id is None:
                rows = self._conn.execute(
                    "SELECT rowid AS _seq, * FROM youtube_links "
                    "ORDER BY COALESCE(published_at, added_at) DESC, added_at DESC, rowid DESC"
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT rowid AS _seq, * FROM youtube_links WHERE series_id=? "
                    "ORDER BY COALESCE(published_at, added_at) DESC, added_at DESC, rowid DESC",
                    (series_id,),
                ).fetchall()
        return [dict(r) for r in rows]

    # ---------------------------------------------------------------- chapters
    def count_chapters(self, series_id: str) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS n FROM chapters WHERE series_id=?", (series_id,)).fetchone()
        return int(row["n"])

    def ingest_chapters(self, series_id: str, items: Iterable[dict[str, Any]]) -> dict[str, Any]:
        now = now_iso()
        with self._lock:
            baseline = self.count_chapters(series_id) == 0
            inserted: list[dict[str, Any]] = []
            for it in items:
                url = (it.get("url") or "").strip()
                title = (it.get("title") or "").strip()
                if not url and not title:
                    continue
                cur = self._conn.execute(
                    "INSERT OR IGNORE INTO chapters (series_id, number, title, url, published_at, first_seen_at, announced) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        series_id,
                        str(it.get("number")) if it.get("number") is not None else None,
                        title,
                        url,
                        it.get("published_at"),
                        now,
                        1 if baseline else 0,
                    ),
                )
                if cur.rowcount:
                    inserted.append(
                        {
                            "id": cur.lastrowid,
                            "number": str(it.get("number")) if it.get("number") is not None else None,
                            "title": title,
                            "url": url,
                            "published_at": it.get("published_at"),
                        }
                    )
            self._conn.commit()
        return {"baseline": baseline, "inserted": inserted, "new": [] if baseline else inserted}

    def list_chapters(self, series_id: str, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM chapters WHERE series_id=? "
                "ORDER BY CAST(number AS INTEGER) DESC, COALESCE(published_at, first_seen_at) DESC, id DESC LIMIT ?",
                (series_id, max(1, int(limit))),
            ).fetchall()
        return [dict(r) for r in rows]

    def latest_chapter(self, series_id: str) -> dict[str, Any] | None:
        items = self.list_chapters(series_id, limit=1)
        return items[0] if items else None

    def mark_chapters_announced(self, ids: Iterable[int]) -> None:
        ids = [int(i) for i in ids]
        if not ids:
            return
        placeholders = ",".join("?" for _ in ids)
        with self._lock:
            self._conn.execute(f"UPDATE chapters SET announced=1 WHERE id IN ({placeholders})", ids)
            self._conn.commit()
