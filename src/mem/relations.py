"""Relation extraction and resolution: frontmatter Relation declarations and body
wikilinks both index into ``relations``, re-resolved against entities by id then
slug -- unresolved targets keep target=NULL until a later sync creates them.
"""
import re
import sqlite3

from mem.entity import Entity
from mem.index_db import get_entity

WIKILINK_RE = re.compile(r"\[\[([^\]|]+)(?:\|[^\]]*)?\]\]")


def extract_wikilinks(body: str) -> list[str]:
    """Ordered, deduped ``[[target]]`` / ``[[target|label]]`` targets from a body."""
    targets = (m.group(1).strip() for m in WIKILINK_RE.finditer(body))
    return list(dict.fromkeys(targets))


def _resolve(conn: sqlite3.Connection, target_ref: str) -> str | None:
    entity = get_entity(conn, target_ref)
    return entity.id if entity else None


def replace_relations(conn: sqlite3.Connection, source_id: str, entity: Entity, body: str) -> None:
    """Rebuild every relation row for ``source_id`` from its current frontmatter
    declarations and body wikilinks -- the single seam ``index_entity`` calls."""
    conn.execute("DELETE FROM relations WHERE source = ?", (source_id,))
    rows = [(r.type, r.target, "frontmatter") for r in entity.relations]
    rows += [("references", target, "body") for target in extract_wikilinks(body)]
    for type_, target_ref, origin in rows:
        conn.execute(
            "INSERT OR IGNORE INTO relations (source, target, target_ref, type, origin) "
            "VALUES (?, ?, ?, ?, ?)",
            (source_id, _resolve(conn, target_ref), target_ref, type_, origin),
        )
    conn.commit()


def resolve_pending(conn: sqlite3.Connection) -> int:
    """Re-resolve rows left dangling by an earlier sync; returns the count fixed."""
    rows = conn.execute("SELECT rowid, target_ref FROM relations WHERE target IS NULL").fetchall()
    fixed = 0
    for row in rows:
        target = _resolve(conn, row["target_ref"])
        if target is not None:
            conn.execute("UPDATE relations SET target = ? WHERE rowid = ?", (target, row["rowid"]))
            fixed += 1
    conn.commit()
    return fixed


def relations_of(conn: sqlite3.Connection, entity_id: str, direction: str = "out") -> list[sqlite3.Row]:
    """Relations where ``entity_id`` is the source (``"out"``) or target (``"in"``)."""
    col = "source" if direction == "out" else "target"
    return conn.execute(
        f"SELECT * FROM relations WHERE {col} = ? ORDER BY rowid", (entity_id,)
    ).fetchall()
