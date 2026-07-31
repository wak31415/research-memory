"""sqlite-vec vector leg: a lazily-created ``vec0`` table (width depends on the embedder, so
kept out of the static schema) of one embedding per block rowid, model id stamped per row.
"""
import logging
import sqlite3
import struct

import sqlite_vec
from pydantic import BaseModel

from mem.embed import Embedder
from mem.errors import MemError

logger = logging.getLogger(__name__)


class VectorHit(BaseModel):
    block_rowid: int
    entity_id: str
    block_id: str
    artifact_id: str
    rank: int  # 1-based

def _serialize(vec: list[float]) -> bytes:
    return struct.pack(f"{len(vec)}f", *vec)

def _load(conn: sqlite3.Connection) -> None:
    """Register the vec0 module on ``conn`` once; every op on the virtual table needs it. Probe
    first: re-loading an already-registered extension mid-transaction fails ('error during
    initialization'), and callers now share one open transaction, so load strictly once."""
    try:
        conn.execute("SELECT vec_version()")
        return  # already registered on this connection
    except sqlite3.OperationalError:
        pass  # no such function yet -- fall through and load it (reached only when unregistered)
    try:
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)
    except (AttributeError, sqlite3.OperationalError) as exc:
        raise MemError(f"sqlite-vec extension could not load: {exc}") from exc

def load_extension(conn: sqlite3.Connection) -> bool:
    """Best-effort ``_load`` for connection setup: whether vec0 is registered must be a
    property of the connection, not of whoever happened to create the ``vectors`` table --
    otherwise a reader opened before another connection created it hits 'no such module:
    vec0'. A build that cannot load extensions at all degrades to keyword-only instead of
    failing the open; the vec0 operations themselves still raise."""
    try:
        _load(conn)
        return True
    except MemError as exc:
        logger.warning("sqlite-vec unavailable; this connection is keyword-only: %s", exc)
        return False

def ensure_vec_table(conn: sqlite3.Connection, dims: int) -> None:
    """Create ``vectors`` at ``dims`` if absent; a different existing width drops + recreates."""
    _load(conn)
    cur = conn.execute("SELECT value FROM meta WHERE key='vec_dims'").fetchone()
    if cur is not None and cur["value"] != str(dims):
        conn.execute("DROP TABLE IF EXISTS vectors")
        conn.execute("DELETE FROM meta WHERE key='vec_dims'")
        cur = None
    conn.execute(f"CREATE VIRTUAL TABLE IF NOT EXISTS vectors USING vec0("
                 f"block_rowid INTEGER PRIMARY KEY, embedding FLOAT[{dims}], +model TEXT)")
    if cur is None:
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('vec_dims', ?)", (str(dims),))

def upsert_vectors(conn: sqlite3.Connection, embedder: Embedder, rows: list[tuple[int, str]]) -> None:
    """Embed ``rows`` of (block_rowid, embed-text) in batches of 32, stamped with the model id."""
    ensure_vec_table(conn, embedder.dims)
    for i in range(0, len(rows), 32):
        batch = rows[i:i + 32]
        for (rowid, _), vec in zip(batch, embedder.embed([t for _, t in batch])):
            conn.execute("DELETE FROM vectors WHERE block_rowid = ?", (rowid,))
            conn.execute("INSERT INTO vectors (block_rowid, embedding, model) VALUES (?, ?, ?)",
                         (rowid, _serialize(vec), embedder.model_id))

def delete_vectors(conn: sqlite3.Connection, block_rowids: list[int]) -> None:
    """No-op when no embedder was ever configured (the table is absent)."""
    if not block_rowids or not conn.execute("SELECT 1 FROM sqlite_master WHERE name='vectors'").fetchone():
        return
    _load(conn)
    conn.executemany("DELETE FROM vectors WHERE block_rowid = ?", [(r,) for r in block_rowids])

def search_vector(conn: sqlite3.Connection, embedder: Embedder, query: str,
                  limit: int = 50) -> list[VectorHit]:
    """KNN over ``vectors`` for ``query``'s embedding, joined to ``blocks`` for ids.
    Read-only: a missing table (no embedder ever configured, or dropped mid dims-swap)
    yields no hits -- never ``ensure_vec_table``, whose destructive drop has no place on a read."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='vectors'").fetchone():
        return []
    _load(conn)
    rows = conn.execute(
        "SELECT v.block_rowid AS block_rowid, b.entity_id AS entity_id, b.block_id AS block_id, "
        "b.artifact_id AS artifact_id FROM vectors v JOIN blocks b ON b.rowid = v.block_rowid "
        "WHERE v.embedding MATCH ? AND k = ? ORDER BY distance",
        (_serialize(embedder.embed([query])[0]), limit)).fetchall()
    return [VectorHit(block_rowid=r["block_rowid"], entity_id=r["entity_id"], block_id=r["block_id"],
                      artifact_id=r["artifact_id"], rank=i) for i, r in enumerate(rows, start=1)]
