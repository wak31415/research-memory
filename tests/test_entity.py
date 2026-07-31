import threading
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

ARTIFACT_NO_MEDIA = """---
id: 01ABC
category: paper
title: T
created: 2026-07-21T16:40:00Z
updated: 2026-07-21T16:40:00Z
artifacts:
  - id: fulltext
    role: fulltext
    path: _fulltext/t.md
---
Body.
"""

def test_noop_apply_preserves_artifact_omitting_media_type():
    # (a) parse -> apply (zero mutation) -> render is byte-identical to input.
    doc = parse_document(ARTIFACT_NO_MEDIA)
    e = entity_from_document(doc)
    out = render_document(apply_entity_to_document(e, doc))
    assert out == ARTIFACT_NO_MEDIA
    assert "media_type" not in out

def test_body_edit_leaves_artifacts_block_bytes_untouched():
    # (b) body-only edit must not touch the artifacts block.
    doc = parse_document(ARTIFACT_NO_MEDIA)
    e = entity_from_document(doc)
    e.body = "Different body.\n"
    out = render_document(apply_entity_to_document(e, doc))
    assert "media_type" not in out
    assert out == ARTIFACT_NO_MEDIA.replace("Body.\n", "Different body.\n")

def test_explicit_default_media_type_not_churned():
    # both-directions caveat: an explicit media_type: text/markdown must also survive.
    text = ARTIFACT_NO_MEDIA.replace(
        "    path: _fulltext/t.md\n",
        "    path: _fulltext/t.md\n    media_type: text/markdown\n")
    doc = parse_document(text)
    e = entity_from_document(doc)
    assert render_document(apply_entity_to_document(e, doc)) == text

def test_non_default_media_type_round_trips_and_edits():
    # (c) a non-default media_type round-trips and edits correctly.
    text = ARTIFACT_NO_MEDIA.replace(
        "    path: _fulltext/t.md\n",
        "    path: _fulltext/t.csv\n    media_type: text/csv\n")
    doc = parse_document(text)
    e = entity_from_document(doc)
    assert render_document(apply_entity_to_document(e, doc)) == text  # no-op round-trip
    doc2 = parse_document(text)
    e2 = entity_from_document(doc2)
    e2.artifacts[0].path = "_fulltext/new.csv"
    out = render_document(apply_entity_to_document(e2, doc2))
    assert "media_type: text/csv" in out
    assert "_fulltext/new.csv" in out and "_fulltext/t.csv" not in out


def test_legacy_project_reads_as_projects_and_rewrites_canonically():
    doc = parse_document(SPEC)
    entity = entity_from_document(doc)
    assert entity.projects == ["castle"] and entity.project == "castle"
    out = render_document(apply_entity_to_document(entity, doc))
    assert "projects: [castle]" in out and "\nproject:" not in out


def test_workspace_fields_round_trip():
    text = """---
id: 01EXP
category: experiment
title: Sweep
projects: [castle, scaling]
created: 2026-07-21T16:40:00Z
updated: 2026-07-21T16:40:00Z
status: running
outcome: promising
estimated_gpu_hours: 12.5
estimated_impact: high
---
Body.
"""
    doc = parse_document(text)
    entity = entity_from_document(doc)
    assert entity.projects == ["castle", "scaling"]
    assert entity.outcome == "promising"
    assert entity.estimated_gpu_hours == 12.5
    assert entity.estimated_impact == "high"
    assert render_document(apply_entity_to_document(entity, doc)) == text

# issue #112: _node() re-parses timestamps through a YAML loader; a shared one races.
def test_concurrent_entity_render_never_corrupts_or_raises():
    """8 threads x 100 entity renders must all produce the golden document."""
    expected = ("---\nid: 01ABC\ncategory: problem\ntitle: Loss diverges\n"
                "created: 2026-07-21T16:40:00Z\nupdated: 2026-07-21T16:40:00Z\n---\nBody.\n")
    failures: list[str] = []
    barrier = threading.Barrier(8)

    def worker() -> None:
        barrier.wait()
        for _ in range(100):
            e = Entity(id="01ABC", category="problem", title="Loss diverges",
                       created=TS, updated=TS, body="Body.\n")
            try:
                out = render_document(apply_entity_to_document(e, None))
            except Exception as exc:  # noqa: BLE001 - any failure is the bug
                failures.append(f"{type(exc).__name__}: {exc}")
                return
            if out != expected:
                failures.append(repr(out))
                return

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert failures == [], f"{len(failures)} failures, first: {failures[0]}"
