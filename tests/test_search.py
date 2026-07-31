from datetime import UTC, datetime, timedelta

import pytest

from mem.embed.fake import FakeEmbedder
from mem.errors import MemError
from mem.index_db import get_entity
from mem.search import SearchFilters, parse_since, search
from mem.sync import sync_vault

NOW = datetime(2026, 7, 21, tzinfo=UTC)


@pytest.fixture
def corpus(vault, index_conn):
    """Six entities across categories/projects/tags/status/dates + one relation."""
    def we(rel, *, id, cat, title, body, created, project=None, status=None, tags=(), rels=()):
        fm = [f"id: {id}", f"category: {cat}", f"title: {title}",
              f"created: {created}", f"updated: {created}"]
        for k, v in (("project", project), ("status", status)):
            if v:
                fm.append(f"{k}: {v}")
        if tags:
            fm.append(f"tags: [{', '.join(tags)}]")
        if rels:
            fm.append("relations:\n" + "\n".join(f"- {{type: {t}, target: {g}}}" for t, g in rels))
        vault.atomic_write(vault.root / rel, "---\n" + "\n".join(fm) + "\n---\n" + body)

    we("papers/grad.md", id="01P1", cat="paper", title="Gradient", tags=("ml", "opt"),
       body="widget gradient descent optimization\n", created="2026-01-01T00:00:00Z")
    we("papers/attn.md", id="01P2", cat="paper", title="Attention", project="castle",
       tags=("ml", "nlp"), rels=(("references", "01P1"),),
       body="widget attention transformer\n", created="2026-06-01T00:00:00Z")
    we("bugs/nan.md", id="01B1", cat="bug", title="NaN", project="castle", status="open",
       tags=("ml",), body="widget nan loss explodes\n", created="2026-07-01T00:00:00Z")
    we("bugs/ci.md", id="01B2", cat="bug", title="CI", project="castledata", status="fixed",
       tags=("infra",), body="widget flaky ci pipeline\n", created="2026-07-10T00:00:00Z")
    we("experiments/2026-07-20-sa.md", id="01X1", cat="experiment", title="SweepA",
       project="castle", tags=("sweep",), body="widget xylophone sweep\n",
       created="2026-07-20T00:00:00Z")
    we("experiments/2026-04-20-sb.md", id="01X2", cat="experiment", title="SweepB",
       project="castle", tags=("sweep",), body="widget xylophone sweep\n",
       created="2026-04-20T00:00:00Z")
    sync_vault(vault, index_conn, embedder=FakeEmbedder())
    return index_conn


def test_keyword_only_search_and_locator(corpus):
    res = search(corpus, "gradient")  # distinctive term -> only 01P1, keyword leg only
    assert [r.entity_id for r in res] == ["01P1"]
    loc = res[0].locator
    rev = get_entity(corpus, "01P1").revision
    assert loc.artifact_id == "body" and loc.artifact_revision == loc.blocks_revision == rev
    assert loc.entity_id == "01P1" and loc.block_id  # block_id is real (row-sourced)


def test_hybrid_fuses_semantic_plant_and_logs(corpus):
    b = corpus.execute("SELECT context, text FROM blocks WHERE entity_id='01P1'").fetchone()
    log = []
    res = search(corpus, f'{b["context"]}\n{b["text"]}', embedder=FakeEmbedder(), log_fn=log.append)
    assert res[0].entity_id == "01P1"  # vector-exact plant tops the fusion
    p = log[0]
    assert p["query"] and p["keyword"] >= 1 and p["vector"] >= 1
    assert p["returned"] == [r.entity_id for r in res] and isinstance(p["fused"], list)


@pytest.mark.parametrize("kw,expected", [
    ({"categories": ["bug"]}, {"01B1", "01B2"}),
    ({"categories": ["paper", "experiment"]}, {"01P1", "01P2", "01X1", "01X2"}),
    ({"tags": ["ml", "nlp"]}, {"01P2"}),                                   # AND semantics
    ({"tags": ["ml"]}, {"01P1", "01P2", "01B1"}),
    ({"project": "castle"}, {"01P1", "01P2", "01B1", "01X1", "01X2"}),     # +project-less, exact
    ({"all_projects": True}, {"01P1", "01P2", "01B1", "01B2", "01X1", "01X2"}),
    ({"project": "castledata"}, {"01P1", "01B2"}),                         # explicit, exact +null
    ({"status": "open"}, {"01B1"}),
    ({"since": "2w"}, {"01B2", "01X1"}),                                   # created >= 2026-07-07
    ({"linked_to": "01P1"}, {"01P2"}),                                     # X is edge target
    ({"linked_to": "01P2"}, {"01P1"}),                                     # X is edge source
    ({"linked_to": "01P1", "rel": "references"}, {"01P2"}),                # with rel type
])
def test_filters_narrow_result_set(corpus, kw, expected):
    res = search(corpus, "widget", filters=SearchFilters(**kw), now=NOW)
    assert {r.entity_id for r in res} == expected


def test_project_filter_matches_any_membership_and_keeps_projectless(corpus):
    corpus.execute(
        "UPDATE entities SET projects = ? WHERE id = ?",
        ('["castle", "scaling"]', "01P2"),
    )
    corpus.commit()
    got = search(corpus, "widget", SearchFilters(project="scaling"), now=NOW)
    assert {r.entity_id for r in got} == {"01P1", "01P2"}


class Fake16(FakeEmbedder):  # dims-16 embedder queried against a corpus embedded at dims 8
    model_id = "fake:v16"
    dims = 16
    def embed(self, texts):
        return [[0.5] * 16 for _ in texts]


def test_vector_leg_failure_degrades_to_keyword_only(corpus):
    log = []
    res = search(corpus, "gradient", embedder=Fake16(), log_fn=log.append)  # dims mismatch on vec leg
    assert [r.entity_id for r in res] == ["01P1"]      # keyword results survive; no raise propagates
    assert log[0]["vector"] == 0 and "vector_leg_error" in log[0]  # degradation noted in the log


def test_recency_newer_dated_outranks_older(corpus):
    res = search(corpus, "xylophone", now=NOW, dated_categories=frozenset({"experiment"}))
    ids = [r.entity_id for r in res]
    assert set(ids) == {"01X1", "01X2"} and ids[0] == "01X1"  # newer created wins on the tie


@pytest.mark.parametrize("val,expected", [
    ("3d", datetime(2026, 7, 18, tzinfo=UTC)),
    ("2w", datetime(2026, 7, 7, tzinfo=UTC)),
    ("6m", NOW - timedelta(days=180)),
    ("1y", NOW - timedelta(days=365)),
    ("2026-03-15", datetime(2026, 3, 15, tzinfo=UTC)),
    ("", MemError), ("abc", MemError), ("5x", MemError), ("2weeks", MemError),
])
def test_parse_since(val, expected):
    if expected is MemError:
        with pytest.raises(MemError):
            parse_since(val, NOW)
    else:
        assert parse_since(val, NOW) == expected
