"""ops.db: durable operational truth -- op log, entity heads, events, jobs,
idempotency, search log. Unlike index.db this is never derived and never
wiped by an index rebuild; only its own pre-1.0 schema_version gate may wipe
it, loudly. Helpers commit -- ops.db is not part of the index transaction.
"""
import json
import logging
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from mem.db import connect
from mem.entity import format_ts

logger = logging.getLogger(__name__)

OPS_SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS entity_heads (entity_id TEXT PRIMARY KEY, path TEXT NOT NULL,
  revision TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS oplog (id INTEGER PRIMARY KEY, ts TEXT NOT NULL, actor TEXT NOT NULL,
  op TEXT NOT NULL, entity_id TEXT, before_revision TEXT, after_revision TEXT,
  detail TEXT NOT NULL DEFAULT '{}', state TEXT NOT NULL CHECK(state IN ('pending', 'applied', 'failed')));
CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, ts TEXT NOT NULL, name TEXT NOT NULL,
  payload TEXT NOT NULL DEFAULT '{}', handler TEXT, outcome TEXT);
CREATE TABLE IF NOT EXISTS jobs (id INTEGER PRIMARY KEY, ts TEXT NOT NULL, type TEXT NOT NULL,
  payload TEXT NOT NULL DEFAULT '{}', status TEXT NOT NULL CHECK(status IN ('queued', 'running', 'done', 'failed')),
  attempts INTEGER NOT NULL DEFAULT 0, run_after TEXT, last_error TEXT, lane TEXT);
CREATE TABLE IF NOT EXISTS job_results (job_id INTEGER PRIMARY KEY, result TEXT NOT NULL,
  FOREIGN KEY(job_id) REFERENCES jobs(id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS idempotency (scope TEXT NOT NULL, op TEXT NOT NULL, key TEXT NOT NULL,
  request_hash TEXT, state TEXT, status INTEGER, response TEXT, ts TEXT, PRIMARY KEY(scope, op, key));
CREATE TABLE IF NOT EXISTS search_log (id INTEGER PRIMARY KEY, ts TEXT NOT NULL, query TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT '{}');
"""
_TABLES = ("meta", "entity_heads", "oplog", "events", "jobs", "job_results",
           "idempotency", "search_log")


def _now() -> str:
    return format_ts(datetime.now(UTC))

def wipe_ops(conn: sqlite3.Connection) -> None:
    """Drop and recreate every known table -- only called by the version gate."""
    for table in _TABLES:
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.executescript(_SCHEMA)
    conn.execute("INSERT INTO meta (key, value) VALUES ('schema_version', ?)",
                 (str(OPS_SCHEMA_VERSION),))
    conn.commit()

_ADDED_JOB_COLUMNS = (("last_error", "TEXT"), ("lane", "TEXT"))

def _migrate_jobs_columns(conn: sqlite3.Connection) -> None:
    """Idempotent in-place migration for pre-existing vaults: add the columns the
    jobs table grew after v1 without the destructive full-table wipe a
    schema_version bump would trigger. Every one is nullable with no default, so
    rows written before the migration stay valid (a pre-lane job is simply
    unlaned). Additive-only column changes belong here, not behind the version gate."""
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(jobs)")}
    for name, decl in _ADDED_JOB_COLUMNS:
        if name not in cols:
            conn.execute(f"ALTER TABLE jobs ADD COLUMN {name} {decl}")
    conn.commit()

def open_ops(path: Path | str) -> sqlite3.Connection:
    conn = connect(path)
    conn.executescript(_SCHEMA)
    _migrate_jobs_columns(conn)
    # Seed on cold start so a fresh (or ":memory:") db reads as version-matched,
    # not as a mismatch -- the loud wipe below must fire only on a genuine change.
    conn.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', ?)",
                 (str(OPS_SCHEMA_VERSION),))
    conn.commit()
    row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    if row["value"] != str(OPS_SCHEMA_VERSION):
        logger.warning("ops.db schema version %s != %s; wiping (pre-1.0 policy)",
                        row["value"], OPS_SCHEMA_VERSION)
        wipe_ops(conn)
    return conn

def record_op(conn, actor, op, entity_id=None, before_revision=None,
              after_revision=None, detail=None, state="pending") -> int:
    cur = conn.execute(
        "INSERT INTO oplog (ts, actor, op, entity_id, before_revision, after_revision, "
        "detail, state) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (_now(), actor, op, entity_id, before_revision, after_revision,
         json.dumps(detail or {}), state))
    conn.commit()
    return cur.lastrowid

def mark_op(conn, op_id, state: Literal["applied", "failed"]) -> None:
    conn.execute("UPDATE oplog SET state = ? WHERE id = ?", (state, op_id))
    conn.commit()


def set_op_after_revision(conn, op_id: int, revision: str) -> None:
    """Replace a predicted revision with the canonical backend's opaque revision."""
    conn.execute("UPDATE oplog SET after_revision = ? WHERE id = ?", (revision, op_id))
    conn.commit()

def pending_ops(conn) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM oplog WHERE state = 'pending' ORDER BY id").fetchall()

def get_head(conn, entity_id) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM entity_heads WHERE entity_id = ?", (entity_id,)).fetchone()

def set_head(conn, entity_id, path, revision) -> None:
    conn.execute(
        "INSERT INTO entity_heads (entity_id, path, revision, updated_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(entity_id) DO UPDATE SET path=excluded.path, revision=excluded.revision, "
        "updated_at=excluded.updated_at",
        (entity_id, path, revision, _now()))
    conn.commit()

def delete_head(conn, entity_id) -> None:
    conn.execute("DELETE FROM entity_heads WHERE entity_id = ?", (entity_id,))
    conn.commit()

def log_search(conn, query: str, detail: dict) -> None:
    conn.execute("INSERT INTO search_log (ts, query, detail) VALUES (?, ?, ?)",
                 (_now(), query, json.dumps(detail)))
    conn.commit()

def log_event(conn, name: str, payload: dict, handler=None, outcome=None) -> int:
    cur = conn.execute(
        "INSERT INTO events (ts, name, payload, handler, outcome) VALUES (?, ?, ?, ?, ?)",
        (_now(), name, json.dumps(payload), handler, outcome))
    conn.commit()
    return cur.lastrowid
