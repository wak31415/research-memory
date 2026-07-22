from datetime import UTC, datetime

import pytest

from mem.entity import Entity, apply_entity_to_document, entity_from_document, format_ts, parse_ts
from mem.frontmatter import parse_document, render_document

SPEC = """---
id: 01J9F3ZK7Q
category: paper               # exactly one; declared categories only
title: Attention Is All You Need
project: castle
tags: [transformers]
created: 2026-07-21T16:40:00Z
updated: 2026-07-21T16:40:00Z
status: open
provenance:
  writer: plugin:zotero
  source: zotero:ABCD1234
relations:
  - {type: informs, target: 01J9F42D1P}
artifacts:
  - id: fulltext
    role: fulltext
    path: _fulltext/attention.md
    media_type: text/markdown
    blocks: _fulltext/attention.blocks.jsonl
zotero:
  key: ABCD1234
---
Body text.
"""
TS = datetime(2026, 7, 21, 16, 40, tzinfo=UTC)

def test_parse_full_example():
    e = entity_from_document(parse_document(SPEC))
    assert (e.id, e.category, e.project) == ("01J9F3ZK7Q", "paper", "castle")
    assert e.tags == ["transformers"] and e.status == "open"
    assert e.created == TS and e.updated == TS
    assert (e.provenance.writer, e.provenance.source) == ("plugin:zotero", "zotero:ABCD1234")
    assert (e.relations[0].type, e.relations[0].target) == ("informs", "01J9F42D1P")
    assert e.artifacts[0].id == "fulltext"
    assert e.artifacts[0].blocks == "_fulltext/attention.blocks.jsonl"
    assert e.extra == {"zotero": {"key": "ABCD1234"}}
    assert e.body == "Body text.\n"

def test_new_entity_golden_render():
    e = Entity(id="01ABC", category="problem", title="Loss diverges",
               created=TS, updated=TS, body="Body.\n")
    assert render_document(apply_entity_to_document(e, None)) == (
        "---\nid: 01ABC\ncategory: problem\ntitle: Loss diverges\n"
        "created: 2026-07-21T16:40:00Z\nupdated: 2026-07-21T16:40:00Z\n---\nBody.\n"
    )

def test_round_trip_preserves_unknown_and_comments():
    doc = parse_document(SPEC)
    e = entity_from_document(doc)
    e.title = "Attention Is All You Need (v2)"
    e.updated = datetime(2026, 7, 22, 9, 0, tzinfo=UTC)
    out = render_document(apply_entity_to_document(e, doc))
    assert "(v2)" in out
    assert "updated: 2026-07-22T09:00:00Z" in out
    assert "created: 2026-07-21T16:40:00Z" in out
    assert "zotero:" in out and "key: ABCD1234" in out
    assert "source: zotero:ABCD1234" in out
    assert "# exactly one; declared categories only" in out

def test_format_and_parse_ts():
    assert format_ts(TS) == "2026-07-21T16:40:00Z"
    assert parse_ts("2026-07-21T16:40:00Z") == TS and parse_ts(TS) == TS
    with pytest.raises(ValueError):
        parse_ts(datetime(2026, 7, 21, 16, 40))

def test_mutate_keeps_default_provenance_block():
    doc = parse_document("---\nid: X\ncategory: c\ntitle: T\ncreated: 2026-07-21T16:40:00Z\n"
                         "updated: 2026-07-21T16:40:00Z\nprovenance:\n  writer: user  # w\n---\nb\n")
    e = entity_from_document(doc)
    e.title = "T2"
    out = render_document(apply_entity_to_document(e, doc))
    assert "title: T2" in out and "writer: user  # w" in out
