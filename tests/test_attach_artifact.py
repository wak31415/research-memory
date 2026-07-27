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
                            blocks_content=BLOCKS, if_revision="deadbeef")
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


def test_ctx_artifacts_attach_and_read_under_harness(tmp_path):
    plugin = types.SimpleNamespace(name="demo", register=lambda reg: None)
    with PluginHarness(plugin, tmp_path / "vault") as h:
        r = h.service.save(category="problem", title="P", body="b\n")
        h.ctx.artifacts.attach(r.id, artifact=DECL, content=b"hello\n",
                               blocks_content=BLOCKS, if_revision=r.revision)
        got = h.ctx.artifacts.read(r.id, "fulltext")
        assert got.text == "hello\n"
        assert got.revision == hashlib.sha256(b"hello\n").hexdigest()
