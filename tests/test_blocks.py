import pytest

from mem.blocks import MAX_CHARS, context_header, replace_body_blocks, split_body
from mem.index_db import EntityRow, get_entity, wipe_index
from mem.sync import sync_vault

ROW = EntityRow(id="01A", category="paper", slug="attention", path="p.md", title="Attention",
                created="2026-07-01T00:00:00Z", updated="2026-07-01T00:00:00Z",
                revision="rev1", mtime=1.0)


def we(vault, body):
    vault.atomic_write(vault.root / "papers/a.md", "---\nid: 01A\ncategory: paper\ntitle: T\n"
        "created: 2026-07-01T00:00:00Z\nupdated: 2026-07-01T00:00:00Z\n---\n" + body)


def blk(conn):
    return conn.execute("SELECT * FROM blocks WHERE entity_id='01A' ORDER BY rowid").fetchall()


@pytest.mark.parametrize("body,expected", [
    ("", []),                                                # empty / whitespace -> no blocks
    ("   \n\n  \n", []),
    ("Lead in.\n\n# Alpha\n\naa\n\n## Beta\n\nbb\n",         # leading body section + nested paths
     [("body-0", None), ("alpha-0", "Alpha"), ("beta-0", "Alpha > Beta")]),
    ("intro\n\n```\n# not a heading\n```\n\n# Real\n\nx\n",  # `#` inside a fence is not a heading
     [("body-0", None), ("real-0", "Real")]),
    ("## R\n\nfirst\n\n## R\n\nsecond\n",                    # repeated slug -> occurrence-suffixed
     [("r-0-0", "R"), ("r-1-0", "R")]),
])
def test_block_ids_and_section_paths_are_exact_and_deterministic(body, expected):
    got = [(b.block_id, b.section_path) for b in split_body(body)]
    assert got == expected == [(b.block_id, b.section_path) for b in split_body(body)]


def test_split_body_never_emits_duplicate_ids():
    body = "## Results\n\nfirst\n\n## Results\n\nsecond\n\n## Results 0\n\nthird\n"
    ids = [b.block_id for b in split_body(body)]
    assert len(ids) == len(set(ids)) == 3        # "results-0" would collide with occurrence-0
    assert ids == [b.block_id for b in split_body(body)]  # deterministic across runs


@pytest.mark.parametrize("head,content", [
    ("Intro", "\n\n".join(["word " * 200] * 8)),                     # many paragraphs -> pack
    ("Big", "\n".join(f"line {i} " + "y" * 40 for i in range(120))),  # one long paragraph -> line-split
])
def test_large_section_splits_sequentially_under_max(head, content):
    blocks = split_body(f"# {head}\n\n{content}\n")
    assert len(blocks) > 1 and all(len(b.text) <= MAX_CHARS for b in blocks)
    assert [b.block_id for b in blocks] == [f"{head.lower()}-{n}" for n in range(len(blocks))]


@pytest.mark.parametrize("path,expected", [
    (None, "Attention · paper · body"),
    ("Alpha > Beta", "Attention · paper · body · Alpha > Beta")])
def test_context_header_format(path, expected):
    assert context_header("Attention", "paper", "body", path) == expected


def test_replace_body_blocks_stamps_revision_and_rewrites(index_conn):
    replace_body_blocks(index_conn, ROW, "# Alpha\n\nhello\n")
    r = blk(index_conn)[0]
    assert (r["artifact_id"], r["block_id"], r["ordinal"]) == ("body", "alpha-0", 0)
    assert r["artifact_revision"] == r["blocks_revision"] == "rev1"
    assert r["context"] == "Attention · paper · body · Alpha"
    replace_body_blocks(index_conn, ROW, "plain\n")  # rewrites cleanly, no accumulation
    assert [x["block_id"] for x in blk(index_conn)] == ["body-0"]


def test_sync_lifecycle_edit_delete_and_wipe(vault, index_conn):
    we(vault, "# Old\n\nold\n")
    sync_vault(vault, index_conn)
    rev1 = get_entity(index_conn, "01A").revision
    assert [r["block_id"] for r in blk(index_conn)] == ["old-0"]
    we(vault, "# New\n\nnew\n")  # body edit replaces blocks and restamps both revisions
    sync_vault(vault, index_conn)
    rev2 = get_entity(index_conn, "01A").revision
    assert rev2 != rev1 and [r["block_id"] for r in blk(index_conn)] == ["new-0"]
    assert all(r["artifact_revision"] == r["blocks_revision"] == rev2 for r in blk(index_conn))
    (vault.root / "papers/a.md").unlink()  # entity removed -> blocks cleaned up
    sync_vault(vault, index_conn)
    assert blk(index_conn) == []
    we(vault, "# H\n\nx\n")
    sync_vault(vault, index_conn)
    wipe_index(index_conn)  # schema wipe drops blocks too
    assert blk(index_conn) == []
