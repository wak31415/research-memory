import logging

import pytest

import mem.service as service_mod
from mem.entity import Relation, entity_from_document
from mem.errors import NotFoundError, RevisionMismatchError
from mem.frontmatter import parse_document
from mem.index_db import get_entity
from mem.ops_db import get_head
from mem.service import MemService
from mem.traversal import traverse


def _throw(msg):  # a fn that raises, to break the derived-index seam mid-commit
    return lambda *a, **k: (_ for _ in ()).throw(RuntimeError(msg))


@pytest.fixture
def svc(tmp_path):
    service = MemService(tmp_path / "vault", embedder=None)
    yield service
    service.close()


def _entity(svc, path):
    return entity_from_document(parse_document((svc.vault.root / path).read_text()))


def test_link_by_slug_writes_id_and_traversal_sees_new_edge(svc):
    a = svc.save(category="paper", title="Source Paper")
    b = svc.save(category="paper", title="Target Paper")
    r = svc.link(a.slug, b.slug, reltype="cites", if_revision=a.revision)
    assert _entity(svc, r.path).relations == [Relation(type="cites", target=b.id)]
    edges = traverse(svc.index, a.id, "out", max_depth=1)
    assert [(e.target, e.type) for e in edges] == [(b.id, "cites")]


def test_duplicate_link_is_content_noop(svc):
    a = svc.save(category="paper", title="Source")
    b = svc.save(category="paper", title="Target")
    r1 = svc.link(a.id, b.id, reltype="cites", if_revision=a.revision)
    snapshot = (svc.vault.root / r1.path).read_bytes()
    ops_n = svc.ops.execute("SELECT COUNT(*) FROM oplog").fetchone()[0]
    r2 = svc.link(a.id, b.id, reltype="cites", if_revision=r1.revision)
    assert r2.revision == r1.revision
    assert (svc.vault.root / r1.path).read_bytes() == snapshot
    assert svc.ops.execute("SELECT COUNT(*) FROM oplog").fetchone()[0] == ops_n
    assert len(_entity(svc, r1.path).relations) == 1


def test_unlink_removes_relation(svc):
    a = svc.save(category="paper", title="Source")
    b = svc.save(category="paper", title="Target")
    r1 = svc.link(a.id, b.id, reltype="cites", if_revision=a.revision)
    r2 = svc.link(a.id, b.id, reltype="cites", remove=True, if_revision=r1.revision)
    assert _entity(svc, r2.path).relations == []


def test_unlink_absent_raises_not_found(svc):
    a = svc.save(category="paper", title="Source")
    b = svc.save(category="paper", title="Target")
    with pytest.raises(NotFoundError):
        svc.link(a.id, b.id, reltype="cites", remove=True, if_revision=a.revision)


def test_stale_revision_on_link_and_forget_writes_nothing(svc):
    a = svc.save(category="paper", title="Source")
    b = svc.save(category="paper", title="Target")
    snapshot = (svc.vault.root / a.path).read_bytes()
    ops_n = svc.ops.execute("SELECT COUNT(*) FROM oplog").fetchone()[0]
    with pytest.raises(RevisionMismatchError):
        svc.link(a.id, b.id, if_revision="deadbeef" * 8)
    with pytest.raises(RevisionMismatchError):
        svc.forget(a.id, if_revision="deadbeef" * 8)
    assert (svc.vault.root / a.path).read_bytes() == snapshot
    assert svc.ops.execute("SELECT COUNT(*) FROM oplog").fetchone()[0] == ops_n


def test_forget_removes_file_head_index_and_unresolves_incoming(svc):
    a = svc.save(category="paper", title="Source")
    b = svc.save(category="paper", title="Target")
    svc.link(b.id, a.id, reltype="cites", if_revision=b.revision)  # incoming edge b -> a
    result = svc.forget(a.id, if_revision=a.revision)
    assert result == {"id": a.id, "slug": a.slug, "deleted": True}
    assert not (svc.vault.root / a.path).exists()
    assert get_head(svc.ops, a.id) is None
    assert get_entity(svc.index, a.id) is None
    row = svc.index.execute("SELECT target FROM relations WHERE source = ?", (b.id,)).fetchone()
    assert row["target"] is None  # incoming relation demoted to unresolved


def test_forgotten_slug_resolvable_for_new_create(svc):
    a = svc.save(category="paper", title="Reusable Slug")
    svc.forget(a.id, if_revision=a.revision)
    new = svc.save(category="paper", title="Reusable Slug")
    assert new.slug == a.slug
    assert new.id != a.id


def test_forget_index_delete_failure_returns_success_and_replays(svc, monkeypatch, caplog):
    a = svc.save(category="paper", title="Gone", body="b\n")
    monkeypatch.setattr(service_mod, "delete_entity", _throw("index delete failed"))
    with caplog.at_level(logging.WARNING):
        r1 = svc.forget(a.id, if_revision=a.revision, idempotency_key="fk")  # index leg fails; forget OK
    assert r1 == {"id": a.id, "slug": a.slug, "deleted": True}  # unlink landed -> success
    assert "sync will heal" in caplog.text  # the swallowed index failure was warned
    op = svc.ops.execute("SELECT * FROM oplog WHERE op='entity.forget'").fetchone()
    assert op["state"] == "applied" and not (svc.vault.root / a.path).exists()  # applied, file gone
    monkeypatch.undo()
    r2 = svc.forget(a.id, if_revision=a.revision, idempotency_key="fk")  # replays, no re-execution
    assert r2 == r1
    assert svc.ops.execute("SELECT COUNT(*) FROM idempotency WHERE op='forget'").fetchone()[0] == 1
    assert svc.ops.execute("SELECT COUNT(*) FROM oplog WHERE op='entity.forget'").fetchone()[0] == 1
    svc.sync()  # next sync reconciles the still-indexed-but-deleted row -> consistent
    assert get_entity(svc.index, a.id) is None
