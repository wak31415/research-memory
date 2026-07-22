from mem.entity import Entity, Relation
from mem.index_db import EntityRow, upsert_entity, wipe_index
from mem.relations import extract_wikilinks, relations_of, replace_relations, resolve_pending
from mem.sync import sync_vault


def we(vault, rel, *, id, category="paper", title="T", body="body\n",
       created="2026-07-01T00:00:00Z", updated="2026-07-01T00:00:00Z", extra=""):
    text = (f"---\nid: {id}\ncategory: {category}\ntitle: {title}\n"
            f"created: {created}\nupdated: {updated}\n{extra}---\n{body}")
    vault.atomic_write(vault.root / rel, text)


def test_extract_wikilinks_plain_and_labeled_ordered_deduped():
    body = "See [[01A]] and [[01B|Some Label]], again [[01A]].\n"
    assert extract_wikilinks(body) == ["01A", "01B"]


def test_frontmatter_relation_id_target_resolves(vault, index_conn):
    we(vault, "papers/a.md", id="01A")
    we(vault, "papers/b.md", id="01B", extra="relations:\n  - {type: cites, target: 01A}\n")
    sync_vault(vault, index_conn)
    rows = relations_of(index_conn, "01B")
    assert len(rows) == 1
    r = rows[0]
    assert (r["type"], r["target"], r["target_ref"], r["origin"]) == ("cites", "01A", "01A", "frontmatter")


def test_frontmatter_relation_slug_target_resolves_to_id(vault, index_conn):
    we(vault, "papers/attention.md", id="01A")
    we(vault, "papers/b.md", id="01B", extra="relations:\n  - {type: cites, target: attention}\n")
    sync_vault(vault, index_conn)
    r = relations_of(index_conn, "01B")[0]
    assert r["target"] == "01A" and r["target_ref"] == "attention"


def test_unknown_target_stays_unresolved(vault, index_conn):
    we(vault, "papers/b.md", id="01B", extra="relations:\n  - {type: cites, target: nope}\n")
    sync_vault(vault, index_conn)
    r = relations_of(index_conn, "01B")[0]
    assert r["target"] is None and r["target_ref"] == "nope"


def test_wikilinks_become_references_body_rows(vault, index_conn):
    we(vault, "papers/a.md", id="01A")
    we(vault, "papers/b.md", id="01B", body="See [[01A]] and [[missing|Missing]].\n")
    sync_vault(vault, index_conn)
    rows = {(r["target_ref"], r["type"], r["origin"], r["target"]) for r in relations_of(index_conn, "01B")}
    assert rows == {("01A", "references", "body", "01A"), ("missing", "references", "body", None)}


def test_self_link_wikilink_is_kept(vault, index_conn):
    we(vault, "papers/a.md", id="01A", body="See [[01A]] again.\n")
    sync_vault(vault, index_conn)
    r = relations_of(index_conn, "01A")[0]
    assert r["source"] == r["target"] == "01A"


def test_replace_relations_is_idempotent_no_dupes(index_conn):
    e = Entity(id="01B", category="paper", title="B", created="2026-07-01T00:00:00Z",
               updated="2026-07-01T00:00:00Z", relations=[Relation(type="cites", target="01A")])
    replace_relations(index_conn, "01B", e, "See [[01A]].\n")
    replace_relations(index_conn, "01B", e, "See [[01A]].\n")
    rows = relations_of(index_conn, "01B")
    assert len(rows) == 2  # one frontmatter row, one body row -- no accumulation


def test_dangling_ref_resolved_by_later_sync(vault, index_conn):
    we(vault, "papers/b.md", id="01B", body="See [[01A]].\n")
    sync_vault(vault, index_conn)
    assert relations_of(index_conn, "01B")[0]["target"] is None
    we(vault, "papers/a.md", id="01A")
    sync_vault(vault, index_conn)
    assert relations_of(index_conn, "01B")[0]["target"] == "01A"


def test_resolve_pending_returns_fixed_count(index_conn):
    e = Entity(id="01B", category="paper", title="B", created="2026-07-01T00:00:00Z",
               updated="2026-07-01T00:00:00Z",
               relations=[Relation(type="cites", target="ghost1"), Relation(type="cites", target="ghost2")])
    replace_relations(index_conn, "01B", e, "")
    assert resolve_pending(index_conn) == 0
    upsert_entity(index_conn, EntityRow(
        id="01A", category="paper", slug="ghost1", path="papers/a.md", title="A",
        created="2026-07-01T00:00:00Z", updated="2026-07-01T00:00:00Z", revision="r1", mtime=1.0))
    assert resolve_pending(index_conn) == 1
    assert {r["target_ref"]: r["target"] for r in relations_of(index_conn, "01B")} == {
        "ghost1": "01A", "ghost2": None}


def test_relations_of_direction_in(vault, index_conn):
    we(vault, "papers/a.md", id="01A")
    we(vault, "papers/b.md", id="01B", body="See [[01A]].\n")
    sync_vault(vault, index_conn)
    rows = relations_of(index_conn, "01A", direction="in")
    assert len(rows) == 1 and rows[0]["source"] == "01B"


def test_relations_wiped_with_schema_wipe(vault, index_conn):
    we(vault, "papers/a.md", id="01A")
    we(vault, "papers/b.md", id="01B", body="See [[01A]].\n")
    sync_vault(vault, index_conn)
    assert relations_of(index_conn, "01B") != []
    wipe_index(index_conn)
    assert relations_of(index_conn, "01B") == []
