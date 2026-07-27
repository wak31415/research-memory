"""Declared artifacts: entities name external files (full text, tables, transcripts) in
frontmatter; the service DERIVES their revision by hashing bytes at scan time and stores it in
the index -- frontmatter is never rewritten for bookkeeping. Paths are vault-relative and must
resolve inside the vault (unlike entity discovery, ``_``/``.`` folders ARE allowed here)."""
import hashlib
import sqlite3
from pathlib import Path

from mem.entity import Entity
from mem.errors import MemError
from mem.index_db import EntityRow
from mem.vault import Vault


def validate_artifact_path(vault_root: Path, path: str) -> Path:
    """Resolve a vault-relative artifact path to an absolute one, rejecting escapes
    (absolute path, ``..``, or a symlink pointing out) -- resolve() collapses both so
    the containment check sees the real target. MemError on any violation."""
    if Path(path).is_absolute():
        raise MemError(f"artifact path must be vault-relative: {path}")
    root = vault_root.resolve()
    resolved = (root / path).resolve()
    if not resolved.is_relative_to(root):
        raise MemError(f"artifact path escapes the vault: {path}")
    return resolved


def _revision(vault_root: Path, path: str) -> str:
    """sha256 over the artifact's RAW bytes (no LF normalization -- artifacts are bytes);
    a declared-but-absent file hashes to '' so the row stays visible."""
    resolved = validate_artifact_path(vault_root, path)
    return hashlib.sha256(resolved.read_bytes()).hexdigest() if resolved.exists() else ""


def _decl_revision(vault_root: Path, artifact) -> str:
    if artifact.path is None:
        return artifact.revision or ""
    resolved = validate_artifact_path(vault_root, artifact.path)
    if resolved.is_dir():
        return artifact.revision or ""
    return _revision(vault_root, artifact.path)


def index_artifacts(vault: Vault, conn: sqlite3.Connection, entity: Entity, row: EntityRow) -> None:
    """Rewrite the entity's declared-artifact rows inside index_entity's txn (never commits
    itself). Each artifact and any declared blocks sidecar gets its byte-derived revision."""
    conn.execute("DELETE FROM artifacts WHERE entity_id = ?", (entity.id,))
    for a in entity.artifacts:
        blocks_revision = _revision(vault.root, a.blocks) if a.blocks is not None else ""
        conn.execute(
            "INSERT INTO artifacts (entity_id, artifact_id, role, path, media_type, "
            "revision, blocks_path, blocks_revision) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (entity.id, a.id, a.role, a.location, a.media_type,
             _decl_revision(vault.root, a), a.blocks, blocks_revision),
        )
