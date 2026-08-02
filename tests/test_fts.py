import pytest

from mem.blocks import replace_body_blocks
from mem.fts import KeywordHit, fts_replace, search_keyword
from mem.index_db import EntityRow, delete_entity, upsert_entity, wipe_index
from mem.sync import sync_vault

E1 = EntityRow(id="01A", category="paper", slug="grad", path="a.md", title="Gradient Paper",
               created="2026-07-01T00:00:00Z", updated="2026-07-01T00:00:00Z", revision="r1", mtime=1.0)
E2 = EntityRow(id="01B", category="paper", slug="attn", path="b.md", title="Attention Paper",
               created="2026-07-01T00:00:00Z", updated="2026-07-01T00:00:00Z", revision="r1", mtime=1.0)
E3 = EntityRow(id="01C", category="note", slug="vec", path="c.md", title="Vector Search Notes",
               created="2026-07-01T00:00:00Z", updated="2026-07-01T00:00:00Z", revision="r1", mtime=1.0)


def seed(conn):
    for row in (E1, E2, E3):
        upsert_entity(conn, row)
    replace_body_blocks(conn, E1, "# Alpha\n\ngradient descent optimizes the loss surface\n")
    replace_body_blocks(conn, E2, "# Beta\n\ntransformers use attention mechanisms widely\n")
    replace_body_blocks(conn, E3, "# Gamma\n\nunrelated text about cooking pasta\n")


@pytest.mark.parametrize("query,entity_id,block_id", [
    ("gradient", "01A", "alpha-0"),              # exact term
    ("Vector", "01C", "gamma-0"),                 # context-only term (entity title, not body text)
    ("attention mechanisms", "01B", "beta-0"),    # multi-word
])
def test_search_ranks_the_right_block_first(index_conn, query, entity_id, block_id):
    seed(index_conn)
    hits = search_keyword(index_conn, query, limit=1)
    assert hits[0].entity_id == entity_id and hits[0].block_id == block_id and hits[0].rank == 1
    assert isinstance(hits[0], KeywordHit)


@pytest.mark.parametrize("query", ['nan (loss) AND -lr:', "", "   "])
def test_metacharacters_and_blank_queries_do_not_raise(index_conn, query):
    seed(index_conn)
    assert search_keyword(index_conn, query) == []


def test_block_replacement_keeps_fts_in_step(index_conn):
    seed(index_conn)  # query terms below avoid "Gradient Paper" (E1's own title/context)
    replace_body_blocks(index_conn, E1, "# Alpha\n\neigenvalue decomposition method\n")
    index_conn.commit()
    assert search_keyword(index_conn, "eigenvalue")[0].entity_id == "01A"
    replace_body_blocks(index_conn, E1, "# Alpha\n\nnothing about optimization here\n")
    index_conn.commit()
    assert search_keyword(index_conn, "eigenvalue") == []  # old text no longer matches
    assert search_keyword(index_conn, "optimization")[0].entity_id == "01A"  # new text does


def test_delete_entity_removes_its_fts_rows(index_conn):
    seed(index_conn)
    delete_entity(index_conn, "01A")
    assert search_keyword(index_conn, "gradient") == []
    assert search_keyword(index_conn, "attention")[0].entity_id == "01B"  # others untouched


def test_fts_replace_indexes_current_blocks_for_entity_artifact(index_conn):
    upsert_entity(index_conn, E1)  # exercise fts_replace directly, apart from replace_body_blocks
    index_conn.execute(
        "INSERT INTO blocks (entity_id, artifact_id, artifact_revision, blocks_revision, "
        "block_id, ordinal, text, context) VALUES (?, 'body', 'r1', 'r1', 'x-0', 0, ?, ?)",
        (E1.id, "quantum entanglement experiment", "ctx"))
    fts_replace(index_conn, E1.id, "body")
    index_conn.commit()
    assert search_keyword(index_conn, "entanglement")[0].entity_id == "01A"


def test_rebuild_path_restores_matches(vault, index_conn):
    vault.atomic_write(vault.root / "papers/a.md",
        "---\nid: 01A\ncategory: paper\ntitle: Gradient Paper\n"
        "created: 2026-07-01T00:00:00Z\nupdated: 2026-07-01T00:00:00Z\n---\n"
        "# Alpha\n\ngradient descent optimizes the loss surface\n")
    sync_vault(vault, index_conn)
    assert search_keyword(index_conn, "gradient")[0].entity_id == "01A"
    wipe_index(index_conn)  # drops blocks_fts along with the rest
    sync_vault(vault, index_conn, rebuild=True)
    assert search_keyword(index_conn, "gradient")[0].entity_id == "01A"
