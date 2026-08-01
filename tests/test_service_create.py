from datetime import UTC, datetime

import pytest

from mem.entity import entity_from_document
from mem.errors import MemError, NotFoundError
from mem.frontmatter import parse_document
from mem.index_db import get_entity
from mem.ops_db import get_head
from mem.revision import compute_revision
from mem.service import MemService, SaveResult


@pytest.fixture
def svc(tmp_path):
    service = MemService(tmp_path / "vault", embedder=None)
    yield service
    service.close()


def test_create_writes_file_and_revision_is_consistent(svc):
    r = svc.save(category="paper", title="Attention Is All You Need", body="Body text\n",
                 project="thesis", tags=["nlp", "transformers"], actor="agent:claude")
    assert isinstance(r, SaveResult) and r.created is True
    text = (svc.vault.root / r.path).read_text()
    ent = entity_from_document(parse_document(text))
    assert ent.id == r.id and ent.title == "Attention Is All You Need"
    assert ent.category == "paper" and ent.project == "thesis"
    assert ent.tags == ["nlp", "transformers"] and ent.body == "Body text\n"
    assert ent.provenance.writer == "agent:claude" and ent.created == ent.updated
    assert r.revision == compute_revision(text)  # result == file == head == index
    assert get_head(svc.ops, r.id)["revision"] == get_entity(svc.index, r.id).revision == r.revision


def test_unknown_category_error_is_did_you_mean(svc):
    with pytest.raises(MemError) as exc:
        svc.save(category="problm", title="X")
    assert "Unknown category 'problm'" in str(exc.value)
    assert "Did you mean 'problem'?" in str(exc.value)


def test_title_is_required(svc):
    with pytest.raises(MemError, match="title is required"):
        svc.save(category="paper")


def test_status_validation_both_ways(svc):
    r = svc.save(category="problem", title="P", status="open")
    assert get_entity(svc.index, r.id).status == "open"
    with pytest.raises(MemError) as bad:  # invalid value names the allowed set
        svc.save(category="problem", title="P2", status="bogus")
    assert "open" in str(bad.value) and "resolved" in str(bad.value)
    with pytest.raises(MemError):  # status on a trait-less category
        svc.save(category="paper", title="P3", status="open")


def test_link_by_slug_resolves_to_id_in_frontmatter(svc):
    target = svc.save(category="paper", title="Target Paper")
    r = svc.save(category="problem", title="Uses it", links=[(target.slug, "based-on")])
    ent = entity_from_document(parse_document((svc.vault.root / r.path).read_text()))
    assert ent.relations[0].type == "based-on"
    assert ent.relations[0].target == target.id


def test_unknown_link_target_writes_nothing(svc):
    with pytest.raises(NotFoundError):
        svc.save(category="paper", title="Dangling", links=[("nope", "references")])
    assert list(svc.vault.root.rglob("*.md")) == []  # no file
    assert svc.ops.execute("SELECT COUNT(*) FROM oplog").fetchone()[0] == 0  # op absent
    assert svc.index.execute("SELECT COUNT(*) FROM entities").fetchone()[0] == 0  # no index row


def test_slug_collision_gets_id_suffix(svc):
    a = svc.save(category="paper", title="Same Title")
    b = svc.save(category="paper", title="Same Title")
    assert a.slug == "same-title"
    assert b.slug.startswith("same-title-") and b.slug.endswith(b.id[-6:].lower())


def test_dated_category_filename_has_date_prefix(svc):
    r = svc.save(category="experiment", title="Castle Run")
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    assert r.path == f"experiments/{today}-castle-run.md"
    assert r.slug == "castle-run"  # slug itself carries no date prefix
    assert get_entity(svc.index, "castle-run").id == r.id  # index slug is date-stripped


def test_workspace_defaults_projects_and_typed_experiment_fields(svc):
    r = svc.save(
        category="experiment", title="Sweep", projects=["castle", "scaling"],
        outcome="promising", estimated_gpu_hours=12.5, estimated_impact="high",
    )
    ent = entity_from_document(parse_document((svc.vault.root / r.path).read_text()))
    assert ent.status == "open" and ent.projects == ["castle", "scaling"]
    assert (ent.outcome, ent.estimated_gpu_hours, ent.estimated_impact) == (
        "promising", 12.5, "high")
    assert get_entity(svc.index, r.id).projects == ["castle", "scaling"]


def test_project_keys_are_project_only_and_unique(svc):
    first = svc.save(category="project", title="Castle", project_key="castle")
    assert entity_from_document(
        parse_document((svc.vault.root / first.path).read_text())).status == "active"
    with pytest.raises(MemError, match="project_key"):
        svc.save(category="paper", title="No", project_key="no")
    with pytest.raises(MemError, match="already exists"):
        svc.save(category="project", title="Duplicate", project_key="castle")


@pytest.mark.parametrize("kwargs", [
    {"outcome": "unknown"},
    {"estimated_gpu_hours": -0.1},
    {"estimated_gpu_hours": float("inf")},
    {"estimated_impact": "huge"},
])
def test_invalid_experiment_fields_write_nothing(svc, kwargs):
    with pytest.raises((MemError, ValueError)):
        svc.save(category="experiment", title="Bad", **kwargs)
    assert svc.index.execute("SELECT COUNT(*) FROM entities").fetchone()[0] == 0
