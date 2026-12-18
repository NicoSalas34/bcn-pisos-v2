"""SQLite storage: keeps every listing, when it first appeared and its price history."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from .models import Listing

SCHEMA = """
CREATE TABLE IF NOT EXISTS listings (
    uid TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    data TEXT NOT NULL,
    price REAL,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    price_history TEXT NOT NULL DEFAULT '[]'
);
-- full text read on the listing's own page (results pages only carry a snippet)
CREATE TABLE IF NOT EXISTS details (
    uid TEXT PRIMARY KEY,
    description TEXT NOT NULL DEFAULT '',
    fiche TEXT NOT NULL DEFAULT '[]',
    fetched TEXT NOT NULL
);
-- AI verdicts; `hash` covers what the model was shown, so a changed listing is scored again
CREATE TABLE IF NOT EXISTS ia (
    uid TEXT PRIMARY KEY,
    hash TEXT NOT NULL,
    data TEXT NOT NULL,
    scored TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started TEXT NOT NULL,
    finished TEXT,
    report TEXT
);
"""


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Store:
    def __init__(self, path: str | Path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        cols = {r["name"] for r in self.db.execute("PRAGMA table_info(listings)")}
        if "checked" not in cols:   # when the listing's own page was last checked (still online?)
            self.db.execute("ALTER TABLE listings ADD COLUMN checked TEXT")
            self.db.commit()

    def start_run(self) -> tuple[int, str]:
        started = now()
        cur = self.db.execute("INSERT INTO runs(started) VALUES (?)", (started,))
        self.db.commit()
        return cur.lastrowid, started

    def finish_run(self, run_id: int, report: dict):
        self.db.execute("UPDATE runs SET finished=?, report=? WHERE id=?",
                        (now(), json.dumps(report, ensure_ascii=False), run_id))
        self.db.commit()

    def last_run(self) -> dict | None:
        row = self.db.execute(
            "SELECT * FROM runs WHERE finished IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
        if not row:
            return None
        # when each site was first read: what was already online then has no known date
        debuts = {r[0]: r[1] for r in self.db.execute("SELECT source, MIN(first_seen) FROM listings GROUP BY source")}
        return {"started": row["started"], "finished": row["finished"],
                "report": json.loads(row["report"] or "{}"), "debuts": debuts}

    def upsert(self, listings: list[Listing], seen_at: str) -> dict:
        stats = {"nouvelles": 0, "prix_modifies": 0, "deja_vues": 0}
        for l in listings:
            row = self.db.execute("SELECT * FROM listings WHERE uid=?", (l.uid,)).fetchone()
            data = json.dumps(l.to_dict(), ensure_ascii=False)
            if row is None:
                history = [{"date": seen_at, "price": l.price}]
                self.db.execute(
                    "INSERT INTO listings(uid, source, data, price, first_seen, last_seen, active, price_history)"
                    " VALUES (?,?,?,?,?,?,1,?)",
                    (l.uid, l.source, data, l.price, seen_at, seen_at, json.dumps(history)))
                stats["nouvelles"] += 1
            else:
                history = json.loads(row["price_history"])
                if l.price is not None and l.price != row["price"]:
                    history.append({"date": seen_at, "price": l.price})
                    stats["prix_modifies"] += 1
                else:
                    stats["deja_vues"] += 1
                self.db.execute(
                    "UPDATE listings SET data=?, price=?, last_seen=?, active=1, price_history=? WHERE uid=?",
                    (data, l.price, seen_at, json.dumps(history), l.uid))
        self.db.commit()
        return stats

    def deactivate_missing(self, source: str, run_started: str) -> int:
        """Listings of a source that answered but no longer show them: probably let."""
        cur = self.db.execute(
            "UPDATE listings SET active=0 WHERE source=? AND active=1 AND last_seen < ?",
            (source, run_started))
        self.db.commit()
        return cur.rowcount

    def deactivate_uids(self, uids: list[str]) -> int:
        """Listings the site still shows but that no longer match the criteria (e.g. dearer)."""
        n = 0
        for uid in uids:
            n += self.db.execute("UPDATE listings SET active=0 WHERE uid=? AND active=1", (uid,)).rowcount
        self.db.commit()
        return n

    def to_verify(self, source: str, limit: int, unseen_since: str) -> list[tuple[str, str]]:
        """(source_id, url) of active listings of a source not seen in the results since
        `unseen_since`, the least recently checked first: their own page tells if they are still online."""
        if limit <= 0:
            return []
        rows = self.db.execute(
            "SELECT uid, data FROM listings WHERE source=? AND active=1 AND last_seen < ? "
            "ORDER BY COALESCE(checked, '') ASC, last_seen ASC LIMIT ?",
            (source, unseen_since, int(limit))).fetchall()
        out = []
        for r in rows:
            d = json.loads(r["data"])
            sid, url = str(d.get("source_id") or r["uid"].split(":", 1)[1]), d.get("url") or ""
            if sid and url:
                out.append((sid, url))
        return out

    def apply_checks(self, source: str, results: dict) -> tuple[int, int]:
        """{source_id: still online?} from the listings' own pages. Online: seen now (so the
        withdrawal delay starts again); gone: withdrawn. Returns (online, withdrawn)."""
        at, online, gone = now(), 0, 0
        for sid, alive in (results or {}).items():
            uid = f"{source}:{sid}"
            if alive:
                cur = self.db.execute("UPDATE listings SET last_seen=?, checked=? WHERE uid=?", (at, at, uid))
                online += cur.rowcount
            else:
                cur = self.db.execute("UPDATE listings SET active=0, checked=? WHERE uid=? AND active=1", (at, uid))
                gone += cur.rowcount
        self.db.commit()
        return online, gone

    def locate_missing(self, locate) -> int:
        """Gives a position to stored active listings that have none; `locate` fills Listing objects."""
        from dataclasses import fields
        names = {f.name for f in fields(Listing)}
        rows = self.db.execute("SELECT uid, data FROM listings WHERE active=1").fetchall()
        todo = []
        for r in rows:
            d = json.loads(r["data"])
            if d.get("lat") is None:
                todo.append((r["uid"], Listing(**{k: v for k, v in d.items() if k in names})))
        if not todo:
            return 0
        locate([l for _, l in todo])
        n = 0
        for uid, l in todo:
            if l.lat is not None:
                self.db.execute("UPDATE listings SET data=? WHERE uid=?",
                                (json.dumps(l.to_dict(), ensure_ascii=False), uid))
                n += 1
        self.db.commit()
        return n

    # ------------------------------------------------------------ listing pages
    def missing_details(self, source: str, limit: int) -> list[tuple[str, str, str]]:
        """(uid, source_id, url) of active listings whose own page was never read, newest first."""
        rows = self.db.execute(
            "SELECT l.uid, l.data FROM listings l LEFT JOIN details d ON d.uid = l.uid "
            "WHERE l.source=? AND l.active=1 AND d.uid IS NULL ORDER BY l.first_seen DESC LIMIT ?",
            (source, int(limit))).fetchall()
        out = []
        for r in rows:
            d = json.loads(r["data"])
            out.append((r["uid"], str(d.get("source_id") or ""), d.get("url") or ""))
        return out

    def detail_ids(self, source: str) -> set[str]:
        """source_ids of the site's listings whose own page was already read."""
        return {r["uid"].split(":", 1)[1] for r in self.db.execute(
            "SELECT uid FROM details WHERE uid LIKE ?", (f"{source}:%",))}

    def images(self, source: str) -> dict[str, str]:
        """{source_id: photo} of the site's listings whose photo is known (for the sites whose
        results pages show it only on screen)."""
        out = {}
        for r in self.db.execute("SELECT uid, data FROM listings WHERE source=?", (source,)):
            img = json.loads(r["data"]).get("image")
            if img:
                out[r["uid"].split(":", 1)[1]] = img
        return out

    def save_details(self, uid: str, description: str, fiche: list[str] | None = None):
        self.db.execute("INSERT OR REPLACE INTO details(uid, description, fiche, fetched) VALUES (?,?,?,?)",
                        (uid, description or "", json.dumps(fiche or [], ensure_ascii=False), now()))
        self.db.commit()

    # ------------------------------------------------------------------- AI
    def ia_hashes(self) -> dict[str, str]:
        return {r["uid"]: r["hash"] for r in self.db.execute("SELECT uid, hash FROM ia")}

    def save_ia(self, uid: str, hash_: str, data: dict):
        self.db.execute("INSERT OR REPLACE INTO ia(uid, hash, data, scored) VALUES (?,?,?,?)",
                        (uid, hash_, json.dumps(data, ensure_ascii=False), now()))
        self.db.commit()

    def ia_all(self) -> dict[str, dict]:
        return {r["uid"]: json.loads(r["data"]) for r in self.db.execute("SELECT uid, data FROM ia")}

    def set_meta(self, key: str, value):
        self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)",
                        (key, json.dumps(value, ensure_ascii=False)))
        self.db.commit()

    def get_meta(self, key: str, default=None):
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def active_listings(self) -> list[dict]:
        rows = self.db.execute(
            "SELECT l.*, d.description AS full_description, d.fiche AS fiche FROM listings l "
            "LEFT JOIN details d ON d.uid = l.uid WHERE l.active=1").fetchall()
        out = []
        for r in rows:
            d = json.loads(r["data"])
            if len(r["full_description"] or "") > len(d.get("description") or ""):
                d["description"] = r["full_description"]
            if r["fiche"] is not None:          # read on the listing's own page
                d["fiche"] = json.loads(r["fiche"]) or d.get("fiche") or []
            else:
                d["fiche"] = d.get("fiche") or []
            d["fiche_lue"] = r["fiche"] is not None
            d["first_seen"] = r["first_seen"]
            d["last_seen"] = r["last_seen"]
            d["price_history"] = json.loads(r["price_history"])
            out.append(d)
        return out
