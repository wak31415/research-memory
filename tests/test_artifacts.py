import hashlib

import pytest

from mem.artifacts import validate_artifact_path
from mem.entity import ArtifactDecl
from mem.errors import MemError, NotFoundError
from mem.fts import search_keyword
from mem.index_db import get_entity
from mem.service import MemService
from mem.sync import sync_vault

ARTS = ("artifacts:\n  - id: fulltext\n    role: full-text\n"
        "    path: _fulltext/attention.txt\n    media_type: text/plain\n"
        "    blocks: _fulltext/attention.blocks.jsonl\n")


def we(vault, rel, *, id, artifacts="", category="paper", title="T", body="body\n"):
    text = (f"---\nid: {id}\ncategory: {category}\ntitle: {title}\n"
            f"created: 2026-07-01T00:00:00Z\nupdated: 2026-07-01T00:00:00Z\n"
            f"{artifacts}---\n{body}")
    vault.atomic_write(vault.root / rel, text)


def _write(vault, rel, data: bytes):
    p = vault.root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)


@pytest.fixture
def svc(tmp_path):
    service = MemService(tmp_path / "vault", embedder=None)
    yield service
    service.close()


def test_declared_artifact_indexed_with_sha256(vault, index_conn):
    _write(vault, "_fulltext/attention.txt", b"hello bytes\n")
    _write(vault, "_fulltext/attention.blocks.jsonl", b'{"id":"b0"}\n')
    we(vault, "papers/attention.md", id="01A", artifacts=ARTS)
    sync_vault(vault, index_conn)
    art = index_conn.execute("SELECT * FROM artifacts WHERE entity_id='01A'").fetchone()
    assert art["artifact_id"] == "fulltext" and art["role"] == "full-text"
    assert art["path"] == "_fulltext/attention.txt" and art["media_type"] == "text/plain"
    assert art["revision"] == hashlib.sha256(b"hello bytes\n").hexdigest()
    assert art["blocks_path"] == "_fulltext/attention.blocks.jsonl"
    assert art["blocks_revision"] == hashlib.sha256(b'{"id":"b0"}\n').hexdigest()


def test_underscore_folder_allowed_and_resolves_inside_vault(vault):
    resolved = validate_artifact_path(vault.root, "_fulltext/x.txt")
    assert resolved == vault.root.resolve() / "_fulltext" / "x.txt"


def test_path_escape_attempts_rejected(vault):
    for bad in ["/etc/passwd", "../outside.txt", "papers/../../escape.txt"]:
        with pytest.raises(MemError):
            validate_artifact_path(vault.root, bad)


def test_symlink_escape_rejected(vault, tmp_path):
    outside = tmp_path / "secret.txt"
    outside.write_text("secret\n")
    link = vault.root / "_fulltext" / "link.txt"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(outside)
    with pytest.raises(MemError):
        validate_artifact_path(vault.root, "_fulltext/link.txt")


def test_changed_bytes_get_new_revision_on_resync(vault, index_conn):
    _write(vault, "_fulltext/attention.txt", b"v1\n")
    we(vault, "papers/attention.md", id="01A", artifacts=ARTS)
    sync_vault(vault, index_conn)
    rev1 = index_conn.execute("SELECT revision FROM artifacts WHERE entity_id='01A'").fetchone()[0]
    _write(vault, "_fulltext/attention.txt", b"v2 CHANGED\n")
    we(vault, "papers/attention.md", id="01A", artifacts=ARTS, body="edited\n")  # re-touch -> reindex
    sync_vault(vault, index_conn)
    rev2 = index_conn.execute("SELECT revision FROM artifacts WHERE entity_id='01A'").fetchone()[0]
    assert rev1 == hashlib.sha256(b"v1\n").hexdigest()
    assert rev2 == hashlib.sha256(b"v2 CHANGED\n").hexdigest() and rev2 != rev1


def test_changed_artifact_and_sidecar_reindex_without_manifest_edit(vault, index_conn):
    _write(vault, "_fulltext/attention.txt", b"v1\n")
    _write(
        vault, "_fulltext/attention.blocks.jsonl",
        b'{"id":"b0","text":"old searchable phrase"}\n')
    we(vault, "papers/attention.md", id="01A", artifacts=ARTS)
    sync_vault(vault, index_conn)

    _write(vault, "_fulltext/attention.txt", b"v2 changed\n")
    _write(
        vault, "_fulltext/attention.blocks.jsonl",
        b'{"id":"b0","text":"new searchable phrase"}\n')
    report = sync_vault(vault, index_conn)

    assert report.updated == ["papers/attention.md"]
    artifact = index_conn.execute(
        "SELECT revision FROM artifacts WHERE entity_id='01A'").fetchone()
    assert artifact["revision"] == hashlib.sha256(b"v2 changed\n").hexdigest()
    assert search_keyword(index_conn, "new searchable")[0].entity_id == "01A"
    assert search_keyword(index_conn, "old searchable") == []


def test_missing_artifact_file_is_visible_row_not_fatal(vault, index_conn):
    we(vault, "papers/attention.md", id="01A", artifacts=ARTS)  # no artifact bytes on disk
    report = sync_vault(vault, index_conn)
    assert report.added == ["papers/attention.md"]
    assert get_entity(index_conn, "01A") is not None  # entity still indexed
    art = index_conn.execute("SELECT revision, blocks_revision FROM artifacts "
                             "WHERE entity_id='01A'").fetchone()
    assert art["revision"] == "" and art["blocks_revision"] == ""


def test_artifacts_row_removed_with_entity(vault, index_conn):
    _write(vault, "_fulltext/attention.txt", b"x\n")
    we(vault, "papers/attention.md", id="01A", artifacts=ARTS)
    sync_vault(vault, index_conn)
    (vault.root / "papers/attention.md").unlink()
    sync_vault(vault, index_conn)
    assert index_conn.execute("SELECT COUNT(*) FROM artifacts WHERE entity_id='01A'").fetchone()[0] == 0


def test_read_artifact_returns_content_and_revision(svc):
    _write(svc.vault, "_fulltext/attention.txt", b"full text body\n")
    we(svc.vault, "papers/attention.md", id="01A", artifacts=ARTS)
    svc.sync()
    got = svc.read_artifact("01A", "fulltext")
    assert got.text == "full text body\n" and got.path == "_fulltext/attention.txt"
    assert got.media_type == "text/plain"
    assert got.revision == hashlib.sha256(b"full text body\n").hexdigest()


def test_read_undeclared_artifact_raises_notfound(svc):
    we(svc.vault, "papers/attention.md", id="01A")
    svc.sync()
    with pytest.raises(NotFoundError):
        svc.read_artifact("01A", "nope")


def test_read_artifact_uri_uses_configured_store(svc):
    saved = svc.save(category="paper", title="Stored", body="body")
    info = svc.artifact_store.put(
        "papers/stored/full-text.md", b"canonical stored text\n", "text/markdown")
    decl = ArtifactDecl(
        id="fulltext", role="full-text",
        uri="artifact:papers/stored/full-text.md", revision=info.revision,
        media_type="text/markdown",
    )
    svc.link_artifact(saved.id, artifact=decl, if_revision=saved.revision)

    got = svc.read_artifact(saved.id, "fulltext")

    assert got.path == "artifact:papers/stored/full-text.md"
    assert got.text == "canonical stored text\n"
    assert got.revision == svc.artifact_store.stat("papers/stored/full-text.md").revision
