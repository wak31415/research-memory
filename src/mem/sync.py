"""Reconcile the derived index with the vault through ``index_entity`` (the seam
later tasks extend); a malformed file is contained to ``report.errors``, never aborting."""
import re
import sqlite3
from datetime import date, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from mem.artifacts import (artifacts_changed, index_artifacts,
                           indexed_artifacts_changed, validate_artifact_path)
from mem.blocks import replace_body_blocks
from mem.blocks_v1 import ingest_sidecar_blocks
from mem.embed import Embedder
from mem.entity import Entity, entity_from_document, format_ts
from mem.errors import FrontmatterError
from mem.frontmatter import Document, parse_document
from mem.index_db import EntityRow, all_entities, delete_entity, upsert_entity, wipe_index
from mem.relations import replace_relations, resolve_pending
from mem.revision import compute_revision
from mem.storage import ScanBatch
from mem.vault import Vault
from mem.vectors import delete_vectors, ensure_vec_table, upsert_vectors

_DATE_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}-")


class SyncReport(BaseModel):
    added: list[str] = []
    updated: list[str] = []
    removed: list[str] = []          # entity ids of vanished files
    unmanaged: list[str] = []        # md paths without valid id frontmatter
    errors: list[str] = []           # "path: message"
    next_cursor: str | None = None


def _json_safe(v: Any) -> Any:
    """Deep-convert ruamel nodes, datetimes, and dates to JSON-serializable primitives."""
    if isinstance(v, dict):
        return {k: _json_safe(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_json_safe(x) for x in v]
    if isinstance(v, datetime):  # subclass of date -- must precede the date branch
        return format_ts(v)
    return v.isoformat() if isinstance(v, date) else v


def _embed_rows(conn: sqlite3.Connection, embedder: Embedder, sql: str, params: tuple) -> None:
    """Embed the (rowid, context, text) rows ``sql`` selects, as ``context + "\\n" + text``."""
    upsert_vectors(conn, embedder, [(r["rowid"], f'{r["context"]}\n{r["text"]}')
                                    for r in conn.execute(sql, params).fetchall()])


def index_entity(vault: Vault, conn: sqlite3.Connection, path: Path, text: str,
                 doc: Document, entity: Entity, embedder: Embedder | None = None,
                 *, ref: str | None = None, mtime: float | None = None,
                 backend_revision: str | None = None, artifact_store=None) -> EntityRow:
    """Build and upsert one EntityRow. The single indexing seam (blocks/FTS/vectors)."""
    stem = path.stem  # the filename is the human handle; drop the date prefix if dated
    if vault.registry.get(entity.category).dated:
        stem = _DATE_PREFIX.sub("", stem, count=1)
    row = EntityRow(
        id=entity.id, category=entity.category, slug=stem,
        path=ref or path.relative_to(vault.root).as_posix(),
        title=entity.title, projects=entity.projects, project_key=entity.project_key,
        status=entity.status, outcome=entity.outcome,
        estimated_gpu_hours=entity.estimated_gpu_hours,
        estimated_impact=entity.estimated_impact,
        created=format_ts(entity.created), updated=format_ts(entity.updated),
        frontmatter=_json_safe(doc.frontmatter), tags=list(entity.tags),
        revision=backend_revision or compute_revision(text),
        mtime=path.stat().st_mtime if mtime is None else mtime,
    )
    # upsert_entity FIRST so replace_relations resolves self-links; lone end commit => atomic build
    upsert_entity(conn, row)
    replace_relations(conn, entity.id, entity, entity.body)
    where = "entity_id = ? AND artifact_id = 'body'"
    if embedder is not None:  # drop the replaced blocks' now-orphaned vectors first
        delete_vectors(conn, [r["rowid"] for r
                              in conn.execute(f"SELECT rowid FROM blocks WHERE {where}", (entity.id,))])
    replace_body_blocks(conn, row, entity.body)
    if embedder is not None:
        _embed_rows(conn, embedder, f"SELECT rowid, context, text FROM blocks WHERE {where}",
                    (entity.id,))
    index_artifacts(
        vault, conn, entity, row, artifact_store)  # declared artifacts, still inside this txn
    declared = {a["artifact_id"] for a in conn.execute(  # currently declares a live sidecar
        "SELECT artifact_id FROM artifacts WHERE entity_id = ? AND blocks_path IS NOT NULL",
        (entity.id,)).fetchall()}
    stale = {b["artifact_id"] for b in conn.execute(  # blocks whose sidecar declaration dropped
        "SELECT DISTINCT artifact_id FROM blocks WHERE entity_id = ? AND artifact_id != 'body'",
        (entity.id,)).fetchall()} - declared
    for aid in stale:  # clear via the same insert-only choreography, empty text = clear-only
        ingest_sidecar_blocks(conn, row, {"artifact_id": aid}, "")
    for a in conn.execute(  # ingest each declared blocks sidecar into the same txn
            "SELECT artifact_id, role, revision, blocks_path, blocks_revision FROM artifacts "
            "WHERE entity_id = ? AND blocks_path IS NOT NULL", (entity.id,)).fetchall():
        location = a["blocks_path"]
        if location.startswith("artifact:") and artifact_store is not None:
            with artifact_store.open(location.removeprefix("artifact:")) as stream:
                blocks_text = stream.read().decode("utf-8")
        else:
            p = validate_artifact_path(vault.root, location)
            blocks_text = p.read_text(encoding="utf-8") if p.exists() else ""
        ingest_sidecar_blocks(conn, row, a, blocks_text)
    conn.commit()  # the whole entity build commits atomically here, or not at all
    return row


def _post_scan(conn: sqlite3.Connection) -> None:
    """Re-resolve relation targets left dangling by an earlier sync -- e.g. a
    wikilink to an entity that only gets created later in this walk or a future one."""
    resolve_pending(conn)


def sync_vault(vault: Vault, conn: sqlite3.Connection, rebuild: bool = False,
               embedder: Embedder | None = None, artifact_store=None) -> SyncReport:
    report = SyncReport()
    if rebuild:
        wipe_index(conn)
    if embedder is not None:  # create the vec table now so delete/re-embed paths can touch it
        ensure_vec_table(conn, embedder.dims)
    prior = {r.id: r for r in all_entities(conn)}
    prior_by_path = {r.path: r for r in prior.values()}
    seen: dict[str, str] = {}  # id -> vault-relative path; first by sorted path wins
    scanned_paths: set[str] = set()
    for path in vault.entity_paths():
        rel = path.relative_to(vault.root).as_posix()
        scanned_paths.add(rel)
        text = path.read_text(encoding="utf-8")
        try:
            doc = parse_document(text)
        except FrontmatterError:
            report.unmanaged.append(rel)
            continue
        if "id" not in doc.frontmatter:
            report.unmanaged.append(rel)
            continue
        try:
            entity = entity_from_document(doc)
            vault.registry.get(entity.category)  # unknown category raises
            if entity.id in seen:
                report.errors.append(f"{rel}: duplicate id {entity.id} (kept {seen[entity.id]})")
                continue
            old_at_path = prior_by_path.get(rel)
            if old_at_path is not None and old_at_path.id != entity.id:
                delete_entity(conn, old_at_path.id)
                prior.pop(old_at_path.id, None)
            seen[entity.id] = rel
            was = prior.get(entity.id)
            if (not rebuild and was is not None and was.path == rel
                    and was.mtime == path.stat().st_mtime
                    and was.revision == compute_revision(text)
                    and not artifacts_changed(vault, conn, entity, artifact_store)):
                continue  # unchanged: path + mtime + revision all match
            index_entity(
                vault, conn, path, text, doc, entity, embedder,
                artifact_store=artifact_store)
            (report.added if was is None else report.updated).append(rel)
        except Exception as exc:  # containment: one bad file never aborts the scan
            conn.rollback()  # discard the half-built entity so its partial rows never commit
            report.errors.append(f"{rel}: {exc}")
            continue
    vanished = {
        entity_id for entity_id, row in prior.items()
        if entity_id not in seen and row.path not in scanned_paths
    }
    for entity_id in sorted(vanished):
        delete_entity(conn, entity_id)
        conn.commit()  # one committed transaction per removal
        report.removed.append(entity_id)
    _post_scan(conn)
    if embedder is not None:  # lazy migration: embed blocks whose vector is missing or stale --
        _embed_rows(conn, embedder,  # a dims-changing swap drops+empties the vec table, so MISSING
                    "SELECT b.rowid AS rowid, b.context AS context, b.text AS text "
                    "FROM blocks b LEFT JOIN vectors v ON v.block_rowid = b.rowid "
                    "WHERE v.block_rowid IS NULL OR v.model != ?",
                    (embedder.model_id,))
    conn.commit()  # persist the lazy re-embed (and the pre-loop vec table on a no-op sync)
    return report


def sync_backend(vault: Vault, backend, conn: sqlite3.Connection, rebuild: bool = False,
                 embedder: Embedder | None = None, cursor: str | None = None,
                 artifact_store=None) -> SyncReport:
    """Incrementally reconcile any canonical backend into the derived index."""
    if isinstance(backend, __import__("mem.storage", fromlist=["FileStorageBackend"]).FileStorageBackend):
        return sync_vault(vault, conn, rebuild, embedder, artifact_store)
    report = SyncReport()
    if rebuild:
        wipe_index(conn)
    if embedder is not None:
        ensure_vec_table(conn, embedder.dims)
    prior = {row.id: row for row in all_entities(conn)}
    by_ref = {row.path: row for row in prior.values()}
    seen: set[str] = set()
    scanned_refs: set[str] = set()
    scanned = backend.scan(None if rebuild else cursor)
    if isinstance(scanned, ScanBatch):
        items, complete_snapshot = scanned.items, scanned.complete_snapshot
        report.next_cursor = scanned.cursor
    else:
        items, complete_snapshot = scanned, True
    removed_ids: set[str] = set()
    for item in items:
        scanned_refs.add(item.ref)
        old = by_ref.get(item.ref)
        if item.deleted:
            if old is not None:
                delete_entity(conn, old.id)
                removed_ids.add(old.id)
                report.removed.append(old.id)
            continue
        if old is not None and old.revision == item.revision and not rebuild:
            if indexed_artifacts_changed(
                    vault, conn, old.id, artifact_store):
                old = None  # fetch and reindex below
            else:
                seen.add(old.id)
                continue
        try:
            stored = backend.read(item.ref)
            doc = parse_document(stored.content or "")
            entity = entity_from_document(doc)
            vault.registry.get(entity.category)
            if entity.id in seen:
                report.errors.append(f"{item.ref}: duplicate id {entity.id}")
                continue
            if old is not None and old.id != entity.id:
                delete_entity(conn, old.id)
                prior.pop(old.id, None)
            seen.add(entity.id)
            index_entity(vault, conn, Path(item.ref), stored.content or "", doc, entity,
                         embedder, ref=item.ref, mtime=0,
                         backend_revision=stored.revision, artifact_store=artifact_store)
            (report.added if entity.id not in prior else report.updated).append(item.ref)
        except Exception as exc:
            conn.rollback()
            report.errors.append(f"{item.ref}: {exc}")
    # A scanned-but-temporarily-unreadable ref retains its last good derived row.
    # Only absence from a complete backend scan proves canonical deletion.
    vanished = {
        entity_id for entity_id, row in prior.items()
        if complete_snapshot and entity_id not in seen and row.path not in scanned_refs
    } - removed_ids
    for entity_id in sorted(vanished):
        delete_entity(conn, entity_id)
        conn.commit()
        report.removed.append(entity_id)
    _post_scan(conn)
    if embedder is not None:
        _embed_rows(
            conn, embedder,
            "SELECT b.rowid AS rowid, b.context AS context, b.text AS text "
            "FROM blocks b LEFT JOIN vectors v ON v.block_rowid = b.rowid "
            "WHERE v.block_rowid IS NULL OR v.model != ?",
            (embedder.model_id,),
        )
    conn.commit()
    return report
