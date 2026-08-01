import pytest

from mem.editing import apply_patch
from mem.entity import entity_from_document
from mem.errors import EditMatchError, MemError, RevisionMismatchError
from mem.frontmatter import parse_document
from mem.index_db import get_entity
from mem.ops_db import get_head
from mem.revision import compute_revision
from mem.service import MemService

# Canonical Anthropic wording, verbatim from research doc §1b (lines 78-79).
NOT_FOUND = "No replacement was performed, old_str `{old}` did not appear verbatim in {path}."
MULTIPLE = ("No replacement was performed. Multiple occurrences of old_str `{old}` "
            "in lines: {lines}. Please ensure it is unique")


def test_unique_match_replaces_and_returns_lf_body():
    assert apply_patch("one\ntwo\nthree\n", "two", "TWO") == "one\nTWO\nthree\n"


def test_zero_match_raises_exact_canonical_string():
    with pytest.raises(EditMatchError) as e:
        apply_patch("hello\nworld\n", "xyz", "Q")
    assert str(e.value) == NOT_FOUND.format(old="xyz", path="body")


def test_multiple_match_raises_exact_canonical_string_with_line_numbers():
    with pytest.raises(EditMatchError) as e:
        apply_patch("foo\nbar\nfoo\nbaz\nfoo\n", "foo", "X")
    assert str(e.value) == MULTIPLE.format(old="foo", lines="1, 3, 5")


def test_crlf_old_string_matches_lf_body():
    assert apply_patch("one\ntwo\nthree\n", "one\r\ntwo", "1\n2") == "1\n2\nthree\n"


def test_empty_old_string_rejected():
    with pytest.raises(MemError, match="empty"):
        apply_patch("body\n", "", "x")


@pytest.fixture
def svc(tmp_path):
    service = MemService(tmp_path / "vault", embedder=None)
    yield service
    service.close()


def _entity(svc, path):
    return entity_from_document(parse_document((svc.vault.root / path).read_text()))


def _block(t):  # unknown-frontmatter comment + zotero map, up to closing fence
    i = t.index("# imported")
    return t[i:t.index("\n---\n", i)]


def test_edit_advances_everywhere_and_preserves_unknown_frontmatter(svc):
    c = svc.save(category="paper", title="Zotero Paper", body="Orig\n")
    path = svc.vault.root / c.path
    text = (f"---\nid: {c.id}\ncategory: paper\ntitle: Old Title\n"
            "created: 2026-07-22T10:00:00Z\nupdated: 2026-07-22T10:00:00Z\n"
            "# imported from zotero\nzotero:\n  key: ABCD1234\n---\n"
            "alpha line\nbeta line\n")
    path.write_text(text)
    rev = compute_revision(text)
    r = svc.edit(c.id, "beta line", "GAMMA line", if_revision=rev)
    after = path.read_text()
    assert _entity(svc, c.path).body == "alpha line\nGAMMA line\n"
    assert _block(after) == _block(text)  # unknown zotero map byte-identical
    assert "created: 2026-07-22T10:00:00Z" in after
    assert r.revision == compute_revision(after) == get_head(svc.ops, c.id)["revision"]
    assert r.revision == get_entity(svc.index, c.id).revision and r.revision != rev
    op = svc.ops.execute("SELECT op FROM oplog ORDER BY id DESC").fetchone()[0]
    assert op == "entity.edit"


def test_edit_patches_body_only_never_frontmatter(svc):
    c = svc.save(category="paper", title="Find TARGET here", body="anchor TARGET end\n")
    r = svc.edit(c.id, "TARGET", "DONE", if_revision=c.revision)
    ent = _entity(svc, r.path)
    assert ent.body == "anchor DONE end\n"
    assert ent.title == "Find TARGET here"  # frontmatter value untouched


def test_stale_revision_raises_before_matching(svc):
    c = svc.save(category="paper", title="P", body="content\n")
    snapshot = (svc.vault.root / c.path).read_bytes()
    ops_n = svc.ops.execute("SELECT COUNT(*) FROM oplog").fetchone()[0]
    with pytest.raises(RevisionMismatchError):  # not EditMatchError, though "zzz" is absent
        svc.edit(c.id, "zzz", "y", if_revision="deadbeef" * 8)
    assert (svc.vault.root / c.path).read_bytes() == snapshot
    assert svc.ops.execute("SELECT COUNT(*) FROM oplog").fetchone()[0] == ops_n


def test_edit_requires_if_revision(svc):
    c = svc.save(category="paper", title="P", body="x\n")
    with pytest.raises(MemError, match="if-revision"):
        svc.edit(c.id, "x", "y", if_revision=None)


def test_edit_zero_match_reports_entity_path(svc):
    c = svc.save(category="paper", title="P", body="present\n")
    with pytest.raises(EditMatchError) as e:
        svc.edit(c.id, "absent", "y", if_revision=c.revision)
    assert str(e.value) == NOT_FOUND.format(old="absent", path=c.path)
