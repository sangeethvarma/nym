"""SQLite-backed list state: items, buckets, undo and round history.

One database file per list.  Nothing here knows about the UI.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Iterator

from . import profile as P
from .profile import QUEUE

SORTS = {
    "manual": "Manual order",
    "title": "Title A→Z",
    "title_desc": "Title Z→A",
    "status": "Status",
    "tag": "Tag",
}


def data_dir() -> Path:
    base = os.environ.get("NYM_DATA_DIR")
    if base:
        return Path(base)
    xdg = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(xdg) / "nym"


def config_dir() -> Path:
    base = os.environ.get("NYM_CONFIG_DIR")
    if base:
        return Path(base)
    xdg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(xdg) / "nym"


def slug(name: str) -> str:
    s = re.sub(r"[^\w.-]+", "-", name.strip()).strip("-").lower()
    if not s:
        raise ValueError("list name is empty")
    return s


def list_path(name: str) -> Path:
    return data_dir() / f"{slug(name)}.db"


def existing_lists() -> list[str]:
    d = data_dir()
    return sorted(p.stem for p in d.glob("*.db")) if d.exists() else []


@dataclass
class Item:
    key: str
    title: str
    details: dict = field(default_factory=dict)

    @classmethod
    def make(cls, key: str, title: str | None = None, details: dict | None = None) -> "Item":
        return cls(str(key).strip(), (title if title is not None else str(key)).strip(), details or {})


@dataclass
class View:
    """What the queue pane shows; persisted so it survives sessions."""
    sort: str = "manual"
    statuses: list[str] | None = None   # None = every status
    tags: list[str] = field(default_factory=list)
    text: str = ""

    @property
    def filtered(self) -> bool:
        return self.statuses is not None or bool(self.tags) or bool(self.text)


SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS items (
    key        TEXT PRIMARY KEY,
    title      TEXT NOT NULL,
    details    TEXT NOT NULL DEFAULT '{}',
    bucket     TEXT NOT NULL DEFAULT 'queue',
    notes      TEXT NOT NULL DEFAULT '',
    tags       TEXT NOT NULL DEFAULT '[]',
    status     TEXT NOT NULL DEFAULT '',
    status_src TEXT NOT NULL DEFAULT '',
    pos        INTEGER NOT NULL,
    skips      INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS items_bucket ON items(bucket);
CREATE TABLE IF NOT EXISTS events (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      REAL NOT NULL,
    round   INTEGER NOT NULL,
    kind    TEXT NOT NULL,
    key     TEXT,
    payload TEXT NOT NULL DEFAULT '{}',
    undone  INTEGER NOT NULL DEFAULT 0
);
"""

_LIGHT = "key, title, bucket, notes, tags, status, status_src, pos, skips"


class Store:
    def __init__(self, path: Path | str, profile_text: str | None = None):
        self._profile: P.Profile | None = None
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path))
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        if profile_text is not None:
            self.set_profile_text(profile_text)

    # ------------------------------------------------------------ meta
    def meta(self, k: str, default: str | None = None) -> str | None:
        r = self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        return r["v"] if r else default

    def set_meta(self, k: str, v: str) -> None:
        with self.db:
            self.db.execute("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))

    @property
    def profile(self) -> P.Profile:
        if self._profile is None:
            text = self.meta("profile_toml")
            self._profile = P.loads(text) if text else P.default()
        return self._profile

    @property
    def profile_text(self) -> str:
        return self.meta("profile_toml") or P.DEFAULT_TOML

    def set_profile_text(self, text: str) -> None:
        """Validate and store profile TOML.  Items in buckets that no longer
        exist are returned to the queue rather than orphaned."""
        profile = P.loads(text)
        self.set_meta("profile_toml", text)
        self._profile = profile
        names = profile.bucket_names + [QUEUE]
        with self.db:
            self.db.execute(
                f"UPDATE items SET bucket='{QUEUE}' WHERE bucket NOT IN ({','.join('?' * len(names))})", names)

    @property
    def round(self) -> int:
        return int(self.meta("round", "1") or 1)

    @property
    def view(self) -> View:
        raw = self.meta("view")
        return View(**json.loads(raw)) if raw else View()

    @view.setter
    def view(self, v: View) -> None:
        self.set_meta("view", json.dumps(v.__dict__))

    # ----------------------------------------------------------- import
    def upsert(self, items: Iterable[Item]) -> tuple[int, int]:
        """Add new items to the queue; refresh title/details of known ones
        without touching their bucket, notes, tags or status."""
        added = updated = 0
        nxt = (self.db.execute("SELECT COALESCE(MAX(pos), 0) FROM items").fetchone()[0]) + 1
        with self.db:
            for it in items:
                if not it.key:
                    continue
                cur = self.db.execute("SELECT 1 FROM items WHERE key=?", (it.key,)).fetchone()
                if cur:
                    self.db.execute("UPDATE items SET title=?, details=? WHERE key=?",
                                    (it.title, json.dumps(it.details), it.key))
                    updated += 1
                else:
                    self.db.execute("INSERT INTO items(key,title,details,bucket,pos) VALUES(?,?,?,?,?)",
                                    (it.key, it.title, json.dumps(it.details), QUEUE, nxt))
                    nxt += 1
                    added += 1
        return added, updated

    # ---------------------------------------------------------- reading
    @staticmethod
    def _row(r: sqlite3.Row) -> dict:
        d = dict(r)
        d["tags"] = json.loads(d["tags"])
        if "details" in d:
            d["details"] = json.loads(d["details"])
        return d

    def get(self, key: str) -> dict | None:
        r = self.db.execute("SELECT * FROM items WHERE key=?", (key,)).fetchone()
        return self._row(r) if r else None

    def bucket(self, name: str) -> list[dict]:
        rows = self.db.execute(f"SELECT {_LIGHT} FROM items WHERE bucket=? ORDER BY pos", (name,))
        return [self._row(r) for r in rows]

    def counts(self) -> dict[str, int]:
        out = {QUEUE: 0, **{b: 0 for b in self.profile.bucket_names}}
        for r in self.db.execute("SELECT bucket, COUNT(*) n FROM items GROUP BY bucket"):
            out[r["bucket"]] = r["n"]
        return out

    def all_statuses(self) -> list[str]:
        return [r[0] for r in self.db.execute(
            f"SELECT DISTINCT status FROM items WHERE bucket='{QUEUE}' ORDER BY status")]

    def all_tags(self) -> list[str]:
        tags: set[str] = set()
        for r in self.db.execute("SELECT tags FROM items"):
            tags.update(json.loads(r[0]))
        return sorted(tags)

    def queue(self, view: View | None = None) -> list[dict]:
        """The queue as the user sees it: filtered, then sorted.  Items that
        were skipped this round always sink below ones that were not."""
        v = view or self.view
        rows = self.bucket(QUEUE)
        if v.statuses is not None:
            allowed = set(v.statuses)
            rows = [r for r in rows if r["status"] in allowed]
        if v.tags:
            want = set(v.tags)
            rows = [r for r in rows if want & set(r["tags"])]
        if v.text:
            t = v.text.lower()
            rows = [r for r in rows if t in r["title"].lower() or t in r["notes"].lower()]

        if v.sort == "title":
            sub = lambda r: r["title"].lower()
        elif v.sort == "title_desc":
            rows.sort(key=lambda r: r["title"].lower(), reverse=True)
            sub = None
        elif v.sort == "status":
            sub = lambda r: (r["status"] == "", r["status"].lower(), r["title"].lower())
        elif v.sort == "tag":
            sub = lambda r: (not r["tags"], (sorted(r["tags"]) or [""])[0].lower(), r["title"].lower())
        else:
            sub = lambda r: r["pos"]
        if sub is None:
            rows.sort(key=lambda r: r["skips"])   # stable: keeps Z→A inside each skip tier
        else:
            rows.sort(key=lambda r: (r["skips"], sub(r)))
        return rows

    # ----------------------------------------------------------- events
    def _log(self, kind: str, key: str | None, payload: dict) -> None:
        self.db.execute("INSERT INTO events(ts, round, kind, key, payload) VALUES(?,?,?,?,?)",
                        (time.time(), self.round, kind, key, json.dumps(payload)))

    def history(self, limit: int = 200) -> list[dict]:
        rows = self.db.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))
        out = []
        for r in rows:
            d = dict(r)
            d["payload"] = json.loads(d["payload"])
            out.append(d)
        return out

    # ----------------------------------------------------------- actions
    def move(self, key: str, to: str) -> dict | None:
        """Move an item to a bucket (or back to the queue).  If that leaves the
        queue empty and the recycle bucket has items, a new round starts.
        Returns {'advanced': [...]} when a round started, else {}; None if no-op."""
        if to != QUEUE and to not in self.profile.bucket_names:
            raise KeyError(to)
        it = self.db.execute("SELECT bucket, pos, skips FROM items WHERE key=?", (key,)).fetchone()
        if it is None or it["bucket"] == to:
            return None
        payload = {"from": it["bucket"], "to": to, "pos": it["pos"], "skips": it["skips"]}
        with self.db:
            new_pos = it["pos"]
            if to == QUEUE:   # recalled items go to the back
                new_pos = self.db.execute("SELECT COALESCE(MAX(pos),0)+1 FROM items").fetchone()[0]
            self.db.execute("UPDATE items SET bucket=?, pos=?, skips=0 WHERE key=?", (to, new_pos, key))
            adv = self._maybe_advance(payload)
            self._log("move", key, payload)
        return {"advanced": adv}

    def skip(self, key: str) -> bool:
        it = self.db.execute("SELECT bucket, pos, skips FROM items WHERE key=?", (key,)).fetchone()
        if it is None or it["bucket"] != QUEUE:
            return False
        with self.db:
            new_pos = self.db.execute("SELECT COALESCE(MAX(pos),0)+1 FROM items").fetchone()[0]
            self.db.execute("UPDATE items SET pos=?, skips=skips+1 WHERE key=?", (new_pos, key))
            self._log("skip", key, {"pos": it["pos"], "skips": it["skips"]})
        return True

    def _maybe_advance(self, payload: dict) -> list[dict]:
        rec = self.profile.maybe_bucket
        if not rec:
            return []
        if self.db.execute("SELECT 1 FROM items WHERE bucket=?", (QUEUE,)).fetchone():
            return []
        rows = self.db.execute("SELECT key, pos, skips FROM items WHERE bucket=? ORDER BY pos", (rec,)).fetchall()
        if not rows:
            return []
        adv = [dict(r) for r in rows]
        self.db.execute("UPDATE items SET bucket=?, skips=0 WHERE bucket=?", (QUEUE, rec))
        self.set_meta("round", str(self.round + 1))
        payload["advanced"] = adv
        payload["advanced_from"] = rec
        return adv

    def undo(self) -> dict | None:
        """Reverse the most recent move or skip.  Returns the event, or None."""
        r = self.db.execute(
            "SELECT * FROM events WHERE undone=0 AND kind IN ('move','skip') ORDER BY id DESC LIMIT 1").fetchone()
        if r is None:
            return None
        p = json.loads(r["payload"])
        with self.db:
            for a in p.get("advanced", []):
                self.db.execute("UPDATE items SET bucket=?, pos=?, skips=? WHERE key=?",
                                (p["advanced_from"], a["pos"], a["skips"], a["key"]))
            if p.get("advanced"):
                self.set_meta("round", str(self.round - 1))
            if r["kind"] == "move":
                self.db.execute("UPDATE items SET bucket=?, pos=?, skips=? WHERE key=?",
                                (p["from"], p["pos"], p["skips"], r["key"]))
            else:
                self.db.execute("UPDATE items SET pos=?, skips=? WHERE key=?", (p["pos"], p["skips"], r["key"]))
            self.db.execute("UPDATE events SET undone=1 WHERE id=?", (r["id"],))
        d = dict(r)
        d["payload"] = p
        return d

    # --------------------------------------------------- notes, tags, status
    def set_notes(self, key: str, notes: str) -> None:
        with self.db:
            self.db.execute("UPDATE items SET notes=? WHERE key=?", (notes, key))

    def set_tags(self, key: str, tags: Iterable[str]) -> list[str]:
        clean = sorted({t.strip().lower() for t in tags if t.strip()})
        with self.db:
            self.db.execute("UPDATE items SET tags=? WHERE key=?", (json.dumps(clean), key))
        return clean

    def set_status(self, key: str, status: str, src: str = "user") -> None:
        with self.db:
            self.db.execute("UPDATE items SET status=?, status_src=? WHERE key=?", (status, src, key))

    def apply_statuses(self, mapping: dict[str, str]) -> int:
        """Bulk-set derived statuses.  Statuses a user set by hand are kept."""
        n = 0
        with self.db:
            for key, status in mapping.items():
                n += self.db.execute(
                    "UPDATE items SET status=?, status_src='derived' WHERE key=? AND status_src!='user'",
                    (status, key)).rowcount
        return n

    def keys_and_titles(self) -> Iterator[tuple[str, str, dict]]:
        for r in self.db.execute("SELECT key, title, details FROM items"):
            yield r["key"], r["title"], json.loads(r["details"])

    # ----------------------------------------------------------- export
    def export(self) -> dict:
        items = [self._row(r) for r in self.db.execute("SELECT * FROM items ORDER BY pos")]
        for i in items:
            i.pop("pos", None); i.pop("skips", None); i.pop("status_src", None)
        return {"list": self.path.stem, "round": self.round, "profile": self.profile.name, "items": items}

    def close(self) -> None:
        self.db.close()
