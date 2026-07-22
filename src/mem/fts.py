"""FTS5 keyword search over ``blocks``: ``blocks_fts`` is an external-content
virtual table (tokenized text lives once, in ``blocks``) maintained manually --
never by triggers -- by whichever caller changes ``blocks`` rows.
"""
import re
import sqlite3

from pydantic import BaseModel

_TERM_RE = re.compile(r"\S+")


class KeywordHit(BaseModel):
    block_rowid: int
    entity_id: str
    block_id: str
    artifact_id: str
    rank: int  # 1-based
    snippet: str


def fts_replace(conn: sqlite3.Connection, entity_id: str, artifact_id: str) -> None:
    """Index every current ``blocks`` row for ``entity_id``/``artifact_id`` into
    ``blocks_fts``. Insert-only, by design: FTS5 external-content deletes/re-inserts
    against a rowid with no existing index entry corrupt the index (a documented
    FTS5 pitfall), so this must only run once per rowid, right after that row is
    inserted -- never against a rowid already indexed. The caller (``replace_body_blocks``,
    ``delete_entity``) is responsible for clearing an old rowid's entry itself, while
    its content row is still readable, before the row is deleted or reused.
    """
    rows = conn.execute(
        "SELECT rowid, text, context FROM blocks WHERE entity_id = ? AND artifact_id = ?",
        (entity_id, artifact_id),
    ).fetchall()
    for r in rows:
        conn.execute(
            "INSERT INTO blocks_fts (rowid, text, context) VALUES (?, ?, ?)",
            (r["rowid"], r["text"], r["context"]),
        )


def _sanitize(query: str) -> str:
    """Wrap each whitespace-separated term in double quotes (escaping embedded
    quotes) so FTS5 query-syntax metacharacters -- AND/OR/NOT, '-', ':', '(', ')',
    '*' -- are defused into literal text tokens instead of raising or misparsing.
    """
    terms = _TERM_RE.findall(query)
    return " ".join('"' + t.replace('"', '""') + '"' for t in terms)


def search_keyword(conn: sqlite3.Connection, query: str, limit: int = 50) -> list[KeywordHit]:
    """Rank blocks by bm25 relevance to ``query`` (sanitized against FTS syntax,
    matched with the default unicode61 tokenizer against both indexed columns),
    each with a highlighted snippet of its ``text`` column."""
    safe = _sanitize(query)
    if not safe:
        return []
    rows = conn.execute(
        "SELECT b.rowid AS block_rowid, b.entity_id AS entity_id, b.block_id AS block_id, "
        "b.artifact_id AS artifact_id, "
        "snippet(blocks_fts, 0, '**', '**', '…', 12) AS snippet "
        "FROM blocks_fts JOIN blocks b ON b.rowid = blocks_fts.rowid "
        "WHERE blocks_fts MATCH :q ORDER BY bm25(blocks_fts) LIMIT :limit",
        {"q": safe, "limit": limit},
    ).fetchall()
    return [
        KeywordHit(block_rowid=r["block_rowid"], entity_id=r["entity_id"], block_id=r["block_id"],
                   artifact_id=r["artifact_id"], rank=i, snippet=r["snippet"])
        for i, r in enumerate(rows, start=1)
    ]
