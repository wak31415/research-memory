import json
import logging
import sqlite3

import pytest

from mem.ops_db import (
    OPS_SCHEMA_VERSION,
    delete_head,
    get_head,
    log_event,
    log_search,
    mark_op,
    open_ops,
    pending_ops,
    record_op,
    set_head,
)


@pytest.fixture
def ops_conn():
    return open_ops(":memory:")

def test_jobs_and_idempotency_tables_exist(ops_conn):
    names = {r[0] for r in ops_conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"jobs", "idempotency"} <= names

def test_fresh_open_seeds_version_silently_and_keeps_data_on_reopen(tmp_path, caplog):
    path = tmp_path / "ops.db"
    with caplog.at_level(logging.WARNING):
        conn = open_ops(path)
        set_head(conn, "01A", "papers/x.md", "rev1")
        conn.close()
        conn2 = open_ops(path)  # reopen: must not warn, must not lose data
    assert not [r for r in caplog.records if r.name == "mem.ops_db"]
    assert get_head(conn2, "01A")["revision"] == "rev1"

def test_open_ops_migrates_added_jobs_columns_in_place(tmp_path, caplog):
    # Hand-build a pre-migration ops.db: correct schema_version, but the jobs
    # table predates the last_error and lane columns. This must NOT trip the
    # version-gate wipe -- only additive ALTER TABLEs -- so oplog/entity_heads/jobs
    # data from before the migration all survive untouched.
    path = tmp_path / "ops.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.execute("INSERT INTO meta (key, value) VALUES ('schema_version', ?)",
                 (str(OPS_SCHEMA_VERSION),))
    conn.execute("CREATE TABLE entity_heads (entity_id TEXT PRIMARY KEY, path TEXT NOT NULL, "
                 "revision TEXT NOT NULL, updated_at TEXT NOT NULL)")
    conn.execute("INSERT INTO entity_heads VALUES ('01A', 'papers/x.md', 'rev1', 't')")
    conn.execute("CREATE TABLE oplog (id INTEGER PRIMARY KEY, ts TEXT NOT NULL, actor TEXT NOT NULL, "
                 "op TEXT NOT NULL, entity_id TEXT, before_revision TEXT, after_revision TEXT, "
                 "detail TEXT NOT NULL DEFAULT '{}', state TEXT NOT NULL)")
    conn.execute("INSERT INTO oplog (ts, actor, op, state) VALUES ('t', 'user', 'entity.create', 'applied')")
    conn.execute(  # pre-migration jobs table: no last_error column
        "CREATE TABLE jobs (id INTEGER PRIMARY KEY, ts TEXT NOT NULL, type TEXT NOT NULL, "
        "payload TEXT NOT NULL DEFAULT '{}', status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, "
        "run_after TEXT)")
    conn.execute("INSERT INTO jobs (ts, type, payload, status, attempts) VALUES "
                 "('t', 'x', '{}', 'failed', 3)")
    conn.commit()
    conn.close()

    with caplog.at_level(logging.WARNING):
        reopened = open_ops(path)

    assert not [r for r in caplog.records if r.name == "mem.ops_db"]  # additive migration, no wipe
    cols = {r["name"] for r in reopened.execute("PRAGMA table_info(jobs)")}
    assert {"last_error", "lane"} <= cols
    job = reopened.execute("SELECT type, status, attempts, lane FROM jobs").fetchone()
    assert job["type"] == "x" and job["status"] == "failed" and job["attempts"] == 3
    assert job["lane"] is None  # a job enqueued before lanes existed is simply unlaned
    assert get_head(reopened, "01A")["revision"] == "rev1"
    assert pending_ops(reopened) == []  # the seeded row was 'applied', not 'pending'
    assert reopened.execute("SELECT COUNT(*) FROM oplog").fetchone()[0] == 1

def test_schema_version_mismatch_wipes_loudly(tmp_path, caplog):
    path = tmp_path / "ops.db"
    conn = open_ops(path)
    record_op(conn, actor="user", op="entity.create", entity_id="01A")
    conn.execute("UPDATE meta SET value = '0' WHERE key = 'schema_version'")
    conn.commit()
    conn.close()

    with caplog.at_level(logging.WARNING):
        conn2 = open_ops(path)

    assert "0" in caplog.text and str(OPS_SCHEMA_VERSION) in caplog.text
    assert pending_ops(conn2) == []
    ver = conn2.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0]
    assert ver == str(OPS_SCHEMA_VERSION)

def test_record_op_pending_then_mark_applied_or_failed(ops_conn):
    op_id = record_op(ops_conn, actor="user", op="entity.create", entity_id="01A",
                       after_revision="rev1", detail={"reason": "test"})
    pending = pending_ops(ops_conn)
    assert len(pending) == 1 and pending[0]["id"] == op_id and pending[0]["state"] == "pending"
    assert json.loads(pending[0]["detail"]) == {"reason": "test"}

    other_id = record_op(ops_conn, actor="user", op="entity.delete")  # detail defaults to {}
    row = ops_conn.execute("SELECT detail FROM oplog WHERE id = ?", (other_id,)).fetchone()
    assert json.loads(row["detail"]) == {}

    mark_op(ops_conn, op_id, "applied")
    mark_op(ops_conn, other_id, "failed")
    assert pending_ops(ops_conn) == []
    states = {r["id"]: r["state"] for r in ops_conn.execute("SELECT id, state FROM oplog")}
    assert states == {op_id: "applied", other_id: "failed"}

def test_head_crud(ops_conn):
    assert get_head(ops_conn, "01A") is None
    set_head(ops_conn, "01A", "papers/x.md", "rev1")
    assert get_head(ops_conn, "01A")["revision"] == "rev1"
    set_head(ops_conn, "01A", "papers/x.md", "rev2")
    assert get_head(ops_conn, "01A")["revision"] == "rev2"
    delete_head(ops_conn, "01A")
    assert get_head(ops_conn, "01A") is None

def test_log_search_and_log_event_insert_rows(ops_conn):
    log_search(ops_conn, "attention", {"hits": 3})
    row = ops_conn.execute("SELECT * FROM search_log").fetchone()
    assert row["query"] == "attention" and json.loads(row["detail"]) == {"hits": 3}

    event_id = log_event(ops_conn, "index.rebuild", {"n": 5}, handler="rebuild", outcome="ok")
    row = ops_conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    assert row["name"] == "index.rebuild" and json.loads(row["payload"]) == {"n": 5}
    assert row["handler"] == "rebuild" and row["outcome"] == "ok"
