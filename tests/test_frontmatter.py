import pytest

from mem.errors import FrontmatterError
from mem.frontmatter import Document, new_document, parse_document, render_document

SPEC_EXAMPLE = """---
id: 01J9F3ZK7QABCDEFGHJKMNPQRS
category: paper               # exactly one; declared categories only
title: Attention Is All You Need
tags: [transformers]
created: 2026-07-21T16:40:00Z
provenance:
  writer: plugin:zotero
zotero:
  key: ABCD1234
---
Free-form markdown body with [[wikilinks]].
"""


def test_round_trip_byte_identical():
    assert render_document(parse_document(SPEC_EXAMPLE)) == SPEC_EXAMPLE


def test_body_change_keeps_frontmatter_bytes():
    doc = parse_document(SPEC_EXAMPLE)
    doc.body = "New body.\n"
    out = render_document(doc)
    assert out.startswith(SPEC_EXAMPLE.split("---\n", 2)[0] + "---\n")
    fm_original = SPEC_EXAMPLE.rsplit("---\n", 1)[0]
    assert out.rsplit("---\n", 1)[0] == fm_original
    assert out.endswith("New body.\n")


def test_frontmatter_edit_preserves_unknown_fields_and_comments():
    doc = parse_document(SPEC_EXAMPLE)
    doc.frontmatter["title"] = "Attention Is All You Need (annotated)"
    out = render_document(doc)
    assert "Attention Is All You Need (annotated)" in out
    assert "zotero:" in out and "key: ABCD1234" in out
    assert "# exactly one; declared categories only" in out


def test_missing_frontmatter_raises():
    with pytest.raises(FrontmatterError):
        parse_document("just a body\n")


def test_non_mapping_frontmatter_raises():
    with pytest.raises(FrontmatterError):
        parse_document("---\n- a\n- b\n---\nbody\n")


def test_new_document_renders():
    doc = new_document({"id": "X", "category": "problem"}, "b\n")
    assert render_document(doc) == "---\nid: X\ncategory: problem\n---\nb\n"


def test_empty_body_round_trips():
    text = "---\nid: X\n---\n"
    doc = parse_document(text)
    assert doc.body == ""
    assert render_document(doc) == text


def test_body_with_fence_line_stays_in_body():
    text = "---\nid: X\n---\nbefore\n---\nafter\n"
    doc = parse_document(text)
    assert doc.body == "before\n---\nafter\n"
    assert render_document(doc) == text


def test_crlf_input_parses():
    text = "---\r\nid: X\r\ncategory: problem\r\n---\r\nbody\r\n"
    doc = parse_document(text)
    assert doc.frontmatter["id"] == "X"
    assert doc.frontmatter["category"] == "problem"
    assert doc.body == "body\r\n"


def test_invalid_yaml_raises():
    with pytest.raises(FrontmatterError):
        parse_document("---\nid: : :\n  bad\n---\nbody\n")


def test_unterminated_frontmatter_raises():
    with pytest.raises(FrontmatterError):
        parse_document("---\nid: X\nno closing fence\n")


def test_closing_fence_at_eof_with_or_without_newline():
    for text in ("---\nid: X\n---", "---\nid: X\n---\n"):
        doc = parse_document(text)
        assert doc.frontmatter["id"] == "X"
        assert doc.body == ""


# Guard: extra-spaced field + tz timestamp; a mis-detecting snapshot would re-dump.
def test_unchanged_frontmatter_emits_raw_bytes_despite_reformatting():
    text = "---\nid: X\ncreated: 2026-07-21T16:40:00Z\nweird:     spaced value\n---\nold\n"
    doc = parse_document(text)
    doc.body = "new\n"
    out = render_document(doc)
    assert out == "---\nid: X\ncreated: 2026-07-21T16:40:00Z\nweird:     spaced value\n---\nnew\n"


def test_returns_document_dataclass():
    doc = parse_document(SPEC_EXAMPLE)
    assert isinstance(doc, Document)
    assert doc.frontmatter["id"] == "01J9F3ZK7QABCDEFGHJKMNPQRS"
    assert doc.body == "Free-form markdown body with [[wikilinks]].\n"
