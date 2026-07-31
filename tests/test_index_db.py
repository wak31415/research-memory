import sqlite3

from mem import db
from mem.index_db import (
    INDEX_SCHEMA_VERSION,
    EntityRow,
    all_entities,
    delete_entity,
    get_entity,
    open_index,
    upsert_entity,
)
from mem.vectors import ensure_vec_table

ROW = EntityRow(
    id="01A", category="paper", slug="attention", path="papers/attention.md",
    title="Attention", project="p1", status="active", tags=["nlp", "transformers"],
    created="2026-07-20T10:00:00Z", updated="2026-07-21T12:00:00Z",
    frontmatter={"id": "01A", "category": "paper", "title": "Attention"},
    revision="rev1", mtime=1721558400.0,
)


def test_connect_sets_pragmas_and_row_factory(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    assert conn.row_factory is sqlite3.Row
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_upsert_get_by_id_and_slug_round_trip_all_fields(index_conn):
    upsert_entity(index_conn, ROW)
    assert get_entity(index_conn, "01A") == ROW
    assert get_entity(index_conn, "attention") == ROW


def test_get_unknown_returns_none(index_conn):
    assert get_entity(index_conn, "nope") is None


def test_upsert_is_update_on_conflicting_id(index_conn):
    upsert_entity(index_conn, ROW)
    upsert_entity(index_conn, ROW.model_copy(update={"title": "renamed"}))
    assert get_entity(index_conn, "01A").title == "renamed"
    assert len(all_entities(index_conn)) == 1


def test_delete_removes_entity(index_conn):
    upsert_entity(index_conn, ROW)
    delete_entity(index_conn, "01A")
    assert get_entity(index_conn, "01A") is None


def test_all_entities_ordered_by_updated_desc(index_conn):
    upsert_entity(index_conn, ROW.model_copy(update={"id": "01A", "updated": "2026-07-01T00:00:00Z"}))
    upsert_entity(index_conn, ROW.model_copy(update={"id": "01B", "slug": "b", "updated": "2026-07-21T00:00:00Z"}))
    upsert_entity(index_conn, ROW.model_copy(update={"id": "01C", "slug": "c", "updated": "2026-07-10T00:00:00Z"}))
    assert [e.id for e in all_entities(index_conn)] == ["01B", "01C", "01A"]


def test_schema_version_mismatch_wipes_and_recreates(tmp_path):
    path = tmp_path / "index.db"
    conn = open_index(path)
    upsert_entity(conn, ROW)
    conn.execute("UPDATE meta SET value = '0' WHERE key = 'schema_version'")
    conn.commit()
    conn.close()

    conn2 = open_index(path)
    assert all_entities(conn2) == []
    ver = conn2.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0]
    assert ver == str(INDEX_SCHEMA_VERSION)


def test_open_index_registers_vec0_before_any_vectors_table_exists(tmp_path):
    """vec0 is a property of the connection, not of whoever created the table: a
    connection opened while the index was keyword-only must still read ``vectors``
    once another connection (the sync-runner service) creates it."""
    path = tmp_path / "index.db"
    early = open_index(path)                 # opened before any vectors table exists
    ensure_vec_table(open_index(path), 8)    # a second connection creates it later
    assert early.execute("SELECT COUNT(*) FROM vectors").fetchone()[0] == 0
