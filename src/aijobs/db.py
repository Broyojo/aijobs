"""SQLite storage: the unified jobs table, change events, and fetch runs."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .models import Job

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    company TEXT NOT NULL,              -- slug from companies.toml
    company_name TEXT NOT NULL,
    source TEXT NOT NULL,               -- greenhouse | ashby | lever
    source_id TEXT NOT NULL,            -- the platform's job id
    title TEXT NOT NULL,
    department TEXT,
    team TEXT,
    location TEXT,                      -- display string, locations joined with ' | '
    locations TEXT NOT NULL,            -- JSON array
    workplace_type TEXT,                -- onsite | hybrid | remote
    employment_type TEXT,               -- full_time | part_time | intern | contract | temporary | fellowship
    employment_type_source TEXT,        -- ats (platform field) | title (inferred)
    comp_min REAL,
    comp_max REAL,
    comp_currency TEXT,
    comp_interval TEXT,
    comp_summary TEXT,
    url TEXT NOT NULL,
    apply_url TEXT,
    description TEXT NOT NULL,          -- plain text
    posted_at TEXT,                     -- ISO 8601 UTC, from the platform
    source_updated_at TEXT,
    first_seen TEXT NOT NULL,           -- when we first fetched it
    last_seen TEXT NOT NULL,
    changed_at TEXT,                    -- last time its content changed
    closed_at TEXT,                     -- set when it disappears from the board
    content_hash TEXT NOT NULL,
    raw TEXT NOT NULL,                  -- the platform's full JSON record
    UNIQUE (company, source_id)
);
CREATE INDEX IF NOT EXISTS jobs_open ON jobs (closed_at, company);
CREATE INDEX IF NOT EXISTS jobs_first_seen ON jobs (first_seen);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs (id),
    at TEXT NOT NULL,
    kind TEXT NOT NULL                  -- new | changed | closed | reopened
);
CREATE INDEX IF NOT EXISTS events_at ON events (at);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    company TEXT NOT NULL,
    status TEXT NOT NULL,               -- ok | error | empty
    fetched INTEGER,
    new INTEGER,
    changed INTEGER,
    closed INTEGER,
    error TEXT
);

CREATE TABLE IF NOT EXISTS ai_verdicts (
    job_id INTEGER PRIMARY KEY REFERENCES jobs (id),
    content_hash TEXT NOT NULL,         -- the job content the verdict was made on
    prompt_version TEXT NOT NULL,       -- which instructions produced it
    ai_job INTEGER NOT NULL,            -- 1 when the model judged it an AI job
    kind TEXT NOT NULL,                 -- research | ml_engineering | ml_infrastructure | applied_ai | data_science | not_ai
    topics TEXT NOT NULL,               -- JSON array
    model TEXT NOT NULL,
    at TEXT NOT NULL,
    record TEXT,                        -- the model's full structured record (JSON), when it produced one
    prior_yes INTEGER NOT NULL DEFAULT 0,  -- 1 when an earlier reading judged it an AI job
    prior_kind TEXT                     -- the AI kind that earlier reading gave it
);  -- plus pay_fix and text_hash (what the model was shown), added in connect()

CREATE TABLE IF NOT EXISTS ai_batches (
    id TEXT PRIMARY KEY,                -- Anthropic batch id
    prompt_version TEXT NOT NULL,
    requests INTEGER NOT NULL,
    submitted_at TEXT NOT NULL,
    collected_at TEXT                   -- set once its results are stored
);

CREATE VIRTUAL TABLE IF NOT EXISTS jobs_fts USING fts5 (
    title, department, team, location, description,
    content='jobs', content_rowid='id', tokenize='porter unicode61'
);
"""


@dataclass
class Counts:
    fetched: int = 0
    new: int = 0
    changed: int = 0
    closed: int = 0
    reopened: int = 0


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    # Columns added after the table first existed.
    have = {r["name"] for r in conn.execute("PRAGMA table_info(ai_verdicts)")}
    for column, definition in (("record", "TEXT"), ("prior_yes", "INTEGER NOT NULL DEFAULT 0"), ("prior_kind", "TEXT"), ("pay_fix", "TEXT")):
        if column not in have:
            conn.execute(f"ALTER TABLE ai_verdicts ADD COLUMN {column} {definition}")
    if "text_hash" not in have:
        # Readings made before text_hash existed: where the posting is unchanged since it was read,
        # the text the model saw is the text stored now.
        conn.execute("ALTER TABLE ai_verdicts ADD COLUMN text_hash TEXT")
        rows = conn.execute(
            "SELECT j.id, j.title, j.description FROM jobs j JOIN ai_verdicts v ON v.job_id = j.id WHERE v.content_hash = j.content_hash"
        ).fetchall()
        conn.executemany(
            "UPDATE ai_verdicts SET text_hash = ? WHERE job_id = ?", [(text_hash(r["title"], r["description"]), r["id"]) for r in rows]
        )
        conn.commit()
    return conn


def text_hash(title: str, description: str) -> str:
    """Hash of what the model is shown. A reading stays valid until this changes, so an edit to a
    posting's location, pay fields or team does not cause a re-read."""
    return hashlib.sha256(json.dumps([title, description]).encode()).hexdigest()


def store_verdict(
    conn: sqlite3.Connection, job_id: int, content_hash: str, prompt_version: str, model: str, verdict: dict, at: str,
    read_hash: str | None = None,
) -> None:
    """Store a model reading. A yes from any earlier reading of the same job is remembered.

    `read_hash` is text_hash() of the title and description the model was shown."""
    old = conn.execute("SELECT ai_job, kind, prior_yes, prior_kind FROM ai_verdicts WHERE job_id = ?", (job_id,)).fetchone()
    prior_yes, prior_kind = 0, None
    if old:
        prior_yes = int(bool(old["ai_job"] or old["prior_yes"]))
        prior_kind = old["kind"] if old["ai_job"] else old["prior_kind"]
    record = {k: v for k, v in verdict.items() if not k.endswith("_tokens")}
    conn.execute(  # pay_fix is cleared: it is recomputed by `aijobs pay` for the new reading
        "INSERT OR REPLACE INTO ai_verdicts (job_id, content_hash, prompt_version, ai_job, kind, topics, model, at, record, prior_yes, prior_kind, text_hash)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (job_id, content_hash, prompt_version, int(verdict["ai_job"]), verdict["kind"], json.dumps(verdict["topics"]),
         model, at, json.dumps(record), prior_yes, prior_kind, read_hash),
    )


def _content_hash(job: Job) -> str:
    """Hash of the fields whose change is worth reporting as 'changed'."""
    parts = [
        job.title, job.department, job.team, job.locations, job.workplace_type,
        job.employment_type, job.comp_min, job.comp_max, job.comp_currency, job.description,
    ]
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def upsert_company(
    conn: sqlite3.Connection, slug: str, name: str, source: str, jobs: list[Job], now: str
) -> Counts:
    """Store one company's full board and record what changed since last time."""
    counts = Counts(fetched=len(jobs))
    existing = {
        r["source_id"]: r
        for r in conn.execute(
            "SELECT id, source_id, content_hash, closed_at FROM jobs WHERE company = ?", (slug,)
        )
    }
    seen = set()
    for job in jobs:
        if job.source_id in seen:
            continue
        seen.add(job.source_id)
        digest = _content_hash(job)
        fields = {
            "company_name": name,
            "source": source,
            "title": job.title,
            "department": job.department,
            "team": job.team,
            "location": " | ".join(job.locations) or None,
            "locations": json.dumps(job.locations),
            "workplace_type": job.workplace_type,
            "employment_type": job.employment_type,
            "employment_type_source": job.employment_type_source,
            "comp_min": job.comp_min,
            "comp_max": job.comp_max,
            "comp_currency": job.comp_currency,
            "comp_interval": job.comp_interval,
            "comp_summary": job.comp_summary,
            "url": job.url,
            "apply_url": job.apply_url,
            "description": job.description,
            "posted_at": job.posted_at,
            "source_updated_at": job.source_updated_at,
            "last_seen": now,
            "content_hash": digest,
            "raw": json.dumps(job.raw, sort_keys=True),
        }
        prior = existing.get(job.source_id)
        if prior is None:
            fields |= {"company": slug, "source_id": job.source_id, "first_seen": now}
            cols = ", ".join(fields)
            marks = ", ".join(f":{k}" for k in fields)
            cur = conn.execute(f"INSERT INTO jobs ({cols}) VALUES ({marks})", fields)
            _event(conn, cur.lastrowid, now, "new")
            counts.new += 1
            continue
        if prior["closed_at"]:
            fields["closed_at"] = None
            _event(conn, prior["id"], now, "reopened")
            counts.reopened += 1
        if prior["content_hash"] != digest:
            fields["changed_at"] = now
            _event(conn, prior["id"], now, "changed")
            counts.changed += 1
        sets = ", ".join(f"{k} = :{k}" for k in fields)
        conn.execute(f"UPDATE jobs SET {sets} WHERE id = :id", fields | {"id": prior["id"]})

    for source_id, prior in existing.items():
        if source_id not in seen and not prior["closed_at"]:
            conn.execute("UPDATE jobs SET closed_at = ? WHERE id = ?", (now, prior["id"]))
            _event(conn, prior["id"], now, "closed")
            counts.closed += 1
    return counts


def _event(conn: sqlite3.Connection, job_id: int, at: str, kind: str) -> None:
    conn.execute("INSERT INTO events (job_id, at, kind) VALUES (?, ?, ?)", (job_id, at, kind))


def open_count(conn: sqlite3.Connection, slug: str) -> int:
    return conn.execute(
        "SELECT count(*) FROM jobs WHERE company = ? AND closed_at IS NULL", (slug,)
    ).fetchone()[0]


def record_run(
    conn: sqlite3.Connection, at: str, slug: str, status: str, counts: Counts | None, error: str | None
) -> None:
    c = counts or Counts()
    conn.execute(
        "INSERT INTO runs (at, company, status, fetched, new, changed, closed, error) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (at, slug, status, c.fetched, c.new, c.changed, c.closed, error),
    )


def rebuild_search_index(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO jobs_fts (jobs_fts) VALUES ('rebuild')")
