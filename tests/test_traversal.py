from mem.index_db import EntityRow, delete_entity, upsert_entity
from mem.relations import relations_of, resolve_pending
from mem.traversal import traverse

TS = "2026-07-01T00:00:00Z"


def _link(conn, src, tgt, typ, origin="frontmatter", ref="x"):
    conn.execute(
        "INSERT INTO relations (source, target, target_ref, type, origin) VALUES (?, ?, ?, ?, ?)",
        (src, tgt, tgt or ref, typ, origin),
    )


def _ent(id):
    return EntityRow(id=id, category="paper", slug=id.lower(), path=f"{id}.md",
                     title=id, created=TS, updated=TS, revision="r", mtime=1.0)


def _graph(conn):
    """A addresses B, B tests C, C relates-to A (cycle), D references A; A cites <ghost>."""
    _link(conn, "A", "B", "addresses")
    _link(conn, "B", "C", "tests")
    _link(conn, "C", "A", "relates-to")
    _link(conn, "D", "A", "references", origin="body")
    _link(conn, "A", None, "cites")  # unresolved: target IS NULL
    conn.commit()


def test_out_depth1_returns_single_adjacent_edge(index_conn):
    _graph(index_conn)
    edges = traverse(index_conn, "A", "out", max_depth=1)
    assert len(edges) == 1
    e = edges[0]
    assert (e.source, e.target, e.type, e.direction, e.depth, e.path) == (
        "A", "B", "addresses", "out", 1, ["A", "B"])


def test_in_depth1_returns_incoming_edges(index_conn):
    _graph(index_conn)
    edges = traverse(index_conn, "A", "in", max_depth=1)
    assert {(e.source, e.target, e.type, e.direction) for e in edges} == {
        ("C", "A", "relates-to", "in"), ("D", "A", "references", "in")}


def test_both_unions_in_and_out_deterministic_order(index_conn):
    _graph(index_conn)
    edges = traverse(index_conn, "A", "both", max_depth=1)
    # union of in+out at the hop, ordered by depth then path
    assert [(e.source, e.target, e.direction) for e in edges] == [
        ("A", "B", "out"), ("C", "A", "in"), ("D", "A", "in")]


def test_depth_cap_limits_reachable_edges(index_conn):
    _graph(index_conn)
    assert [e.type for e in traverse(index_conn, "A", "out", max_depth=1)] == ["addresses"]
    assert [e.type for e in traverse(index_conn, "A", "out", max_depth=3)] == ["addresses", "tests"]


def test_type_filter_applies_at_every_hop(index_conn):
    _graph(index_conn)
    # 'tests' hop (B->C) is unreachable once 'addresses' is filtered? no: filter to addresses
    edges = traverse(index_conn, "A", "out", rel_types=["addresses"], max_depth=5)
    assert [(e.source, e.target) for e in edges] == [("A", "B")]


def test_type_filter_returns_full_path_when_every_hop_matches(index_conn):
    _graph(index_conn)  # A-addresses->B-tests->C: both hops match the filter -> both returned
    edges = traverse(index_conn, "A", "out", rel_types=["addresses", "tests"], max_depth=5)
    assert [(e.source, e.target, e.type, e.depth) for e in edges] == [
        ("A", "B", "addresses", 1), ("B", "C", "tests", 2)]


def test_cycle_terminates_without_revisiting_start(index_conn):
    _graph(index_conn)
    edges = traverse(index_conn, "A", "out", max_depth=5)
    # C relates-to A would revisit A -> suppressed; walk stops at C
    assert [e.path for e in edges] == [["A", "B"], ["A", "B", "C"]]


def test_depth2_edge_has_full_path(index_conn):
    _graph(index_conn)
    e = traverse(index_conn, "A", "out", max_depth=3)[-1]
    assert (e.source, e.target, e.depth, e.path) == ("B", "C", 2, ["A", "B", "C"])


def test_dedup_keeps_shortest_path_for_duplicate_edge(index_conn):
    _graph(index_conn)
    edges = traverse(index_conn, "A", "both", max_depth=5)
    bc = [e for e in edges if (e.source, e.target) == ("B", "C")]
    assert len(bc) == 1  # reachable via A/B/C and A/C/B -> collapsed
    assert (bc[0].path, bc[0].direction, bc[0].depth) == (["A", "B", "C"], "out", 2)
    assert len(edges) == 4  # A->B, C->A, D->A, B->C (deduped)


def test_unresolved_edges_are_never_traversed(index_conn):
    _graph(index_conn)
    targets = {e.target for e in traverse(index_conn, "A", "both", max_depth=5)}
    assert None not in targets  # the A cites <ghost> row (target NULL) never appears


def test_delete_entity_clears_relations_and_reresolves(index_conn):
    for i in ("X", "Y"):
        upsert_entity(index_conn, _ent(i))
    _link(index_conn, "X", "Y", "cites", ref="Y")  # X -> Y (outgoing from X)
    _link(index_conn, "Y", "X", "cites", ref="X")  # Y -> X (incoming to X)
    index_conn.commit()
    assert [e.target for e in traverse(index_conn, "Y", "out", max_depth=1)] == ["X"]

    delete_entity(index_conn, "X")
    assert relations_of(index_conn, "X") == []                     # outgoing rows gone
    assert relations_of(index_conn, "Y")[0]["target"] is None      # incoming back to unresolved
    assert traverse(index_conn, "Y", "out", max_depth=1) == []     # not traversed while unresolved

    upsert_entity(index_conn, _ent("X"))
    resolve_pending(index_conn)
    assert [e.target for e in traverse(index_conn, "Y", "out", max_depth=1)] == ["X"]
