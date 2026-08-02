"""index.db: the derived search index over vault entities. Never truth -- always
reconstructible from vault files -- so a schema-version mismatch just wipes the
known tables and rebuilds them empty rather than migrating in place.
"""
import json
import sqlite3
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, model_validator

from mem.db import connect
from mem.vectors import _load, delete_vectors, load_extension

INDEX_SCHEMA_VERSION = 2

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS entities (
  id TEXT PRIMARY KEY, category TEXT NOT NULL, slug TEXT NOT NULL UNIQUE,
  path TEXT NOT NULL, title TEXT NOT NULL, projects TEXT NOT NULL DEFAULT '[]',
  project_key TEXT, status TEXT, outcome TEXT, estimated_gpu_hours REAL,
  estimated_impact TEXT,
  tags TEXT NOT NULL DEFAULT '[]',
  created TEXT NOT NULL, updated TEXT NOT NULL,
  frontmatter TEXT NOT NULL,
  revision TEXT NOT NULL, mtime REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_entities_category ON entities(category);
CREATE UNIQUE INDEX IF NOT EXISTS idx_entities_project_key
  ON entities(project_key) WHERE project_key IS NOT NULL;
CREATE TABLE IF NOT EXISTS relations (
  source TEXT NOT NULL,            -- entity id
  target TEXT,                     -- resolved entity id, NULL if unresolved
  target_ref TEXT NOT NULL,        -- as written (id or slug)
  type TEXT NOT NULL,
  origin TEXT NOT NULL CHECK(origin IN ('frontmatter','body')),
  UNIQUE(source, target_ref, type, origin)
);
CREATE INDEX IF NOT EXISTS idx_relations_source ON relations(source);
CREATE INDEX IF NOT EXISTS idx_relations_target ON relations(target);
CREATE TABLE IF NOT EXISTS artifacts (
  entity_id TEXT NOT NULL, artifact_id TEXT NOT NULL,
  role TEXT NOT NULL, path TEXT NOT NULL, media_type TEXT NOT NULL,
  revision TEXT NOT NULL DEFAULT '', blocks_path TEXT, blocks_revision TEXT NOT NULL DEFAULT '',
  UNIQUE(entity_id, artifact_id)
);
CREATE TABLE IF NOT EXISTS blocks (
  rowid INTEGER PRIMARY KEY,
  entity_id TEXT NOT NULL, artifact_id TEXT NOT NULL,
  artifact_revision TEXT NOT NULL, blocks_revision TEXT NOT NULL,
  block_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
  text TEXT NOT NULL, context TEXT NOT NULL,
  section_path TEXT, page INTEGER,
  UNIQUE(entity_id, artifact_id, block_id)
);
CREATE VIRTUAL TABLE IF NOT EXISTS blocks_fts USING fts5(
  text, context, content='blocks', content_rowid='rowid'
);
"""
_TABLES = ("entities", "meta", "relations", "blocks_fts", "blocks", "artifacts")
_COLS = (
    "id", "category", "slug", "path", "title", "projects", "project_key", "status",
    "outcome", "estimated_gpu_hours", "estimated_impact", "tags", "created", "updated",
    "frontmatter", "revision", "mtime",
)


class EntityRow(BaseModel):
    id: str
    category: str
    slug: str
    path: str
    title: str
    projects: list[str] = []
    project_key: str | None = None
    status: str | None = None
    outcome: str | None = None
    estimated_gpu_hours: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    estimated_impact: str | None = None
    tags: list[str] = []
    created: str
    updated: str
    frontmatter: dict[str, Any] = {}
    revision: str
    mtime: float

    @model_validator(mode="before")
    @classmethod
    def _legacy_project(cls, data):
        if isinstance(data, dict):
            data = dict(data)
            legacy = data.pop("project", None)
            if "projects" not in data and legacy is not None:
                data["projects"] = [legacy]
        return data

    @property
    def project(self) -> str | None:
        return self.projects[0] if self.projects else None


def wipe_index(conn: sqlite3.Connection) -> None:
    """Drop and recreate every derived table, reasserting the schema version --
    the clean slate a ``rebuild`` starts from (nothing in the index is truth)."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='vectors'").fetchone():
        _load(conn)  # register vec0 to DROP its table; skipped keyword-only so no extension needed
        conn.execute("DROP TABLE IF EXISTS vectors")  # dynamic width, so not in _SCHEMA
    for table in _TABLES:
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.executescript(_SCHEMA)
    conn.execute(
        "INSERT INTO meta (key, value) VALUES ('schema_version', ?)",
        (str(INDEX_SCHEMA_VERSION),),
    )
    conn.execute(
        "INSERT INTO meta (key, value) VALUES ('requires_full_sync', '1')")
    conn.commit()


def open_index(path: Path | str) -> sqlite3.Connection:
    conn = connect(path)
    # Register vec0 up front, before any statement opens a transaction: index.db is shared
    # by several long-lived connections (request service, sync-runner service, job worker),
    # and any of them may create the `vectors` table. Loading per connection at open time
    # is what lets every other connection read that table -- not just the one that wrote it.
    load_extension(conn)
    conn.executescript(_SCHEMA)
    row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    if row is None or row["value"] != str(INDEX_SCHEMA_VERSION):
        wipe_index(conn)
    return conn


def requires_full_sync(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT value FROM meta WHERE key = 'requires_full_sync'").fetchone()
    return row is not None and row["value"] == "1"


def mark_full_sync_complete(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO meta (key, value) VALUES ('requires_full_sync', '0') "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value")
    conn.commit()


def upsert_entity(conn: sqlite3.Connection, row: EntityRow) -> None:
    values = {
        **row.model_dump(exclude={"projects", "tags", "frontmatter"}),
        "projects": json.dumps(row.projects), "tags": json.dumps(row.tags),
        "frontmatter": json.dumps(row.frontmatter),
    }
    cols, params = ", ".join(_COLS), ", ".join(f":{c}" for c in _COLS)
    updates = ", ".join(f"{c}=excluded.{c}" for c in _COLS if c != "id")
    conn.execute(
        f"INSERT INTO entities ({cols}) VALUES ({params}) "
        f"ON CONFLICT(id) DO UPDATE SET {updates}",
        values,
    )


def _from_row(r: sqlite3.Row) -> EntityRow:
    d = dict(r)
    d["projects"] = json.loads(d["projects"])
    d["tags"], d["frontmatter"] = json.loads(d["tags"]), json.loads(d["frontmatter"])
    return EntityRow(**d)


def get_entity(conn: sqlite3.Connection, id_or_slug: str) -> EntityRow | None:
    row = conn.execute("SELECT * FROM entities WHERE id = ?", (id_or_slug,)).fetchone()
    row = row or conn.execute("SELECT * FROM entities WHERE slug = ?", (id_or_slug,)).fetchone()
    return _from_row(row) if row else None


def delete_entity(conn: sqlite3.Connection, entity_id: str) -> None:
    """Drop the entity and, in the same transaction, its relation footprint: rows
    it authored, and incoming rows demoted to unresolved (target=NULL) so a later
    recreate + resolve_pending re-links them."""
    conn.execute("DELETE FROM entities WHERE id = ?", (entity_id,))
    conn.execute("DELETE FROM relations WHERE source = ?", (entity_id,))
    conn.execute("UPDATE relations SET target = NULL WHERE target = ?", (entity_id,))
    rowids = [r["rowid"] for r
              in conn.execute("SELECT rowid FROM blocks WHERE entity_id = ?", (entity_id,)).fetchall()]
    delete_vectors(conn, rowids)  # vectors before their blocks, while rowids still resolve
    for rowid in rowids:
        conn.execute("DELETE FROM blocks_fts WHERE rowid = ?", (rowid,))       # before blocks too
    conn.execute("DELETE FROM blocks WHERE entity_id = ?", (entity_id,))
    conn.execute("DELETE FROM artifacts WHERE entity_id = ?", (entity_id,))


def all_entities(conn: sqlite3.Connection) -> list[EntityRow]:
    rows = conn.execute("SELECT * FROM entities ORDER BY updated DESC").fetchall()
    return [_from_row(r) for r in rows]
