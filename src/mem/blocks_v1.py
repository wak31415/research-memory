"""mem.blocks.v1 sidecar ingest: a text artifact's declared JSONL ``blocks`` sidecar is parsed into
``blocks`` under the artifact's own id, searchable with complete locators. FTS stays insert-only
(mem.fts): old rows' entries are cleared + vectors dropped while readable, then rows are reinserted."""
import json
import sqlite3

from mem.blocks import Block, context_header
from mem.errors import MemError
from mem.fts import fts_replace
from mem.index_db import EntityRow
from mem.search import Locator
from mem.vectors import delete_vectors


def parse_blocks_v1(text: str) -> list[Block]:
    """Parse mem.blocks.v1 JSONL (one JSON object per non-blank line): required ``id``, optional
    ``text``, ``section_path`` (list joined " > "), ``page`` (extras tolerated); ordinal = 0-based
    order. Invalid JSON / missing ``id`` -> ``MemError`` naming the 1-based line."""
    blocks: list[Block] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError as exc:
            raise MemError(f"blocks.v1 line {lineno}: invalid JSON ({exc})") from None
        if not isinstance(rec, dict) or "id" not in rec:
            raise MemError(f"blocks.v1 line {lineno}: record needs an 'id'")
        sp = rec.get("section_path")
        blocks.append(Block(block_id=str(rec["id"]), ordinal=len(blocks),
                            text=str(rec.get("text", "")),
                            section_path=" > ".join(sp) if isinstance(sp, list) else sp,
                            page=rec.get("page")))
    return blocks


def ingest_sidecar_blocks(conn: sqlite3.Connection, row: EntityRow, artifact: sqlite3.Row,
                          text: str) -> None:
    """Replace ``artifact``'s (an ``artifacts`` row) sidecar blocks for ``row`` insert-only; ``text``
    is the sidecar content ('' when absent -> old rows cleared, none added). Rows are stamped with
    the artifact/sidecar revisions and a context header."""
    aid = artifact["artifact_id"]
    old = conn.execute("SELECT rowid FROM blocks WHERE entity_id = ? AND artifact_id = ?",
                       (row.id, aid)).fetchall()
    delete_vectors(conn, [r["rowid"] for r in old])            # drop vectors while rowids resolve
    for r in old:
        conn.execute("DELETE FROM blocks_fts WHERE rowid = ?", (r["rowid"],))  # FTS, still readable
    conn.execute("DELETE FROM blocks WHERE entity_id = ? AND artifact_id = ?", (row.id, aid))
    for b in parse_blocks_v1(text):
        if not b.text:  # id-only record -- keep the parser lenient, guard the noise here
            continue
        conn.execute(
            "INSERT INTO blocks (entity_id, artifact_id, artifact_revision, blocks_revision, "
            "block_id, ordinal, text, context, section_path, page) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (row.id, aid, artifact["revision"], artifact["blocks_revision"], b.block_id, b.ordinal,
             b.text, context_header(row.title, row.category, artifact["role"], b.section_path),
             b.section_path, b.page))
    fts_replace(conn, row.id, aid)


def verify_locator(conn: sqlite3.Connection, locator: Locator) -> bool:
    """True iff the located block still exists at the locator's revisions (a change restamps them)."""
    return conn.execute(
        "SELECT 1 FROM blocks WHERE entity_id = ? AND artifact_id = ? AND block_id = ? "
        "AND artifact_revision = ? AND blocks_revision = ?",
        (locator.entity_id, locator.artifact_id, locator.block_id,
         locator.artifact_revision, locator.blocks_revision)).fetchone() is not None
