from __future__ import annotations

import csv
import datetime as dt
import json
import sqlite3
from pathlib import Path

# Statuses that mean "never look at this job again".
FINAL_STATUSES = {"applied", "already_applied", "external", "skipped_filter", "closed"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    job_id      TEXT PRIMARY KEY,
    title       TEXT,
    company     TEXT,
    location    TEXT,
    url         TEXT,
    apply_type  TEXT,      -- easy_apply | external | unknown
    status      TEXT,      -- applied | dry_run | external | skipped_filter | skipped_unknown | already_applied | closed | error
    reason      TEXT,
    attempts    INTEGER DEFAULT 0,
    first_seen  TEXT,
    updated_at  TEXT,
    applied_at  TEXT
);
CREATE TABLE IF NOT EXISTS unanswered (
    question    TEXT PRIMARY KEY,
    options     TEXT,
    last_job_id TEXT,
    times_seen  INTEGER DEFAULT 1,
    first_seen  TEXT,
    last_seen   TEXT
);
"""


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    def status(self, job_id: str) -> str | None:
        row = self.db.execute("SELECT status FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        return row["status"] if row else None

    def is_final(self, job_id: str) -> bool:
        return self.status(job_id) in FINAL_STATUSES

    def save(self, job: dict, status: str, reason: str = "") -> None:
        now = _now()
        applied_at = now if status == "applied" else None
        self.db.execute(
            """
            INSERT INTO jobs (job_id, title, company, location, url, apply_type, status, reason,
                              attempts, first_seen, updated_at, applied_at)
            VALUES (:job_id, :title, :company, :location, :url, :apply_type, :status, :reason,
                    1, :now, :now, :applied_at)
            ON CONFLICT(job_id) DO UPDATE SET
                title=COALESCE(NULLIF(excluded.title,''), title),
                company=COALESCE(NULLIF(excluded.company,''), company),
                location=COALESCE(NULLIF(excluded.location,''), location),
                url=excluded.url,
                apply_type=COALESCE(excluded.apply_type, apply_type),
                status=excluded.status,
                reason=excluded.reason,
                attempts=attempts+1,
                updated_at=excluded.updated_at,
                applied_at=COALESCE(excluded.applied_at, applied_at)
            """,
            {
                "job_id": job["job_id"],
                "title": job.get("title", ""),
                "company": job.get("company", ""),
                "location": job.get("location", ""),
                "url": job.get("url", ""),
                "apply_type": job.get("apply_type"),
                "status": status,
                "reason": reason,
                "now": now,
                "applied_at": applied_at,
            },
        )
        self.db.commit()

    def applied_today(self) -> int:
        today = dt.date.today().isoformat()
        row = self.db.execute(
            "SELECT COUNT(*) AS n FROM jobs WHERE status='applied' AND applied_at LIKE ?", (today + "%",)
        ).fetchone()
        return row["n"]

    def record_unknown(self, question: str, options: list[str] | None, job_id: str) -> None:
        now = _now()
        self.db.execute(
            """
            INSERT INTO unanswered (question, options, last_job_id, times_seen, first_seen, last_seen)
            VALUES (?, ?, ?, 1, ?, ?)
            ON CONFLICT(question) DO UPDATE SET
                options=excluded.options, last_job_id=excluded.last_job_id,
                times_seen=times_seen+1, last_seen=excluded.last_seen
            """,
            (question, json.dumps(options or [], ensure_ascii=False), job_id, now, now),
        )
        self.db.commit()

    def summary(self) -> dict[str, int]:
        rows = self.db.execute("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status").fetchall()
        return {r["status"]: r["n"] for r in rows}

    def export(self, out_dir: Path) -> list[Path]:
        out_dir.mkdir(parents=True, exist_ok=True)
        files = []
        for table, order in (("jobs", "updated_at DESC"), ("unanswered", "times_seen DESC")):
            rows = self.db.execute(f"SELECT * FROM {table} ORDER BY {order}").fetchall()
            path = out_dir / f"{table}.csv"
            with path.open("w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                if rows:
                    w.writerow(rows[0].keys())
                    w.writerows([tuple(r) for r in rows])
            files.append(path)
        return files
