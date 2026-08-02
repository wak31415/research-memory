import json

import pytest

from mem.errors import NotFoundError
from mem.revision import compute_revision
from mem.service import MemService
from mem.traversal import traverse


@pytest.fixture
def svc(tmp_path):
    service = MemService(tmp_path / "vault", embedder=None)
    yield service
    service.close()


@pytest.fixture
def listed(svc):
    """Three entities spanning category/project/status/created, newest last."""
    for rel, id, cat, day, project, status in [  # (rel, id, cat, created-day, project, status)
            ("papers/l1.md", "01L1", "paper", "2026-01-01", None, None),
            ("bugs/l2.md", "01L2", "bug", "2026-02-01", "proj", "open"),
            ("bugs/l3.md", "01L3", "bug", "2026-03-01", "other", "fixed")]:
        fields = {"id": id, "category": cat, "title": id, "created": f"{day}T00:00:00Z",
                 "updated": f"{day}T00:00:00Z", "project": project, "status": status}
        fm = "\n".join(f"{k}: {v}" for k, v in fields.items() if v is not None)
        svc.vault.atomic_write(svc.vault.root / rel, f"---\n{fm}\n---\nbody\n")
    svc.sync()
    return svc


def test_read_reflects_live_file_and_unknown_id_404s(svc):
    c = svc.save(category="paper", title="Orig Title", body="Orig\n")
    path = svc.vault.root / c.path
    text = (f"---\nid: {c.id}\ncategory: paper\ntitle: New Title\n"
            "created: 2026-07-22T10:00:00Z\nupdated: 2026-07-22T10:00:00Z\n"
            "zotero:\n  key: ABCD1234\n---\nNew body\n")
    path.write_text(text)  # external edit, never synced -- read must still reflect it
    result = svc.read(c.slug)  # id-then-slug resolution
    assert result.revision == compute_revision(text)
    assert (result.title, result.body) == ("New Title", "New body\n")
    assert result.frontmatter["zotero"]["key"] == "ABCD1234"  # unknown field survives
    assert result.links is None
    with pytest.raises(NotFoundError):
        svc.read("01NONEXISTENT")


def test_read_with_links_returns_edges(svc):
    a = svc.save(category="paper", title="Source")
    b = svc.save(category="paper", title="Target")
    svc.link(a.id, b.id, reltype="cites", if_revision=a.revision)
    result = svc.read(a.id, with_links=True)
    assert result.links == traverse(svc.index, a.id, "both", None, 1)
    assert [(e.target, e.type) for e in result.links] == [(b.id, "cites")]


def test_relations_passthrough_resolves_id_then_slug_and_traverses(svc):
    a = svc.save(category="paper", title="Source")
    b = svc.save(category="paper", title="Target")
    svc.link(a.id, b.id, reltype="cites", if_revision=a.revision)
    assert svc.relations(a.slug) == traverse(svc.index, a.id, "both", None, 1)
    assert [(e.target, e.type) for e in svc.relations(a.id, rel="cites")] == [(b.id, "cites")]
    with pytest.raises(NotFoundError):
        svc.relations("01NONEXISTENT")


def test_list_filters_order_and_limit(listed):
    assert {r.id for r in listed.list(category="bug")} == {"01L2", "01L3"}
    assert {r.id for r in listed.list(project="proj")} == {"01L1", "01L2"}  # +NULL, -other
    assert {r.id for r in listed.list(all_projects=True)} == {"01L1", "01L2", "01L3"}
    assert {r.id for r in listed.list(status="fixed")} == {"01L3"}
    assert [r.id for r in listed.list()] == ["01L3", "01L2", "01L1"]  # updated desc
    assert [r.id for r in listed.list(limit=2)] == ["01L3", "01L2"]


def test_search_logs_query_legs_and_returned_ids_keyword_only(svc):
    svc.save(category="paper", title="Gradient Descent", body="gradient descent optimization\n")
    results = svc.search("gradient")
    assert results and results[0].entity_id  # keyword-only path works (fixture has no embedder)
    assert svc.ops.execute("SELECT COUNT(*) FROM search_log").fetchone()[0] == 1  # logged once
    row = svc.ops.execute("SELECT query, detail FROM search_log").fetchone()
    detail = json.loads(row["detail"])
    assert row["query"] == "gradient" and detail["vector"] == 0  # no embedder configured
    assert detail["returned"] == [r.entity_id for r in results]


def test_status_counts_are_sane(svc):
    svc.save(category="paper", title="P1", body="hello world\n")
    svc.save(category="paper", title="P2", body="second body text\n")
    st = svc.status()
    assert (st["vault_root"], st["entities"], st["embedder"]) == (str(svc.vault.root), 2, None)
    assert st["blocks"] >= 2 and st["vectors"] == 0 and st["pending_ops"] == 0
