import pytest

from mem.entity import Relation, entity_from_document
from mem.errors import NotFoundError, RevisionMismatchError
from mem.frontmatter import parse_document
from mem.index_db import get_entity
from mem.ops_db import get_head
from mem.service import MemService
from mem.traversal import traverse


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
