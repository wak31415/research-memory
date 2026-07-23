import hashlib

import pytest

from mem.blocks_v1 import parse_blocks_v1, verify_locator
from mem.embed.fake import FakeEmbedder
from mem.errors import MemError, NotFoundError
from mem.fts import search_keyword
from mem.search import search
from mem.service import MemService
from mem.sync import sync_vault

ARTS = ("artifacts:\n  - id: fulltext\n    role: full-text\n"
        "    path: _ft/att.txt\n    media_type: text/plain\n"
        "    blocks: _ft/att.blocks.jsonl\n")
ARTS_NO_SIDECAR = ("artifacts:\n  - id: fulltext\n    role: full-text\n"
                   "    path: _ft/att.txt\n    media_type: text/plain\n")
SIDE = (b'{"id":"p0","text":"scaled dot product attention",'
        b'"section_path":["Methods","Sublayers"],"page":3,"parent_id":"root","start":0}\n')


def we(vault, *, body="plain body\n", arts=ARTS):
    vault.atomic_write(vault.root / "papers/att.md",
        f"---\nid: 01A\ncategory: paper\ntitle: Att\ncreated: 2026-07-01T00:00:00Z\n"
        f"updated: 2026-07-01T00:00:00Z\n{arts}---\n{body}")

def sc(vault, data: bytes):  # write artifact bytes + sidecar bytes
    for rel, blob in (("_ft/att.txt", b"full text\n"), ("_ft/att.blocks.jsonl", data)):
        p = vault.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(blob)

@pytest.fixture
def svc(tmp_path):
    service = MemService(tmp_path / "vault", embedder=None)
    yield service
    service.close()

@pytest.mark.parametrize("text", ['{"id":"a"}\nnot json\n', '{"id":"a"}\n{"text":"no id"}\n'])
def test_malformed_jsonl_names_line_number(text):
    with pytest.raises(MemError, match="line 2"):
        parse_blocks_v1(text)


def test_searchable_locators_and_body_isolation(vault, index_conn):
    sc(vault, SIDE)
    we(vault)
    sync_vault(vault, index_conn)
    loc = search(index_conn, "scaled dot product")[0].locator
    assert (loc.entity_id, loc.artifact_id, loc.block_id) == ("01A", "fulltext", "p0")
    assert loc.artifact_revision == hashlib.sha256(b"full text\n").hexdigest()
    assert loc.blocks_revision == hashlib.sha256(SIDE).hexdigest()
    blk = index_conn.execute("SELECT section_path, page FROM blocks WHERE block_id='p0'").fetchone()
    assert blk["section_path"] == "Methods > Sublayers" and blk["page"] == 3  # list join + extras ok
    q = "SELECT block_id, blocks_revision, text FROM blocks WHERE artifact_id='fulltext'"
    rows = [dict(r) for r in index_conn.execute(q)]
    we(vault, body="# New\n\ncompletely different body words\n")  # body-only re-touch
    sync_vault(vault, index_conn)
    assert [dict(r) for r in index_conn.execute(q)] == rows  # sidecar keyed by its own artifact_id


def test_read_block_returns_ordinal_neighbors(svc):
    sc(svc.vault, b'{"id":"p0","text":"first"}\n{"id":"p1","text":"middle"}\n{"id":"p2","text":"last"}\n')
    we(svc.vault)
    svc.sync()
    got = svc.read_block("01A", "fulltext", "p1", context=1)
    assert got.text == "middle" and got.locator.block_id == "p1" and got.locator.blocks_revision
    assert [b.block_id for b in got.context] == ["p0", "p2"]  # ordinal neighbors, same artifact
    with pytest.raises(NotFoundError):
        svc.read_block("01A", "fulltext", "nope")


def test_read_block_body_neighbors_stay_within_section(svc):  # ordinals restart per section
    long_a, long_b = "a" * 1300, "b" * 1300  # forces two packed blocks in one section
    r = svc.save(category="paper", title="Two Sections",
                body=f"# Alpha\n{long_a}\n\n{long_b}\n\n# Beta\nc\n")
    got = svc.read_block(r.id, "body", "alpha-1", context=1)
    assert [c.block_id for c in got.context] == ["alpha-0"]  # not "beta-0", same ordinal elsewhere


def test_sidecar_ingest_skips_id_only_records(vault, index_conn):
    sc(vault, b'{"id":"p0"}\n{"id":"p1","text":"real text here"}\n')  # id-only + real record
    we(vault)
    sync_vault(vault, index_conn)
    q = "SELECT rowid, block_id FROM blocks WHERE entity_id='01A' AND artifact_id='fulltext'"
    rows = index_conn.execute(q).fetchall()
    assert [r["block_id"] for r in rows] == ["p1"]  # empty-text record never lands in blocks
    fts = {r["rowid"] for r in index_conn.execute("SELECT rowid FROM blocks_fts")}
    assert rows[0]["rowid"] in fts and search_keyword(index_conn, "real text")[0].block_id == "p1"


def test_sidecar_change_verify_locator_and_fts_integrity(vault, index_conn):
    emb = FakeEmbedder()  # two ingest cycles under an embedder exercise the vector+FTS invariants
    sc(vault, b'{"id":"p0","text":"alpha scaled attention"}\n')
    we(vault)
    sync_vault(vault, index_conn, embedder=emb)
    old = search(index_conn, "alpha")[0].locator
    assert verify_locator(index_conn, old) is True
    sc(vault, b'{"id":"p0","text":"delta multi attention"}\n{"id":"p1","text":"epsilon heads"}\n')
    we(vault, body="touch\n")  # re-touch forces reindex; sidecar content changed + grew
    sync_vault(vault, index_conn, embedder=emb)
    index_conn.execute("INSERT INTO blocks_fts(blocks_fts) VALUES('integrity-check')")  # raises if corrupt
    assert verify_locator(index_conn, old) is False  # blocks_revision moved
    assert search_keyword(index_conn, "alpha") == []  # old content gone (insert-only held)
    new = search(index_conn, "epsilon")[0].locator
    assert new.block_id == "p1" and verify_locator(index_conn, new) is True


def test_dropped_sidecar_declaration_clears_stale_blocks(vault, index_conn):
    """Re-attaching the same artifact id WITHOUT its former ``blocks:`` declaration must
    drop the old sidecar's blocks -- a dangling locator must never stay searchable."""
    sc(vault, SIDE)
    we(vault)
    sync_vault(vault, index_conn)
    assert search_keyword(index_conn, "scaled dot product") != []  # sanity: was indexed
    we(vault, body="touch\n", arts=ARTS_NO_SIDECAR)  # same artifact id, sidecar decl dropped
    sync_vault(vault, index_conn)
    q = "SELECT COUNT(*) FROM blocks WHERE entity_id='01A' AND artifact_id='fulltext'"
    assert index_conn.execute(q).fetchone()[0] == 0
    assert search_keyword(index_conn, "scaled dot product") == []
    index_conn.execute("INSERT INTO blocks_fts(blocks_fts) VALUES('integrity-check')")  # raises if corrupt
