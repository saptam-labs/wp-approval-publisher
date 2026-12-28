"""SQLite job store with an explicit state machine.

Every article is one row. Every state change writes a row to `events`, so the
log on disk explains what happened to a job even after a crash: that is the
"a failed publish is retried and reported, not silently lost" requirement.
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

# States
QUEUED = "queued"
DRAFTED = "drafted"
AWAITING_DETECTOR = "awaiting_detector"
AWAITING_IMAGE = "awaiting_image"
AWAITING_APPROVAL = "awaiting_approval"
APPROVED = "approved"
PUBLISHING = "publishing"
PUBLISHED = "published"
REJECTED = "rejected"
FAILED = "failed"

TERMINAL = {PUBLISHED, REJECTED}

TRANSITIONS: dict[str, set[str]] = {
    QUEUED: {DRAFTED, FAILED, REJECTED},
    DRAFTED: {AWAITING_DETECTOR, AWAITING_IMAGE, AWAITING_APPROVAL, FAILED, REJECTED},
    AWAITING_IMAGE: {AWAITING_APPROVAL, REJECTED, FAILED},
    AWAITING_DETECTOR: {AWAITING_APPROVAL, FAILED, REJECTED},
    AWAITING_APPROVAL: {APPROVED, REJECTED, FAILED},
    APPROVED: {PUBLISHING, FAILED},
    PUBLISHING: {PUBLISHED, FAILED},
    FAILED: {QUEUED, REJECTED},
    PUBLISHED: set(),
    REJECTED: set(),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    uid             TEXT PRIMARY KEY,
    state           TEXT NOT NULL,
    source_url      TEXT,
    source_title    TEXT,
    source_published_at TEXT,
    headline        TEXT,
    body            TEXT,
    category        TEXT,
    tags            TEXT,
    image_path      TEXT,
    image_credit    TEXT,
    detector_score  INTEGER,
    attempts        INTEGER NOT NULL DEFAULT 0,
    last_error      TEXT,
    published_url   TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobs_state ON jobs(state);
CREATE INDEX IF NOT EXISTS idx_jobs_source ON jobs(source_url);

CREATE TABLE IF NOT EXISTS events (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    job_uid TEXT NOT NULL,
    ts      TEXT NOT NULL,
    kind    TEXT NOT NULL,
    detail  TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_job ON events(job_uid);
"""


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


@dataclass
class Job:
    uid: str
    state: str
    source_url: str | None = None
    source_title: str | None = None
    source_published_at: str | None = None
    headline: str | None = None
    body: str | None = None
    category: str | None = None
    tags: list[str] | None = None
    image_path: str | None = None
    image_credit: str | None = None
    detector_score: int | None = None
    attempts: int = 0
    last_error: str | None = None
    published_url: str | None = None
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Job":
        data = dict(row)
        data["tags"] = json.loads(data["tags"]) if data.get("tags") else []
        return cls(**data)


class InvalidTransition(RuntimeError):
    pass


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    # ---- jobs -----------------------------------------------------------
    def create_job(
        self,
        source_url: str | None = None,
        source_title: str | None = None,
        source_published_at: str | None = None,
        state: str = QUEUED,
    ) -> Job:
        uid = uuid.uuid4().hex[:12]
        ts = now()
        self._conn.execute(
            "INSERT INTO jobs (uid, state, source_url, source_title, source_published_at, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (uid, state, source_url, source_title, source_published_at, ts, ts),
        )
        self._conn.commit()
        self.log(uid, "created", f"state={state}")
        return self.get(uid)

    def get(self, uid: str) -> Job:
        row = self._conn.execute("SELECT * FROM jobs WHERE uid=?", (uid,)).fetchone()
        if row is None:
            raise KeyError(f"no job {uid}")
        return Job.from_row(row)

    def find_by_source(self, source_url: str) -> Job | None:
        row = self._conn.execute(
            "SELECT * FROM jobs WHERE source_url=? ORDER BY created_at DESC LIMIT 1", (source_url,)
        ).fetchone()
        return Job.from_row(row) if row else None

    def update(self, uid: str, **fields: Any) -> Job:
        """Update columns without changing state."""
        if not fields:
            return self.get(uid)
        if "tags" in fields and isinstance(fields["tags"], list):
            fields["tags"] = json.dumps(fields["tags"])
        fields["updated_at"] = now()
        cols = ", ".join(f"{k}=?" for k in fields)
        self._conn.execute(f"UPDATE jobs SET {cols} WHERE uid=?", (*fields.values(), uid))
        self._conn.commit()
        return self.get(uid)

    def transition(self, uid: str, new_state: str, **fields: Any) -> Job:
        job = self.get(uid)
        if new_state not in TRANSITIONS[job.state]:
            raise InvalidTransition(f"{job.state} -> {new_state} (job {uid})")
        if new_state == FAILED:
            fields.setdefault("attempts", job.attempts + 1)
        if "tags" in fields and isinstance(fields["tags"], list):
            fields["tags"] = json.dumps(fields["tags"])
        fields["state"] = new_state
        fields["updated_at"] = now()
        cols = ", ".join(f"{k}=?" for k in fields)
        self._conn.execute(f"UPDATE jobs SET {cols} WHERE uid=?", (*fields.values(), uid))
        self._conn.commit()
        detail = ", ".join(f"{k}={v}" for k, v in fields.items() if k not in {"body", "tags"})
        self.log(uid, f"state:{new_state}", detail)
        return self.get(uid)

    def list(self, states: Iterable[str] | None = None, limit: int = 100) -> list[Job]:
        if states:
            states = list(states)
            marks = ",".join("?" for _ in states)
            rows = self._conn.execute(
                f"SELECT * FROM jobs WHERE state IN ({marks}) ORDER BY created_at DESC LIMIT ?",
                (*states, limit),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [Job.from_row(r) for r in rows]

    def counts(self) -> dict[str, int]:
        rows = self._conn.execute("SELECT state, COUNT(*) AS n FROM jobs GROUP BY state").fetchall()
        return {r["state"]: r["n"] for r in rows}

    # ---- events ---------------------------------------------------------
    def log(self, uid: str, kind: str, detail: str | None = None) -> None:
        self._conn.execute(
            "INSERT INTO events (job_uid, ts, kind, detail) VALUES (?,?,?,?)", (uid, now(), kind, detail)
        )
        self._conn.commit()

    def events(self, uid: str) -> list[sqlite3.Row]:
        return self._conn.execute(
            "SELECT ts, kind, detail FROM events WHERE job_uid=? ORDER BY id", (uid,)
        ).fetchall()
