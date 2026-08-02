"""MemService.attach_artifact + PluginContext.artifacts (WP-G): a producer writes
artifact bytes (and any blocks sidecar) atomically BEFORE updating the entity
manifest, then op-logs the manifest change; index_entity derives revisions and
ingests the sidecar so its blocks are searchable."""
import hashlib
import types

import pytest

from mem.entity import ArtifactDecl
from mem.errors import MemError, NotFoundError, RevisionMismatchError
from mem.frontmatter import parse_document
from mem.index_db import get_entity
from mem.service import MemService
from mem.testing import PluginHarness

DECL = ArtifactDecl(id="fulltext", role="full-text", path="_fulltext/att.txt",
                    media_type="text/plain", blocks="_fulltext/att.blocks.jsonl")
BLOCKS = '{"id":"b1","text":"quantum entanglement full text"}\n'


@pytest.fixture
def svc(tmp_path):
    service = MemService(tmp_path / "vault", embedder=None)
    yield service
    service.close()


def _entity(svc):
    r = svc.save(category="problem", title="Attention", body="see the full text\n")
    return r.id, r.revision


def _op_count(svc):
    return svc.ops.execute(
        "SELECT COUNT(*) FROM oplog WHERE op='entity.attach-artifact'").fetchone()[0]


def test_attach_writes_bytes_manifest_and_indexes(svc):
    eid, rev = _entity(svc)
    res = svc.attach_artifact(eid, artifact=DECL, content=b"full text bytes\n",
                              blocks_content=BLOCKS, if_revision=rev)
    assert (svc.vault.root / "_fulltext/att.txt").read_bytes() == b"full text bytes\n"
    # manifest landed in the entity's frontmatter (parse the file off disk)
    doc = parse_document((svc.vault.root / res.path).read_text())
    decls = doc.frontmatter["artifacts"]
    assert len(decls) == 1 and decls[0]["id"] == "fulltext"
    assert decls[0]["path"] == "_fulltext/att.txt"
    # index-derived revision == sha256 of the raw bytes
    got = svc.read_artifact(eid, "fulltext")
    assert got.revision == hashlib.sha256(b"full text bytes\n").hexdigest()
    # the sidecar block is searchable and its locator points at the artifact/block
    hits = svc.search("entanglement")
    assert any(h.locator.artifact_id == "fulltext" and h.locator.block_id == "b1"
               for h in hits)


def test_reattach_same_id_replaces_without_duplicates(svc):
    eid, rev = _entity(svc)
    r1 = svc.attach_artifact(eid, artifact=DECL, content=b"v1\n",
                             blocks_content=BLOCKS, if_revision=rev)
    decl2 = ArtifactDecl(id="fulltext", role="full-text", path="_fulltext/att2.txt",
                         media_type="text/plain")
    r2 = svc.attach_artifact(eid, artifact=decl2, content=b"v2\n", if_revision=r1.revision)
    decls = parse_document((svc.vault.root / r2.path).read_text()).frontmatter["artifacts"]
    assert len(decls) == 1 and decls[0]["path"] == "_fulltext/att2.txt"  # replaced in place
    assert svc.read_artifact(eid, "fulltext").revision == hashlib.sha256(b"v2\n").hexdigest()


def test_containment_escape_rejected_before_any_write(svc):
    eid, rev = _entity(svc)
    bad = ArtifactDecl(id="x", role="r", path="../escape.txt")
    with pytest.raises(MemError):
        svc.attach_artifact(eid, artifact=bad, content=b"nope\n", if_revision=rev)
    assert not (svc.vault.root.parent / "escape.txt").exists()  # no file written
    assert _op_count(svc) == 0  # no op recorded


def test_stale_if_revision_writes_nothing(svc):
    eid, _ = _entity(svc)
    with pytest.raises(RevisionMismatchError):
        svc.attach_artifact(eid, artifact=DECL, content=b"data\n",
                            blocks_content=BLOCKS, if_revision="deadbeef" * 8)
    assert not (svc.vault.root / "_fulltext/att.txt").exists()
    assert not (svc.vault.root / "_fulltext/att.blocks.jsonl").exists()
    assert _op_count(svc) == 0


def test_missing_if_revision_rejected(svc):
    eid, _ = _entity(svc)
    with pytest.raises(MemError):
        svc.attach_artifact(eid, artifact=DECL, content=b"data\n", if_revision=None)


def test_blocks_content_without_declared_blocks_raises(svc):
    eid, rev = _entity(svc)
    decl = ArtifactDecl(id="x", role="r", path="_fulltext/x.txt")  # no blocks declared
    with pytest.raises(MemError):
        svc.attach_artifact(eid, artifact=decl, blocks_content="{}\n", if_revision=rev)


def test_unknown_entity_raises_notfound(svc):
    with pytest.raises(NotFoundError):
        svc.attach_artifact("missing", artifact=DECL, content=b"x\n", if_revision="r")


def test_idempotent_replay(svc):
    eid, rev = _entity(svc)
    r1 = svc.attach_artifact(eid, artifact=DECL, content=b"once\n",
                             blocks_content=BLOCKS, if_revision=rev, idempotency_key="k1")
    r2 = svc.attach_artifact(eid, artifact=DECL, content=b"once\n",
                             blocks_content=BLOCKS, if_revision=rev, idempotency_key="k1")
    assert r1 == r2 and _op_count(svc) == 1  # replayed, not re-run


def test_crash_between_artifact_bytes_and_manifest_leaves_no_partial_state(svc, monkeypatch):
    """Artifact bytes are written BEFORE the entity manifest (spec producers rule); if the
    manifest write then crashes, the bytes stay orphaned-but-harmless, the manifest is
    byte-unchanged, the op is 'failed' (not 'pending'), and the index has no trace of the
    never-declared artifact -- a clean retry afterwards must still succeed."""
    eid, rev = _entity(svc)
    row = get_entity(svc.index, eid)
    manifest_path = svc.vault.root / row.path
    before_bytes = manifest_path.read_bytes()

    def boom(path, text):
        raise RuntimeError("simulated crash writing the manifest")
    monkeypatch.setattr(svc.vault, "atomic_write", boom)

    with pytest.raises(RuntimeError):
        svc.attach_artifact(eid, artifact=DECL, content=b"bytes land\n",
                            blocks_content=BLOCKS, if_revision=rev)

    assert (svc.vault.root / "_fulltext/att.txt").read_bytes() == b"bytes land\n"  # artifact landed
    assert manifest_path.read_bytes() == before_bytes  # entity file untouched
    op = svc.ops.execute(
        "SELECT state FROM oplog WHERE op='entity.attach-artifact'").fetchone()
    assert op["state"] == "failed"  # never left 'pending'
    assert svc.index.execute(
        "SELECT COUNT(*) FROM artifacts WHERE entity_id=? AND artifact_id='fulltext'",
        (eid,)).fetchone()[0] == 0
    assert svc.index.execute(
        "SELECT COUNT(*) FROM blocks WHERE entity_id=? AND artifact_id='fulltext'",
        (eid,)).fetchone()[0] == 0
    with pytest.raises(NotFoundError):
        svc.read_artifact(eid, "fulltext")

    monkeypatch.undo()  # restore the real atomic_write for a subsequent clean attach
    r2 = svc.attach_artifact(eid, artifact=DECL, content=b"bytes land\n",
                             blocks_content=BLOCKS, if_revision=rev)
    assert svc.read_artifact(eid, "fulltext").text == "bytes land\n"
    assert r2.revision != rev


def test_ctx_artifacts_attach_and_read_under_harness(tmp_path):
    plugin = types.SimpleNamespace(name="demo", register=lambda reg: None)
    with PluginHarness(plugin, tmp_path / "vault") as h:
        r = h.service.save(category="problem", title="P", body="b\n")
        h.ctx.artifacts.attach(r.id, artifact=DECL, content=b"hello\n",
                               blocks_content=BLOCKS, if_revision=r.revision)
        got = h.ctx.artifacts.read(r.id, "fulltext")
        assert got.text == "hello\n"
        assert got.revision == hashlib.sha256(b"hello\n").hexdigest()


def test_link_remote_directory_records_metadata_without_copy(svc):
    eid, rev = _entity(svc)
    decl = ArtifactDecl(id="evals", role="evaluation-gallery",
                        uri="ssh://gpu-box/runs/42/images", kind="directory",
                        revision="sha256:manifest")
    result = svc.link_artifact(eid, artifact=decl, if_revision=rev)
    entity = svc.read(result.id)
    assert entity.frontmatter["artifacts"][0]["uri"] == decl.uri
    row = svc.index.execute(
        "SELECT path, revision FROM artifacts WHERE entity_id=? AND artifact_id='evals'",
        (eid,)).fetchone()
    assert (row["path"], row["revision"]) == (decl.uri, "sha256:manifest")


def test_include_image_puts_backend_asset_and_appends_markdown(svc):
    eid, rev = _entity(svc)
    result = svc.include_image(eid, name="plot.png", content=b"PNG", alt="loss curve",
                               if_revision=rev)
    assert "![loss curve](_assets/" in svc.read(eid).body
    assert (svc.vault.root / "problems" / "_assets" / "attention" / "plot.png").read_bytes() == b"PNG"
    assert result.revision == svc.read(eid).revision


def test_put_inline_asset_returns_url_without_editing_body(svc):
    created = svc.save(category="paper", title="Report", body="unchanged")
    asset = svc.put_inline_asset(
        created.id, name="plot.png", content=b"PNG", media_type="image/png")
    assert asset.markdown_url == "_assets/report/plot.png"
    assert svc.read(created.id).body == "unchanged"


def test_artifact_store_blocks_sidecar_is_indexed(svc):
    created = svc.save(category="paper", title="Stored blocks", body="Summary")
    full_ref = f"{created.path}::full-text.md"
    blocks_ref = f"{created.path}::mem.blocks.v1.jsonl"
    full = svc.artifact_store.put(full_ref, b"Extracted text", "text/markdown")
    svc.artifact_store.put(
        blocks_ref,
        b'{"id":"p1","text":"remote sidecar phrase","page":7,'
        b'"section_path":["Results"]}\n',
        "application/x-ndjson",
    )
    svc.attach_artifact(
        created.id,
        artifact=ArtifactDecl(
            id="full-text", role="full-text", uri=f"artifact:{full.ref}",
            revision=full.revision, blocks=f"artifact:{blocks_ref}",
        ),
        if_revision=created.revision,
    )
    [result] = svc.search("remote sidecar phrase")
    assert result.locator.artifact_id == "full-text"
    assert svc.read_block(
        created.id, result.locator.artifact_id, result.locator.block_id).page == 7
