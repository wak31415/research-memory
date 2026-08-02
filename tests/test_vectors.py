import math
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from mem.embed.fake import FakeEmbedder
from mem.fusion import recency_multiplier, rrf
from mem.index_db import delete_entity
from mem.sync import sync_vault
from mem.vectors import _serialize, ensure_vec_table, search_vector

BODY = "# Alpha\n\ngradient descent\n\n# Beta\n\nattention mechanism\n"  # -> alpha-0, beta-0

def we(vault, rel, *, id, title="T", body="body\n"):
    vault.atomic_write(vault.root / rel,
        f"---\nid: {id}\ncategory: paper\ntitle: {title}\n"
        f"created: 2026-07-01T00:00:00Z\nupdated: 2026-07-01T00:00:00Z\n---\n{body}")

@pytest.fixture
def synced(vault, index_conn):
    we(vault, "papers/a.md", id="01A", title="Paper A", body=BODY)                          # 2 blocks
    we(vault, "papers/b.md", id="01B", title="Paper B", body="# Gamma\n\ncooking pasta\n")  # 1 block
    sync_vault(vault, index_conn, embedder=FakeEmbedder())
    return index_conn

def test_ensure_vec_table_idempotent_and_dims_change(index_conn):
    ensure_vec_table(index_conn, 8)
    ensure_vec_table(index_conn, 8)  # a repeat call is tolerated
    index_conn.execute("INSERT INTO vectors (block_rowid, embedding, model) VALUES (1, ?, 'm')",
                       (_serialize([0.0] * 8),))
    ensure_vec_table(index_conn, 16)  # a different width drops + recreates empty
    assert index_conn.execute("SELECT count(*) FROM vectors").fetchone()[0] == 0
    assert index_conn.execute("SELECT value FROM meta WHERE key='vec_dims'").fetchone()[0] == "16"

def test_sync_populate_exact_query_then_delete(synced):
    count = lambda t, w="": synced.execute(f"SELECT count(*) FROM {t} {w}").fetchone()[0]  # noqa: E731
    models = [r[0] for r in synced.execute("SELECT model FROM vectors").fetchall()]
    assert len(models) == count("blocks") == 3 and set(models) == {"fake:test"}  # one row per block
    b = synced.execute("SELECT context, text, entity_id FROM blocks WHERE block_id='alpha-0'").fetchone()
    hits = search_vector(synced, FakeEmbedder(), f'{b["context"]}\n{b["text"]}', limit=3)
    assert hits[0].block_id == "alpha-0" and hits[0].entity_id == b["entity_id"] and hits[0].rank == 1
    delete_entity(synced, "01A")  # vectors deleted before blocks -> no orphans, none left for 01A
    assert count("vectors") == count("blocks") and count("blocks", "WHERE entity_id='01A'") == 0

def test_model_change_reembeds_stale_rows_on_next_sync(vault, index_conn):
    we(vault, "papers/a.md", id="01A", body=BODY)
    sync_vault(vault, index_conn, embedder=FakeEmbedder())
    v2 = FakeEmbedder()
    v2.model_id = "fake:v2"
    sync_vault(vault, index_conn, embedder=v2)  # files unchanged -> lazy re-embed of stale rows
    assert {r[0] for r in index_conn.execute("SELECT model FROM vectors")} == {"fake:v2"}


class Fake16(FakeEmbedder):  # a dims-changing swap: different width AND model id
    model_id = "fake:v16"
    dims = 16
    def embed(self, texts):
        return [[(sum(t.encode()) % 13) / 13.0] * 16 for t in texts]


def test_dims_change_reembeds_all_on_unchanged_files(vault, index_conn):
    we(vault, "papers/a.md", id="01A", body=BODY)
    sync_vault(vault, index_conn, embedder=FakeEmbedder())         # dims 8
    sync_vault(vault, index_conn, embedder=Fake16())  # unchanged files; swap empties the vec table
    n = lambda t: index_conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]  # noqa: E731
    assert n("vectors") == n("blocks") > 0  # every block re-embedded from the LEFT JOIN gap
    assert {r[0] for r in index_conn.execute("SELECT model FROM vectors")} == {"fake:v16"}
    assert index_conn.execute("SELECT value FROM meta WHERE key='vec_dims'").fetchone()[0] == "16"

def test_search_vector_read_only_preserves_stale_dims_table(synced):
    """A search whose embedder no longer matches the POPULATED table's dims must not drop the
    vectors: the old ensure_vec_table path emptied it to dims 16 and returned []; the read-only
    path leaves every row + the stored dims untouched (sqlite-vec may reject the mismatched query)."""
    n = synced.execute("SELECT count(*) FROM vectors").fetchone()[0]
    assert n > 0 and synced.execute("SELECT value FROM meta WHERE key='vec_dims'").fetchone()[0] == "8"
    try:
        search_vector(synced, Fake16(), "query")  # wider embedder against the dims-8 table
    except sqlite3.OperationalError:
        pass  # dim-mismatch rejection is fine; the contract is that nothing is dropped
    assert synced.execute("SELECT count(*) FROM vectors").fetchone()[0] == n  # rows survive the read
    assert synced.execute("SELECT value FROM meta WHERE key='vec_dims'").fetchone()[0] == "8"

def test_rrf_and_recency_math():
    scores = rrf([[10, 20, 30], [20, 10]], k=60)
    assert scores[10] == scores[20] == 1 / 61 + 1 / 62 and scores[30] == 1 / 63  # rank1+rank2, rank3
    now = datetime(2026, 7, 21, tzinfo=timezone.utc)
    assert recency_multiplier("2026-07-21T00:00:00Z", True, now) == pytest.approx(1.0)  # age 0
    assert recency_multiplier((now - timedelta(days=90)).isoformat(), True, now) == pytest.approx(
        0.7 + 0.3 / math.e)
    assert recency_multiplier("2000-01-01T00:00:00Z", False, now) == 1.0  # non-dated: timeless
