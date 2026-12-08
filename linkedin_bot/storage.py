from __future__ import annotations

import csv
import datetime as dt
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS postings (
    job_id          TEXT PRIMARY KEY,
    company_key     TEXT,      -- the company name from your config
    company         TEXT,      -- as LinkedIn shows it
    title           TEXT,
    location        TEXT,
    workplace       TEXT,      -- On-site / Remote / Hybrid (when LinkedIn shows it)
    posted_date     TEXT,      -- from the job card, YYYY-MM-DD when available
    easy_apply      INTEGER,   -- 1 = Easy Apply, 0 = apply on company site, NULL = unknown
    url             TEXT,
    search_keyword  TEXT,
    description     TEXT,
    posted_text     TEXT,      -- e.g. "2 days ago" (details only)
    applicants      TEXT,      -- e.g. "Over 100 applicants" (details only)
    job_insights    TEXT,      -- salary / employment type / level chips (details only)
    details_at      TEXT,
    first_seen      TEXT,
    last_seen       TEXT
);
CREATE INDEX IF NOT EXISTS ix_postings_company ON postings(company_key);
CREATE INDEX IF NOT EXISTS ix_postings_first_seen ON postings(first_seen);
CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    company_key TEXT,
    started     TEXT,
    seen        INTEGER,
    new         INTEGER,
    note        TEXT
);
"""

EXPORT_COLUMNS = [
    "company_key", "company", "title", "location", "workplace", "posted_date", "easy_apply",
    "url", "posted_text", "applicants", "job_insights", "first_seen", "last_seen", "job_id",
    "search_keyword", "description",
]


def now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    def upsert_card(self, company_key: str, card: dict, keyword: str = "") -> bool:
        """Insert or refresh a posting from a search card. Returns True if it is new."""
        t = now()
        exists = self.db.execute("SELECT 1 FROM postings WHERE job_id=?", (card["job_id"],)).fetchone()
        if exists:
            self.db.execute(
                """UPDATE postings SET last_seen=?,
                       title=COALESCE(NULLIF(?,''), title), location=COALESCE(NULLIF(?,''), location),
                       workplace=COALESCE(NULLIF(?,''), workplace), posted_date=COALESCE(NULLIF(?,''), posted_date),
                       easy_apply=COALESCE(?, easy_apply)
                   WHERE job_id=?""",
                (t, card.get("title", ""), card.get("location", ""), card.get("workplace", ""),
                 card.get("posted_date", ""), card.get("easy_apply"), card["job_id"]),
            )
        else:
            self.db.execute(
                """INSERT INTO postings (job_id, company_key, company, title, location, workplace, posted_date,
                                        easy_apply, url, search_keyword, first_seen, last_seen)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (card["job_id"], company_key, card.get("company", ""), card.get("title", ""),
                 card.get("location", ""), card.get("workplace", ""), card.get("posted_date", ""),
                 card.get("easy_apply"), card.get("url", ""), keyword, t, t),
            )
        self.db.commit()
        return not exists

    def save_details(self, job_id: str, d: dict) -> None:
        self.db.execute(
            """UPDATE postings SET description=?, posted_text=?, applicants=?, job_insights=?,
                   easy_apply=COALESCE(?, easy_apply), details_at=? WHERE job_id=?""",
            (d.get("description", ""), d.get("posted_text", ""), d.get("applicants", ""),
             d.get("job_insights", ""), d.get("easy_apply"), now(), job_id),
        )
        self.db.commit()

    def needs_details(self, limit: int) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT job_id, url, title, company_key FROM postings WHERE details_at IS NULL "
            "ORDER BY first_seen DESC LIMIT ?", (limit,)).fetchall()

    def log_run(self, company_key: str, started: str, seen: int, new: int, note: str = "") -> None:
        self.db.execute("INSERT INTO runs (company_key, started, seen, new, note) VALUES (?,?,?,?,?)",
                        (company_key, started, seen, new, note))
        self.db.commit()

    def company_summary(self) -> list[dict]:
        today = dt.date.today().isoformat()
        rows = self.db.execute(
            """SELECT company_key,
                      COUNT(*) AS total,
                      SUM(CASE WHEN first_seen LIKE ? THEN 1 ELSE 0 END) AS new_today,
                      MAX(last_seen) AS last_seen
               FROM postings GROUP BY company_key""", (today + "%",)).fetchall()
        return [dict(r) for r in rows]

    def last_runs(self) -> dict[str, dict]:
        rows = self.db.execute(
            """SELECT r.* FROM runs r JOIN (SELECT company_key, MAX(id) AS id FROM runs GROUP BY company_key) m
               ON r.id = m.id""").fetchall()
        return {r["company_key"]: dict(r) for r in rows}

    def export_csv(self, path: Path, where: str = "", params: tuple = ()) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = self.db.execute(
            f"SELECT {', '.join(EXPORT_COLUMNS)} FROM postings {where} ORDER BY company_key, first_seen DESC",
            params).fetchall()
        with path.open("w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(EXPORT_COLUMNS)
            for r in rows:
                w.writerow(["" if v is None else v for v in r])
        return path
