import threading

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


# --- issue #112: ruamel YAML objects are stateful. Sharing one across threads
# interleaves the emitter (EmitterError), and because dump_all sets _output /
# _context_manager before serializing and clears them only on the success path,
# any failed dump leaves the object poisoned -- every later dump then silently
# emits "" into the previous call's stream, i.e. writes empty frontmatter.


def _doc(i: int) -> Document:
    return new_document(
        {"id": f"01J9F3ZK7Q{i:06d}", "category": "paper", "title": f"Doc {i}",
         "tags": [f"t{i}", "shared"], "projects": ["alpha", "beta"]},
        f"Body {i}.\n",
    )


def test_concurrent_render_and_parse_never_corrupts_or_raises():
    """8 threads x 100 render+parse cycles must all produce correct documents."""
    errors: list[str] = []
    bad: list[str] = []
    barrier = threading.Barrier(8)

    def worker(tid: int) -> None:
        barrier.wait()  # release all threads together to maximise interleaving
        for i in range(100):
            n = tid * 1000 + i
            try:
                text = render_document(_doc(n))
                got = parse_document(text)
            except Exception as exc:  # noqa: BLE001 - any failure is the bug
                errors.append(f"{type(exc).__name__}: {exc}")
                return
            if got.frontmatter.get("id") != f"01J9F3ZK7Q{n:06d}" or got.body != f"Body {n}.\n":
                bad.append(text)
                return

    threads = [threading.Thread(target=worker, args=(t,)) for t in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == [], f"{len(errors)} concurrent failures, first: {errors[0]}"
    assert bad == [], f"{len(bad)} corrupted renders, first: {bad[0]!r}"


def test_failed_render_does_not_poison_later_renders():
    """A dump that raises must not leave state that breaks or empties the next dump."""
    poison = new_document({"id": "X"}, "body\n")
    poison.frontmatter["unrepresentable"] = object()
    with pytest.raises(Exception):  # noqa: B017 - ruamel RepresenterError
        render_document(poison)

    assert render_document(_doc(1)) == (
        "---\nid: 01J9F3ZK7Q000001\ncategory: paper\ntitle: Doc 1\n"
        "tags:\n- t1\n- shared\nprojects:\n- alpha\n- beta\n---\nBody 1.\n"
    )


def test_failed_parse_does_not_poison_later_parses():
    """parse_document dumps a change-detection baseline; a failure must not leak state."""
    with pytest.raises(FrontmatterError):
        parse_document("---\nid: [unclosed\n---\nbody\n")
    assert render_document(parse_document(SPEC_EXAMPLE)) == SPEC_EXAMPLE
