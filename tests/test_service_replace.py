import pytest

from mem.entity import entity_from_document
from mem.errors import MemError, NotFoundError, RevisionMismatchError
from mem.frontmatter import parse_document
from mem.index_db import get_entity
from mem.ops_db import get_head
from mem.revision import compute_revision
from mem.service import MemService


@pytest.fixture
def svc(tmp_path):
    service = MemService(tmp_path / "vault", embedder=None)
    yield service
    service.close()


def _entity(svc, path):
    return entity_from_document(parse_document((svc.vault.root / path).read_text()))


def _block(t):  # the comment + unknown zotero mapping, up to the closing fence
    i = t.index("# imported")
    return t[i:t.index("\n---\n", i)]


def test_replace_preserves_unknown_block_and_advances_everywhere(svc):
    c = svc.save(category="paper", title="Zotero Paper", body="Orig\n")
    path = svc.vault.root / c.path
    text = (f"---\nid: {c.id}\ncategory: paper\ntitle: Old Title\n"
            "created: 2026-07-22T10:00:00Z\nupdated: 2026-07-22T10:00:00Z\n"
            "# imported from zotero\nzotero:\n  key: ABCD1234\n  collections:\n"
            "  - inbox\n  - to-read\n---\nOrig\n")
    path.write_text(text)
    r = svc.save(id=c.id, if_revision=compute_revision(text), title="New Title", body="New\n")
    after = path.read_text()
    assert r.created is False and (r.id, r.slug, r.path) == (c.id, c.slug, c.path)
    assert _block(after) == _block(text)  # comment + zotero map byte-identical
    assert "created: 2026-07-22T10:00:00Z" in after  # created preserved
    ent = entity_from_document(parse_document(after))
    assert (ent.title, ent.body) == ("New Title", "New\n")
    assert ent.extra["zotero"]["key"] == "ABCD1234"  # unknown field survives
    assert r.revision == compute_revision(after) == get_head(svc.ops, c.id)["revision"]
    assert r.revision == get_entity(svc.index, c.id).revision and r.revision != c.revision


def test_stale_revision_raises_and_leaves_everything_untouched(svc):
    c = svc.save(category="paper", title="Immutable", body="A\n")
    path = svc.vault.root / c.path
    snapshot = path.read_bytes()
    head, idx = get_head(svc.ops, c.id)["revision"], get_entity(svc.index, c.id).revision
    ops_n = svc.ops.execute("SELECT COUNT(*) FROM oplog").fetchone()[0]
    with pytest.raises(RevisionMismatchError):
        svc.save(id=c.id, if_revision="deadbeef" * 8, body="B\n")
    assert path.read_bytes() == snapshot  # file bytes untouched
    assert get_head(svc.ops, c.id)["revision"] == head
    assert get_entity(svc.index, c.id).revision == idx
    assert svc.ops.execute("SELECT COUNT(*) FROM oplog").fetchone()[0] == ops_n  # no op


def test_replace_without_if_revision_errors(svc):
    c = svc.save(category="paper", title="Needs Rev", body="x\n")
    with pytest.raises(MemError, match="if-revision is required"):
        svc.save(id=c.id, body="y\n")


def test_append_twice_concatenates_exactly(svc):
    c = svc.save(category="paper", title="Log", body="line1\n", tags=["t"])
    r1 = svc.save(id=c.id, append=True, body="line2\n", actor="agent:a")
    r2 = svc.save(id=c.id, append=True, body="line3\n")
    ent = _entity(svc, r2.path)
    assert ent.body == "line1\nline2\nline3\n"  # exact, no blank-line churn
    assert (ent.title, ent.tags) == ("Log", ["t"])  # metadata untouched
    assert r1.created is False and r1.revision not in (c.revision, r2.revision)
    assert get_entity(svc.index, c.id).revision == r2.revision == get_head(svc.ops, c.id)["revision"]


def test_append_missing_id_raises_not_found(svc):
    with pytest.raises(NotFoundError):
        svc.save(id="01NONEXISTENT", append=True, body="x\n")


def test_append_rejects_metadata_and_revision(svc):
    c = svc.save(category="paper", title="P", body="b\n")
    with pytest.raises(MemError):
        svc.save(id=c.id, append=True, title="New", body="x\n")
    with pytest.raises(MemError):
        svc.save(id=c.id, append=True, if_revision=c.revision, body="x\n")


def test_partial_metadata_update_keeps_unpassed_fields(svc):
    c = svc.save(category="problem", title="Orig", body="b\n", tags=["keep"], status="open")
    r = svc.save(id=c.id, if_revision=c.revision, title="Renamed", body="b\n")
    ent = _entity(svc, r.path)
    assert ent.title == "Renamed"  # changed
    assert ent.tags == ["keep"] and ent.status == "open"  # kept


def test_replace_rejects_category_change(svc):
    c = svc.save(category="paper", title="Paper", body="b\n")
    snapshot = (svc.vault.root / c.path).read_bytes()
    with pytest.raises(MemError, match="category"):
        svc.save(id=c.id, if_revision=c.revision, category="problem", body="b\n")
    assert (svc.vault.root / c.path).read_bytes() == snapshot  # nothing written


def test_provenance_preserved_across_actor_change(svc):
    c = svc.save(category="paper", title="P", body="b\n", actor="user")
    r = svc.save(id=c.id, if_revision=c.revision, body="b2\n", actor="agent:claude")
    assert _entity(svc, r.path).provenance.writer == "user"  # never reset
    actor = svc.ops.execute("SELECT actor FROM oplog WHERE op='entity.replace'").fetchone()[0]
    assert actor == "agent:claude"  # op recorded under the acting actor


def test_links_rejected_on_replace_and_append(svc):  # I1: links are create-only
    c = svc.save(category="paper", title="P", body="b\n")
    t = svc.save(category="paper", title="T")
    with pytest.raises(MemError, match="links are only accepted on create"):
        svc.save(id=c.id, if_revision=c.revision, body="b2\n", links=[(t.id, "cites")])
    with pytest.raises(MemError, match="links are only accepted on create"):
        svc.save(id=c.id, append=True, body="x\n", links=[(t.id, "cites")])


def test_update_rewrites_legacy_project_and_supports_explicit_clears(svc):
    c = svc.save(
        category="experiment", title="Sweep", project="castle",
        outcome="negative", estimated_gpu_hours=4, estimated_impact="low",
    )
    path = svc.vault.root / c.path
    text = path.read_text().replace("projects: [castle]", "project: castle")
    path.write_text(text)
    r = svc.save(
        id=c.id, if_revision=compute_revision(text), projects=[],
        outcome=None, estimated_gpu_hours=None, estimated_impact=None,
    )
    after = path.read_text()
    ent = _entity(svc, r.path)
    assert ent.projects == [] and ent.project is None
    assert (ent.outcome, ent.estimated_gpu_hours, ent.estimated_impact) == (None, None, None)
    assert "\nproject:" not in after and "\nprojects:" not in after


def test_project_key_is_immutable(svc):
    c = svc.save(category="project", title="Castle", project_key="castle")
    with pytest.raises(MemError, match="immutable"):
        svc.save(id=c.id, if_revision=c.revision, project_key="other")
