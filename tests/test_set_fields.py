"""Namespaced frontmatter writes (WP-G Task 54): MemService.save ``set_fields`` --
validation before any write, application on create/replace, table deletion, append
rejection, revision requirement, and set_fields in the idempotency request hash."""
import pytest

from mem.errors import IdempotencyConflictError, MemError
from mem.frontmatter import parse_document
from mem.revision import compute_revision
from mem.service import MemService


@pytest.fixture
def svc(tmp_path):
    service = MemService(tmp_path / "vault", embedder=None)
    yield service
    service.close()


def _fm(svc, path):
    return parse_document((svc.vault.root / path).read_text()).frontmatter


def test_create_lands_namespaced_block(svc):
    r = svc.save(category="paper", title="Z",
                 set_fields={"zotero": {"key": "ABCD1234", "collections": ["inbox"]}})
    assert r.created is True
    fm = _fm(svc, r.path)  # parse the FILE back
    assert fm["zotero"]["key"] == "ABCD1234" and list(fm["zotero"]["collections"]) == ["inbox"]


def test_replace_updates_only_named_table_bytes_preserved(svc):
    c = svc.save(category="paper", title="P", body="Orig\n")
    path = svc.vault.root / c.path
    text = (f"---\nid: {c.id}\ncategory: paper\ntitle: P\n"
            "created: 2026-07-22T10:00:00Z\nupdated: 2026-07-22T10:00:00Z\n"
            "# keep this note\ncustom: value\nzotero:\n  key: OLD\n---\nOrig\n")
    path.write_text(text)
    r = svc.save(id=c.id, if_revision=compute_revision(text),
                 set_fields={"zotero": {"key": "NEW"}})
    after = path.read_text()
    assert "# keep this note" in after and "custom: value" in after  # untouched bytes survive
    fm = parse_document(after).frontmatter
    assert dict(fm["zotero"]) == {"key": "NEW"} and fm["custom"] == "value"  # only zotero changed
    assert r.revision == compute_revision(after) and r.created is False


def test_none_deletes_the_table(svc):
    c = svc.save(category="paper", title="P", body="b\n")
    path = svc.vault.root / c.path
    text = (f"---\nid: {c.id}\ncategory: paper\ntitle: P\n"
            "created: 2026-07-22T10:00:00Z\nupdated: 2026-07-22T10:00:00Z\n"
            "keep: me\nzotero:\n  key: OLD\n---\nb\n")
    path.write_text(text)
    svc.save(id=c.id, if_revision=compute_revision(text), set_fields={"zotero": None})
    fm = parse_document(path.read_text()).frontmatter
    assert "zotero" not in fm and fm["keep"] == "me"  # table gone, sibling kept


def test_collision_and_bad_slug_rejected_before_any_write(svc):
    for bad in ({"title": {"x": 1}}, {"body": {}}, {"Bad Key": {}}, {"": {}}):
        with pytest.raises(MemError):
            svc.save(category="paper", title="X", set_fields=bad)
    assert list(svc.vault.root.rglob("*.md")) == []  # nothing written


def test_non_serializable_value_rejected_before_any_write(svc):
    with pytest.raises(MemError):
        svc.save(category="paper", title="X", set_fields={"zotero": {"k": object()}})
    assert list(svc.vault.root.rglob("*.md")) == []


def test_append_with_set_fields_rejected(svc):
    c = svc.save(category="paper", title="P", body="b\n")
    with pytest.raises(MemError):
        svc.save(id=c.id, append=True, body="x\n", set_fields={"zotero": {"key": "X"}})


def test_replace_with_set_fields_requires_if_revision(svc):
    c = svc.save(category="paper", title="P", body="b\n")
    with pytest.raises(MemError, match="if-revision is required"):
        svc.save(id=c.id, set_fields={"zotero": {"key": "X"}})


def test_idempotency_hash_includes_set_fields(svc):
    kw = dict(category="paper", title="X", body="b", idempotency_key="fk")
    r1 = svc.save(**kw, set_fields={"zotero": {"key": "A"}})
    r2 = svc.save(**kw, set_fields={"zotero": {"key": "A"}})  # same request -> replay
    assert r2 == r1 and len(list(svc.vault.root.rglob("*.md"))) == 1
    with pytest.raises(IdempotencyConflictError):  # same key, different fields -> conflict
        svc.save(**kw, set_fields={"zotero": {"key": "B"}})
