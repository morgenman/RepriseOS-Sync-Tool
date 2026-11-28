"""The indexer's cache: one row per audio file on the iPod, stored on the iPod.

Rows keep tag data (so unchanged files are never re-read), the stable track ID
and database ID, and play statistics merged back from the device.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from dataclasses import dataclass

SCHEMA = """
CREATE TABLE IF NOT EXISTS tracks (
    path TEXT PRIMARY KEY,      -- relative to the iPod root, '/'-separated
    size INTEGER NOT NULL,
    mtime INTEGER NOT NULL,
    id INTEGER NOT NULL UNIQUE, -- mhit track id (stable)
    dbid INTEGER NOT NULL,      -- mhit 64-bit dbid (stable)
    added INTEGER NOT NULL,     -- unix seconds first seen
    tags TEXT,                  -- json from tags.read(), NULL when unreadable
    error TEXT,
    playcount INTEGER NOT NULL DEFAULT 0,
    skipcount INTEGER NOT NULL DEFAULT 0,
    rating INTEGER NOT NULL DEFAULT 0,
    last_played INTEGER NOT NULL DEFAULT 0,
    last_skipped INTEGER NOT NULL DEFAULT 0,
    bookmark INTEGER NOT NULL DEFAULT 0   -- resume position, ms (podcasts)
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


@dataclass
class Row:
    path: str
    size: int
    mtime: int
    id: int
    dbid: int
    added: int
    tags: dict | None
    error: str | None
    playcount: int = 0
    skipcount: int = 0
    rating: int = 0
    last_played: int = 0
    last_skipped: int = 0
    bookmark: int = 0

    def content_key(self):
        """Identity used to recognise a moved/renamed file."""
        t = self.tags or {}
        return (self.size, t.get("title"), t.get("artist"), t.get("album"),
                (t.get("length_ms") or 0) // 1000)


class Cache:
    def __init__(self, path: str):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript(SCHEMA)
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(tracks)")}
        if "bookmark" not in cols:  # caches written before podcast support
            self.db.execute("ALTER TABLE tracks ADD COLUMN bookmark INTEGER NOT NULL DEFAULT 0")

    def close(self):
        self.db.commit()
        self.db.close()

    # ------------------------------------------------------------ meta
    def get_meta(self, key, default=None):
        r = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(r[0]) if r else default

    def set_meta(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, json.dumps(value)))

    # ------------------------------------------------------------ rows
    def rows(self) -> dict[str, Row]:
        out = {}
        for r in self.db.execute(
                "SELECT path,size,mtime,id,dbid,added,tags,error,playcount,skipcount,"
                "rating,last_played,last_skipped,bookmark FROM tracks"):
            out[r[0]] = Row(r[0], r[1], r[2], r[3], r[4], r[5],
                            json.loads(r[6]) if r[6] else None, r[7], *r[8:])
        return out

    def put(self, row: Row):
        self.db.execute(
            "INSERT OR REPLACE INTO tracks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (row.path, row.size, row.mtime, row.id, row.dbid, row.added,
             json.dumps(row.tags, ensure_ascii=False) if row.tags is not None else None,
             row.error, row.playcount, row.skipcount, row.rating, row.last_played,
             row.last_skipped, row.bookmark))

    def delete(self, path: str):
        self.db.execute("DELETE FROM tracks WHERE path=?", (path,))

    def commit(self):
        self.db.commit()


def now() -> int:
    return int(time.time())
