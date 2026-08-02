import json
import logging
import re
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
from mem.errors import MemError, NotFoundError, RevisionMismatchError, StorageConflictError
from mem.frontmatter import parse_document
from mem.service import MemService
from mem.storage import StoredContent
from mem.vault import Vault

from mem_notion.artifacts import notion_filename
from mem_notion.backend import (
    DEFAULT_HIDDEN_PROPERTIES,
    STANDARD_PROPERTIES,
    NotionStorageBackend,
    _admission,
    _isolate_upload_images,
    _unwrap_paragraphs,
    normalize_markdown,
)
from mem_notion.client import NotionClient
from mem_notion.schema import CATEGORY_ICONS

CONTENT = "---\nid: 01A\ncategory: paper\ntitle: Test\n---\nbody\n"


def test_normalize_notion_tab_indented_frontmatter():
    content = "---\nid: 01A\nprovenance:\n\twriter: integration\n---\nbody"
    normalized = normalize_markdown(content)
    assert "\n  writer: integration" in normalized
    assert parse_document(normalized).frontmatter["provenance"]["writer"] == "integration"


def test_normalize_notion_escaped_managed_comment_markers():
    escaped = (
        r"\<!-- mem\:project-narrative\:start --\>" "\nNarrative\n"
        r"\<!-- mem\:project-narrative\:end --\>"
    )
    assert normalize_markdown(escaped) == (
        "<!-- mem:project-narrative:start -->\nNarrative\n"
        "<!-- mem:project-narrative:end -->"
    )


def test_normalize_notion_escaped_yaml_flow_map():
    content = (
        "---\nid: 01A\nrelations:\n"
        r"- \{type: references, target: 01B\}" "\n---\nbody"
    )
    normalized = normalize_markdown(content)
    assert parse_document(normalized).frontmatter["relations"] == [
        {"type": "references", "target": "01B"}
    ]


def test_normalize_notion_linkified_url_in_nested_frontmatter():
    link = "[https://arxiv.org/pdf/1706.03762](https://arxiv.org/pdf/1706.03762)"
    content = f"---\nid: 01A\npaper:\n  source_url: {link}\n---\nbody"

    normalized = normalize_markdown(content)

    assert (
        parse_document(normalized).frontmatter["paper"]["source_url"]
        == "https://arxiv.org/pdf/1706.03762"
    )


def test_normalize_notion_autolinked_logical_paths_and_artifact_uris():
    content = (
        "---\nid: 01A\n"
        "paper:\n"
        "  path: [seed-1706-03762.md](http://seed-1706-03762.md)\n"
        "artifacts:\n"
        "  - id: source-pdf\n"
        "    uri: artifact:papers/[seed-1706-03762.md]"
        "(http://seed-1706-03762.md)::source-pdf\n"
        "  - id: full-text\n"
        "    uri: artifact:papers/[seed-1706-03762.md]"
        "(http://seed-1706-03762.md)::[full-text.md](http://full-text.md)\n"
        "---\nbody"
    )

    frontmatter = parse_document(normalize_markdown(content)).frontmatter

    assert frontmatter["paper"]["path"] == "seed-1706-03762.md"
    assert (
        frontmatter["artifacts"][0]["uri"]
        == "artifact:papers/seed-1706-03762.md::source-pdf"
    )
    assert (
        frontmatter["artifacts"][1]["uri"]
        == "artifact:papers/seed-1706-03762.md::full-text.md"
    )


def test_normalize_notion_preserves_intentional_markdown_link_scalar():
    link = "[paper website](https://example.test/paper)"
    content = f"---\nid: 01A\npaper:\n  note: {link}\n---\nbody"

    frontmatter = parse_document(normalize_markdown(content)).frontmatter

    assert frontmatter["paper"]["note"] == link


ESCAPED_PROSE = (
    r"a speedup of \>=1\.5x from 32-\>4 layers \+ a fused kernel\, "
    r"see \#141 and notes\/perf\.md"
)


def test_normalize_strips_inert_notion_escapes_from_prose():
    assert normalize_markdown(f"{ESCAPED_PROSE}\n") == (
        "a speedup of >=1.5x from 32->4 layers + a fused kernel, "
        "see #141 and notes/perf.md\n"
    )


def test_normalize_keeps_notion_escapes_inside_code_spans_and_fences():
    fenced = "```python\nif a \\>= b:\n    x = 32-\\>4\n```\n"
    assert normalize_markdown(fenced) == fenced
    span = "run `mask \\>= 1` before the kernel\\.\n"
    assert normalize_markdown(span) == "run `mask \\>= 1` before the kernel.\n"


@pytest.mark.parametrize(
    "line",
    [
        r"\- not a bullet",
        r"\+ not a bullet either",
        r"\> not a block quote",
        r"\# not a heading",
        r"1\. not an ordered list",
        r"> \- not a nested bullet",
        r"- \# not a heading in a list item",
    ],
)
def test_normalize_keeps_escapes_that_would_otherwise_open_a_block(line):
    assert normalize_markdown(f"{line}\n") == f"{line}\n"


@pytest.mark.parametrize(
    "line",
    [
        r"a \*not emphasis\* and \_not emphasis\_ either",
        r"an \[unlinked label\] and a \!\[non-image\]\(x\)",
        r"a literal backslash \\ and a \~\~kept\~\~ \| pipe",
        r'an <span id="f1"></span> tag and \>= after it',
        r"a \$math\$ span, \%\%comment\%\%, and \=\=highlight\=\=",
    ],
)
def test_normalize_keeps_load_bearing_inline_escapes(line):
    assert normalize_markdown(f"{line}\n") == f"{line}\n"


def test_normalize_escape_stripping_is_idempotent():
    echoed = (
        f"# Perf\n{ESCAPED_PROSE}\n\n\\- not a bullet, ratio 3\\.5\n\n"
        "```\nliteral \\>= stays\n```\n\n`inline \\-\\> stays` but this \\-\\> goes\\.\n"
        "a \\\\\\>= double backslash and \\*emphasis\\*\n"
    )
    once = normalize_markdown(echoed)
    assert normalize_markdown(once) == once
    assert "this -> goes." in once


def test_properties_are_complete_and_large_manifest_is_lossless(vault, notion_env):
    store = backend(vault, lambda request: httpx.Response(200, json={}))
    content = CONTENT.replace(
        "title: Test",
        "title: Test\nstatus: reviewed\ncreated: 2026-01-01T00:00:00Z\n"
        "updated: 2026-01-02T00:00:00Z\n"
        "provenance: {writer: agent, source: import}\nnotes: " + "x" * 4500,
    )
    _, properties = store._properties(content, "revision", ref="papers/test.md")
    assert properties["Status"]["select"]["name"] == "reviewed"
    assert properties["Created"]["date"]["start"].startswith("2026-01-01")
    assert properties["Writer"]["rich_text"][0]["text"]["content"] == "agent"
    chunks = properties["Mem Manifest"]["rich_text"]
    manifest = json.loads("".join(chunk["text"]["content"] for chunk in chunks))
    assert manifest["notes"] == "x" * 4500
    assert len(chunks) >= 3


def test_multi_project_experiment_fields_round_trip_through_native_properties(
    vault, notion_env
):
    store = backend(vault, lambda request: httpx.Response(200, json={}))
    store.state["categories"].update(
        {"project": "project-source", "experiment": "experiment-source"}
    )
    store.state["pages"]["projects/compiler.md"] = {
        "page_id": "project-page",
        "category": "project",
        "properties": {
            "Project Key": {
                "rich_text": [{"text": {"content": "compiler"}}]
            }
        },
    }
    content = (
        "---\nid: 01E\ncategory: experiment\ntitle: Ablation\n"
        "projects: [compiler, systems]\nstatus: running\noutcome: inconclusive\n"
        "estimated_gpu_hours: 0\nestimated_impact: high\n"
        "created: 2026-07-28T00:00:00Z\nupdated: 2026-07-28T00:00:00Z\n"
        "---\nresults\n"
    )

    _, properties = store._properties(content, "revision", ref="experiments/a.md")
    assert properties["Projects"]["relation"] == [{"id": "project-page"}]
    assert properties["Est. GPU hours"] == {"number": 0.0}
    assert properties["Est. impact"]["select"]["name"] == "high"

    canonical = parse_document(
        store._canonical_content("results\n", properties, ref="experiments/a.md")
    )
    assert canonical.frontmatter["projects"] == ["compiler", "systems"]
    assert canonical.frontmatter["estimated_gpu_hours"] == 0.0
    assert canonical.frontmatter["outcome"] == "inconclusive"


def notionize(markdown: str) -> str:
    """Echo Markdown the way Notion does: tables become HTML, blank lines go."""
    out, table = [], []

    def flush():
        if table:
            out.append('<table header-row="true">\n' + "\n".join(table) + "\n</table>")
            table.clear()

    for line in markdown.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if not line.startswith("|"):
            flush()
            out.extend([line] if line.strip() else [])
        elif not all(set(cell) <= set("-: ") for cell in cells):
            table.append("<tr>\n" + "\n".join(f"<td>{c}</td>" for c in cells) + "\n</tr>")
    flush()
    return "\n".join(out)


class NotionMock:
    def __init__(self, transform=None, truncated=False):
        self.pages = {}
        self.properties = {}
        self.created_databases = 0
        self.view_properties = []
        self.image_captions = []
        self.calls = []
        self.transform = transform or (lambda markdown: markdown)
        self.truncated = truncated

    def page(self, page_id):
        """Every page write is answered with the page Notion stored."""
        return {"id": page_id, "properties": self.properties[page_id]}

    def __call__(self, request):
        path = request.url.path
        self.calls.append((request.method, path))
        body = json.loads(request.content) if request.content else {}
        if path == "/v1/databases":
            self.created_databases += 1
            assert body["initial_data_source"]["properties"]["Mem ID"] == {"rich_text": {}}
            return httpx.Response(
                200, json={"id": "database-paper", "data_sources": [{"id": "source-paper"}]}
            )
        if path == "/v1/views" and request.method == "GET":
            assert request.url.params["database_id"] == "database-paper"
            return httpx.Response(
                200,
                json={
                    "results": [{"object": "view", "id": "view-paper"}],
                    "has_more": False,
                    "next_cursor": None,
                },
            )
        if path == "/v1/views/view-paper" and request.method == "PATCH":
            assert body["configuration"]["type"] == "table"
            self.view_properties = body["configuration"]["properties"]
            return httpx.Response(200, json={"id": "view-paper", "type": "table"})
        if path == "/v1/pages" and request.method == "POST":
            assert body["parent"]["data_source_id"] == "source-paper"
            self.pages["page-1"] = self.transform(body["markdown"])
            self.properties["page-1"] = body["properties"]
            return httpx.Response(200, json=self.page("page-1"))
        if path == "/v1/pages/page-1/markdown" and request.method == "GET":
            page = {"markdown": self.pages["page-1"], "truncated": self.truncated}
            return httpx.Response(200, json=page)
        if path == "/v1/pages/page-1/markdown":
            if body["type"] == "update_content":
                update = body["update_content"]["content_updates"][0]
                self.pages["page-1"] = self.pages["page-1"].replace(
                    update["old_str"], update["new_str"]
                )
            else:
                self.pages["page-1"] = self.transform(body["replace_content"]["new_str"])
            return httpx.Response(200, json={"markdown": self.pages["page-1"]})
        if path == "/v1/blocks/page-1/children" and request.method == "GET":
            return httpx.Response(
                200, json={"results": [], "has_more": False, "next_cursor": None}
            )
        if path == "/v1/blocks/page-1/children":
            self.image_captions = [
                "".join(part["text"]["content"] for part in child["image"]["caption"])
                for child in body["children"]
            ]
            return httpx.Response(200, json={"results": []})
        if path == "/v1/pages/page-1" and request.method == "GET":
            return httpx.Response(200, json=self.page("page-1"))
        if path == "/v1/pages/page-1":
            if body.get("in_trash"):
                del self.pages["page-1"]
            self.properties["page-1"] = body.get("properties", self.properties["page-1"])
            return httpx.Response(200, json=self.page("page-1"))
        raise AssertionError(f"unexpected request {request.method} {path}")


def backend(vault, handler, **kwargs):
    http = httpx.Client(transport=httpx.MockTransport(handler))
    return NotionStorageBackend(vault, client=NotionClient("x", client=http), **kwargs)


def test_crud_contract_and_direct_edits_are_authoritative(vault, notion_env):
    mock = NotionMock()
    store = backend(vault, mock)
    created = store.create("papers/test.md", CONTENT)
    assert store.read(created.ref).content == CONTENT
    assert not mock.pages["page-1"].startswith("---")
    assert mock.pages["page-1"] == "body\n"
    assert mock.created_databases == 2  # Projects is provisioned first.
    visibility = {
        item["property_id"]: item["visible"] for item in mock.view_properties
    }
    assert {name for name, visible in visibility.items() if not visible} == set(
        DEFAULT_HIDDEN_PROPERTIES
    )
    assert visibility["Title"] is True
    assert store.state["configured_views"]["paper"] == "view-paper"

    updated = store.update(created.ref, {"title": "Changed"}, created.revision)
    assert "title: Changed" in updated.content
    with pytest.raises(RevisionMismatchError):
        store.replace(created.ref, CONTENT, created.revision)

    mock.pages["page-1"] = updated.content + "direct edit"
    with pytest.raises(RevisionMismatchError):
        store.replace(created.ref, CONTENT, updated.revision)

    direct = store.read(created.ref)
    assert direct.content.endswith("direct edit")
    store.delete(created.ref, direct.revision)
    with pytest.raises(NotFoundError):
        store.read(created.ref)


def test_write_costs_one_page_read_and_settles_from_the_write_responses(
    vault, notion_env
):
    """Every Notion call a save makes, and why. Call volume sets the throughput
    ceiling at 3 requests per second, so each one has to earn its place."""
    mock = NotionMock()
    store = backend(vault, mock)

    mock.calls.clear()
    created = store.create("papers/test.md", CONTENT)
    assert [call for call in mock.calls if "/pages" in call[1]] == [
        ("POST", "/v1/pages"),                    # the create, echoing properties
        ("GET", "/v1/pages/page-1/markdown"),     # Notion canonicalizes Markdown
    ]

    mock.calls.clear()
    updated = store.replace(created.ref, CONTENT + "more\n", created.revision)
    assert mock.calls == [
        ("GET", "/v1/pages/page-1/markdown"),     # _check: live body ...
        ("GET", "/v1/pages/page-1"),              # ... and live properties
        ("PATCH", "/v1/pages/page-1/markdown"),   # the write
        ("GET", "/v1/pages/page-1/markdown"),     # post-write interference check
        ("PATCH", "/v1/pages/page-1"),            # properties, echoing the page
    ]
    # The settled revision is the one the next read reports, without a read.
    assert store.read(created.ref).revision == updated.revision
    assert store.read(created.ref).content == updated.content

    # Appended uploads are the one thing no earlier response can account for,
    # so that case buys its settle read back -- and pays for what it asserts.
    store.state["pages"][created.ref]["inline_images"] = [
        {"name": "inline.png", "caption": "inline.png", "upload_id": "upload-1"}
    ]
    mock.calls.clear()
    store.replace(
        created.ref,
        f"{updated.content}\n\n![inline test](notion-upload://upload-1)\n",
        updated.revision,
    )
    assert mock.calls.count(("GET", "/v1/pages/page-1/markdown")) == 3
    assert ("PATCH", "/v1/blocks/page-1/children") in mock.calls


def test_update_does_not_re_read_what_its_own_check_just_read(vault, notion_env):
    """``update`` checks the revision, then hands the same lock hold to the
    write. Nothing goes out to Notion in between, so re-checking would only
    re-read the revision that check produced."""
    mock = NotionMock()
    store = backend(vault, mock)
    created = store.create("papers/test.md", CONTENT)

    mock.calls.clear()
    updated = store.update(created.ref, {"title": "Changed"}, created.revision)

    assert mock.calls.count(("GET", "/v1/pages/page-1/markdown")) == 2
    assert mock.calls.count(("GET", "/v1/pages/page-1")) == 1
    assert "title: Changed" in updated.content
    assert store.read(created.ref).revision == updated.revision


def test_inline_image_append_reports_whether_it_changed_the_page(vault, notion_env):
    """The settle read after appending images is only worth paying for when
    something was appended -- uploads are the one thing the PATCH echo misses."""
    store = backend(vault, lambda request: httpx.Response(200, json={}))
    store.state["pages"]["papers/p.md"] = {"page_id": "page-1", "inline_images": []}

    assert store._append_inline_images("papers/p.md", "body") is False

    store.state["pages"]["papers/p.md"]["inline_images"] = [
        {"name": "f.png", "caption": "F", "upload_id": "upload-1"}
    ]
    store.client = SimpleNamespace(
        paginate=lambda *args, **kwargs: iter([]),
        request=lambda *args, **kwargs: None,
    )
    assert store._append_inline_images("papers/p.md", "body") is True


TABLE_BODY = (
    "## A\n| col1 | col2 |\n| --- | --- |\n| a1 | a2 |\n| b1 | b2 |\n"
    "## B\ntail paragraph after the table\n"
)
TABLE_CONTENT = f"---\nid: 01T\ncategory: note\ntitle: Tables\n---\n{TABLE_BODY}"


def test_notion_html_table_readback_is_restored_to_a_pipe_table():
    echoed = (
        '## A\n<table header-row="true">\n<tr>\n<td>col1</td>\n<td>col2</td>\n</tr>\n'
        "<tr>\n<td>a1</td>\n<td>a2</td>\n</tr>\n</table>\n## B\ntail\n"
    )
    assert normalize_markdown(echoed) == (
        "## A\n| col1 | col2 |\n| --- | --- |\n| a1 | a2 |\n## B\ntail\n"
    )


def test_html_table_inside_a_code_fence_is_left_alone():
    fenced = '```html\n<table header-row="true">\n<tr>\n<td>x</td>\n</tr>\n</table>\n```\n'
    assert normalize_markdown(fenced) == fenced


def test_table_and_everything_after_it_round_trip_through_notion(vault, notion_env):
    store = backend(vault, NotionMock(transform=notionize))

    created = store.create("notes/tables.md", TABLE_CONTENT)

    assert created.content == TABLE_CONTENT.rstrip()
    assert store.read(created.ref).content == TABLE_CONTENT.rstrip()


def escaping(markdown: str) -> str:
    """Echo Markdown the way Notion does: escape punctuation it need not."""
    return re.sub(r"(?<=[^\n\\])(?P<char>[-+.>])", r"\\\g<char>", markdown)


ESCAPE_BODY = (
    "## Result\n"
    "A speedup of >=1.5x follows from 32->4 layers.\n"
    "\n"
    "\\- not a bullet, and the ratio 3.5 holds.\n"
)
ESCAPE_CONTENT = f"---\nid: 01E\ncategory: note\ntitle: Escapes\n---\n{ESCAPE_BODY}"


def test_notion_punctuation_escapes_do_not_survive_the_round_trip(vault, notion_env):
    store = backend(vault, NotionMock(transform=escaping))

    created = store.create("notes/escapes.md", ESCAPE_CONTENT)

    assert created.content == ESCAPE_CONTENT
    assert store.read(created.ref).content == ESCAPE_CONTENT
    rewritten = store.replace(created.ref, created.content, created.revision)
    assert rewritten.content == ESCAPE_CONTENT


def splitting(markdown: str) -> str:
    """Echo Markdown the way Notion does: a page is a list of annotated runs
    and every run carries its own emphasis markers, so an emphasised span that
    holds inline code comes back split at each code boundary. Verified live
    against the Markdown API: ``**a `x` b**`` -> ``**a ****`x`**** b**``."""

    def split(match: re.Match[str]) -> str:
        marks, body = match.group("marks"), match.group("body")
        parts = [part for part in re.split(r"(`[^`*\n]+`)", body) if part]
        return marks + (marks * 2).join(parts) + marks

    # Emphasis whose body carries no marker of its own, holding a code span
    # that carries none either -- enough for the shapes under test, and it
    # leaves an already-split echo alone, as Notion's own second echo does.
    return re.sub(
        r"(?<!\*)(?P<marks>\*{1,3})(?!\*)"
        r"(?P<body>[^*\n]*`[^`*\n]+`[^*\n]*)(?P=marks)(?!\*)",
        split,
        markdown,
    )


EMPHASIS_BODY = (
    "## Setup\n"
    "We set **`V=16`, `d=64`** and keep **the `mask` flag** on.\n"
    "\n"
    "A bare **`V=16`** and an italic *`d=64` head* stay put.\n"
)
EMPHASIS_CONTENT = f"---\nid: 01M\ncategory: note\ntitle: Emphasis\n---\n{EMPHASIS_BODY}"


def test_normalize_rejoins_emphasis_notion_split_at_a_code_span():
    echoed = "We set **`V=16`****, ****`d=64`** and keep **the ****`mask`**** flag** on.\n"
    assert normalize_markdown(echoed) == (
        "We set **`V=16`, `d=64`** and keep **the `mask` flag** on.\n"
    )


@pytest.mark.parametrize(
    ("echoed", "restored"),
    [
        ("*`x`** tail*", "*`x` tail*"),
        ("**`x`**** tail**", "**`x` tail**"),
        ("***`x`****** tail***", "***`x` tail***"),
        ("_`x`__ tail_", "_`x` tail_"),
        ("__`x`____ tail__", "__`x` tail__"),
        ("**head ****`x`**", "**head `x`**"),
        ("**`x`****`y`**", "**`x``y`**"),
    ],
)
def test_normalize_rejoins_every_emphasis_width_split_at_a_code_span(echoed, restored):
    assert normalize_markdown(f"{echoed}\n") == f"{restored}\n"


@pytest.mark.parametrize(
    "line",
    [
        "a bare **`V=16`** span",
        "an italic *`V=16`* span",
        "an underscored __`V=16`__ span",
        "**bold** then `code` then **more bold**",
        "prose *emphasis* with `code` apart",
        "a `code span with **** inside` it",
        "an identifier attn_mask_v2 next to `code`",
        "*`x`**bold** unbalanced tail",  # halving this would corrupt it
    ],
)
def test_normalize_leaves_emphasis_notion_did_not_split(line):
    assert normalize_markdown(f"{line}\n") == f"{line}\n"


def test_normalize_leaves_split_looking_emphasis_inside_a_fence():
    fenced = "```md\n**a ****`x`**** b**\n```\n"
    assert normalize_markdown(fenced) == fenced


def test_normalize_emphasis_rejoin_is_idempotent():
    once = normalize_markdown(splitting(EMPHASIS_BODY))
    assert normalize_markdown(once) == once
    assert once == EMPHASIS_BODY


def test_emphasis_around_inline_code_survives_the_round_trip(vault, notion_env):
    store = backend(vault, NotionMock(transform=splitting))

    created = store.create("notes/emphasis.md", EMPHASIS_CONTENT)

    assert created.content == EMPHASIS_CONTENT
    assert store.read(created.ref).content == EMPHASIS_CONTENT
    rewritten = store.replace(created.ref, created.content, created.revision)
    assert rewritten.content == EMPHASIS_CONTENT


def test_section_appended_after_a_table_survives_the_write(vault, notion_env):
    store = backend(vault, NotionMock(transform=notionize))
    created = store.create("notes/tables.md", TABLE_CONTENT)

    appended = f"{created.content}\n## Relevance\nwhy it matters\n"
    updated = store.replace(created.ref, appended, created.revision)

    assert updated.content == appended.rstrip()
    assert "| b1 | b2 |" in updated.content


def test_write_fails_loudly_when_notion_drops_content_after_a_table(vault, notion_env):
    def truncate_at_table(markdown: str) -> str:
        echoed = notionize(markdown)
        return echoed[: echoed.index("<td>b1</td>")].rstrip()

    store = backend(vault, NotionMock(transform=truncate_at_table))

    with pytest.raises(MemError) as excinfo:
        store.create("notes/tables.md", TABLE_CONTENT)
    message = str(excinfo.value)
    assert "table" in message and "B" in message


def test_truncated_markdown_response_is_never_stored_as_canonical(vault, notion_env):
    mock = NotionMock(transform=notionize)
    store = backend(vault, mock)
    created = store.create("notes/tables.md", TABLE_CONTENT)
    mock.truncated = True

    with pytest.raises(MemError, match="truncated"):
        store.read(created.ref)


def test_project_updates_only_managed_narrative_and_defers_dashboard_retry(
    vault, notion_env
):
    mock = NotionMock()
    store = backend(vault, mock)
    content = (
        "---\nid: 01PROJECT\ncategory: project\ntitle: Compiler\n"
        "project_key: compiler\nstatus: active\n"
        "created: 2026-07-28T00:00:00Z\nupdated: 2026-07-28T00:00:00Z\n"
        "---\nOld narrative.\n"
    )
    created = store.create("projects/compiler.md", content)
    mock.pages["page-1"] += "\n\n## Running now\n<database data-source-url=\"x\" />"

    replacement = content.replace("Old narrative.", "New narrative.")
    updated = store.replace(created.ref, replacement, created.revision)

    assert "New narrative." in updated.content
    assert "Old narrative." not in updated.content
    assert "<database data-source-url=\"x\" />" in mock.pages["page-1"]
    assert store.state["pending_presentation"]["projects/compiler.md"][
        "project_key"
    ] == "compiler"


def presentation_handler(requests, *, existing_containers=(), existing_tabs=()):
    """Mock Notion for a presentation rebuild, numbering created IDs in order."""

    def handler(request):
        requests.append(request)
        path = request.url.path
        if request.method == "GET":
            if path.endswith("/markdown"):
                return httpx.Response(
                    200, json={"markdown": "Human introduction.", "truncated": False}
                )
            if path == "/v1/views":
                return httpx.Response(
                    200,
                    json={
                        "results": [{"id": f"tab-{i}"} for i, _ in enumerate(existing_tabs)],
                        "has_more": False,
                    },
                )
            if path.startswith("/v1/views/"):
                index = int(path.rsplit("-", 1)[-1])
                return httpx.Response(200, json={"name": existing_tabs[index]})
            if path.endswith("/children"):
                return httpx.Response(
                    200,
                    json={
                        "results": [
                            {"id": container, "type": "child_database"}
                            for container in existing_containers
                        ]
                        + [{"id": "human-block", "type": "paragraph"}],
                        "has_more": False,
                    },
                )
            return httpx.Response(
                200,
                json={"properties": {"Status": {"id": "status-id", "type": "select"}}},
            )
        sequence = len(requests)
        if path.endswith("/query"):
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "project-page",
                            "properties": {
                                "Project Key": {
                                    "type": "rich_text",
                                    "rich_text": [{"text": {"content": "compiler"}}],
                                }
                            },
                        }
                    ],
                    "has_more": False,
                },
            )
        if path == "/v1/views":
            return httpx.Response(
                200,
                json={
                    "id": f"view-{sequence}",
                    "parent": {"database_id": f"container-{sequence}"},
                },
            )
        if path.endswith("/children"):
            return httpx.Response(200, json={"results": [{"id": f"block-{sequence}"}]})
        return httpx.Response(200, json={"id": f"managed-{sequence}"})

    return handler


def _presentation_store(vault, requests, **kwargs):
    store = backend(vault, presentation_handler(requests, **kwargs))
    store.state["categories"].update(
        {"project": "project-source", "experiment": "experiment-source"}
    )
    return store


def test_presentation_frames_every_view_with_a_named_container(vault, notion_env):
    requests = []
    store = _presentation_store(vault, requests)

    report = store.reconcile_presentation()

    assert "home.intro" in report["created"]
    assert "home.view.needs-input" in report["created"]
    labels = [
        json.loads(request.content)
        for request in requests
        if "/v1/databases/container-" in request.url.path
    ]
    titles = [label["title"][0]["text"]["content"] for label in labels]
    # Never the braille blank that made Notion fall back to the source name.
    assert "Needs your decision" in titles
    assert "\u2800" not in titles
    # Notion keeps description on the shared data source, so containers never
    # set one — a per-block caption would overwrite every sibling's.
    assert all("description" not in label for label in labels)
    icons = {
        json.loads(request.content)["icon"]["emoji"]
        for request in requests
        if "/v1/databases/container-" in request.url.path
    }
    assert CATEGORY_ICONS["experiment"] in icons
    assert CATEGORY_ICONS["project"] in icons


def test_presentation_threads_positions_so_the_layout_lands_above_the_page(
    vault, notion_env
):
    requests = []
    store = _presentation_store(vault, requests)

    store.reconcile_presentation()

    appends = [
        json.loads(request.content)
        for request in requests
        if request.method == "PATCH" and request.url.path.endswith("/children")
    ]
    assert appends[0]["position"] == {"type": "start"}
    assert appends[1]["position"]["type"] == "after_block"
    views = [
        json.loads(request.content)
        for request in requests
        if request.url.path == "/v1/views" and request.method == "POST"
    ]
    assert views[0]["create_database"]["position"]["type"] == "after_block"


def test_a_retried_tab_create_does_not_duplicate_the_tab(vault, notion_env):
    """POST /views is not idempotent and the client retries; names must be unique."""
    requests = []
    store = _presentation_store(vault, requests, existing_tabs=("Recently landed",))

    store.reconcile_presentation()

    created_tabs = [
        json.loads(request.content)["name"]
        for request in requests
        if request.url.path == "/v1/views" and request.method == "POST"
        and "database_id" in json.loads(request.content)
    ]
    assert "Recently landed" not in created_tabs
    assert "Inbox" in created_tabs


def test_presentation_sweeps_stale_containers_then_stops_rebuilding(vault, notion_env):
    requests = []
    store = _presentation_store(vault, requests, existing_containers=("stale-1", "stale-2"))

    store.reconcile_presentation()

    deleted = {
        request.url.path
        for request in requests
        if request.method == "DELETE"
    }
    assert "/v1/blocks/stale-1" in deleted
    assert "/v1/blocks/stale-2" in deleted
    # A human paragraph on the page is never touched.
    assert "/v1/blocks/human-block" not in deleted

    settled = len(requests)
    assert store.reconcile_presentation().get("unchanged") is True
    after = requests[settled:]
    assert not [r for r in after if r.url.path == "/v1/views" and r.method == "POST"]
    assert not [r for r in after if r.method == "PATCH" and r.url.path.endswith("/children")]
    assert not [r for r in after if r.method == "DELETE"]


def test_retires_only_state_owned_dashboard_containers(vault, notion_env):
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path.endswith("/pages/test-parent/markdown"):
            return httpx.Response(
                200,
                json={
                    "markdown": (
                        "<!-- mem:home-navigation:start -->\n"
                        "## Quick navigation\n"
                        "<!-- mem:home-navigation:end -->"
                    ),
                    "truncated": False,
                },
            )
        if request.method == "GET" and "/views/" in request.url.path:
            suffix = request.url.path.rsplit("/", 1)[-1]
            return httpx.Response(
                200,
                json={"parent": {"database_id": f"database-{suffix}"}},
            )
        return httpx.Response(200, json={"id": "updated"})

    store = backend(vault, handler)
    store.state["workspace"] = {
        "version": 1,
        "home_navigation": "old",
        "resources": {
            "page.data": {"id": "data-page", "kind": "page", "version": 1},
            "homepage.dashboard": {"id": "home", "kind": "view", "version": 2},
            "homepage.running": {"id": "run", "kind": "view", "version": 2},
            "project.compiler.dashboard": {
                "id": "project",
                "kind": "view",
                "version": 2,
            },
            "project.compiler.results": {
                "id": "results",
                "kind": "view",
                "version": 2,
            },
        },
    }

    store._retire_managed_dashboards()

    assert store.state["workspace"]["resources"] == {
        "page.data": {"id": "data-page", "kind": "page", "version": 1}
    }
    trashed = [
        json.loads(request.content)
        for request in requests
        if "/databases/" in request.url.path
    ]
    assert trashed == [{"in_trash": True}, {"in_trash": True}]
    assert "home_navigation" not in store.state["workspace"]


PAPER_CONTENT = """---
id: 01P
category: paper
title: Useful Paper
authors: [Ada Lovelace, Grace Hopper]
project: compiler
tags: [ml, systems]
created: 2026-01-01T00:00:00Z
updated: 2026-01-02T00:00:00Z
status: reviewed
paper: {doi: 10/example}
---
<!-- mem:digest:start -->
# Digest

Contribution.
<!-- mem:digest:end -->

<!-- mem:full-text:start -->
# Paper

Full text.
<!-- mem:full-text:end -->

<!-- mem:figures:start -->
![Plot](https://files.test/plot.png)
<!-- mem:figures:end -->
"""


@pytest.mark.parametrize(
    "mode,expected,absent",
    [
        ("collapsed", '## Full text {toggle="true"}', None),
        ("expanded", "## Full text", '## Full text {toggle="true"}'),
        ("omit", None, "Full text."),
    ],
)
def test_paper_page_modes_and_property_round_trip(
    vault, notion_env, mode, expected, absent
):
    vault.config.plugin = {"paper": {"page": {"full_text": mode}}}
    mock = NotionMock()
    store = backend(vault, mock)
    created = store.create("papers/useful.md", PAPER_CONTENT)
    visible = mock.pages["page-1"]
    assert not visible.startswith("---")
    assert "<!-- mem:" not in visible
    assert visible.index("# Digest") < visible.find("Full text.") or mode == "omit"
    if expected is not None:
        assert expected in visible
    if absent is not None:
        assert absent not in visible
    assert '## Figures {toggle="true"}' in visible
    assert "![Plot](https://files.test/plot.png)" in visible

    document = parse_document(store.read(created.ref).content)
    assert document.frontmatter["authors"] == ["Ada Lovelace", "Grace Hopper"]
    assert document.frontmatter["paper"]["doi"] == "10/example"
    assert "<!-- mem:digest:start -->" in document.body
    assert ("Full text." in document.body) is (mode != "omit")
    props = mock.properties["page-1"]
    assert "Ada Lovelace" in props["Authors"]["rich_text"][0]["text"]["content"]
    keys = "".join(item["text"]["content"] for item in props["Project Keys"]["rich_text"])
    assert json.loads(keys) == ["compiler"]
    assert props["Projects"]["relation"] == []


def test_uploaded_figures_fill_inline_blocks_and_append_gallery(vault, notion_env):
    store = backend(vault, lambda request: httpx.Response(200, json={}))
    store.state["pages"]["papers/p.md"] = {
        "page_id": "page-1",
        "inline_images": [
            {"name": "first.png", "caption": "First", "upload_id": "upload-1"},
            {"name": "second.png", "caption": "Second", "upload_id": "upload-2"},
        ],
    }
    children = {
        "page-1": [
            {
                "id": "full-text-heading",
                "type": "heading_2",
                "has_children": True,
                "heading_2": {"rich_text": [{"plain_text": "Full text"}]},
            },
            {
                "id": "figures-heading",
                "type": "heading_2",
                "has_children": True,
                "heading_2": {"rich_text": [{"plain_text": "Figures"}]},
            },
        ],
        "full-text-heading": [
            {
                "id": "inline-1",
                "type": "image",
                "has_children": False,
                "image": {"type": "external", "external": {"url": ""}},
            },
            {
                "id": "inline-2",
                "type": "image",
                "has_children": False,
                "image": {"type": "external", "external": {"url": ""}},
            },
        ],
    }
    requests = []

    def paginate(method, path):
        assert method == "GET"
        parent = path.removeprefix("blocks/").removesuffix("/children")
        return iter(children.get(parent, []))

    def request(method, path, **kwargs):
        requests.append((method, path, kwargs.get("json")))
        return SimpleNamespace()

    store.client = SimpleNamespace(
        paginate=paginate,
        request=request,
    )

    store._append_inline_images(
        "papers/p.md",
        "![Second](notion-upload://upload-2)\n"
        "text\n"
        '<img src="notion-upload://upload-1">',
    )

    assert requests[0][:2] == ("PATCH", "blocks/full-text-heading/children")
    assert requests[0][2]["position"] == {
        "type": "after_block",
        "after_block": {"id": "inline-1"},
    }
    assert (
        requests[0][2]["children"][0]["image"]["file_upload"]["id"] == "upload-2"
    )
    assert requests[1][:2] == ("DELETE", "blocks/inline-1")
    assert requests[2][:2] == ("PATCH", "blocks/full-text-heading/children")
    assert requests[2][2]["position"]["after_block"]["id"] == "inline-2"
    assert (
        requests[2][2]["children"][0]["image"]["file_upload"]["id"] == "upload-1"
    )
    assert requests[3][:2] == ("DELETE", "blocks/inline-2")
    assert requests[4][:2] == ("PATCH", "blocks/figures-heading/children")
    gallery = requests[4][2]["children"]
    assert [child["image"]["file_upload"]["id"] for child in gallery] == [
        "upload-1",
        "upload-2",
    ]


def _inline_slot(block_id):
    return {
        "id": block_id, "type": "image", "has_children": False,
        "image": {"type": "external", "external": {"url": ""}},
    }


def _verbatim_paragraph(block_id, text):
    """A run Notion's Markdown import stored as text instead of parsing it."""
    return {
        "id": block_id, "type": "paragraph", "has_children": False,
        "paragraph": {"rich_text": [{"plain_text": text}]},
    }


def _inline_figure_page(vault, uploads, full_text_children):
    store = backend(vault, lambda request: httpx.Response(200, json={}))
    store.state["pages"]["papers/p.md"] = {
        "page_id": "page-1",
        "inline_images": [
            {"name": f"{upload}.png", "caption": upload, "upload_id": upload}
            for upload in uploads
        ],
    }
    children = {
        "page-1": [{
            "id": "full-text-heading", "type": "heading_2", "has_children": True,
            "heading_2": {"rich_text": [{"plain_text": "Full text"}]},
        }],
        "full-text-heading": full_text_children,
    }
    requests = []
    store.client = SimpleNamespace(
        paginate=lambda method, path: iter(
            children.get(path.removeprefix("blocks/").removesuffix("/children"), [])
        ),
        request=lambda method, path, **kwargs: (
            requests.append((method, path, kwargs.get("json"))) or SimpleNamespace()
        ),
    )
    return store, requests


def test_reference_notion_kept_as_text_still_pairs_slots_with_their_uploads(
    vault, notion_env
):
    """Notion imports some runs of a long body verbatim into a single paragraph,
    and an ``![](notion-upload://...)`` inside such a run stays literal text
    instead of becoming an image block. Those references are neither lost nor
    misplaced, so the page must still be written -- and the slots Notion *did*
    render must take the uploads that belong to them, not the ones shifted in
    by the references it kept as text (issue #142)."""
    store, requests = _inline_figure_page(
        vault,
        ["upload-1", "upload-2", "upload-3", "upload-4"],
        [
            _inline_slot("inline-1"),
            _verbatim_paragraph(
                "verbatim",
                "prose\n![](notion-upload://upload-2)\nmore prose\n"
                "![](notion-upload://upload-3)\ntail",
            ),
            _inline_slot("inline-2"),
        ],
    )

    store._append_inline_images(
        "papers/p.md",
        "\n".join(f"![](notion-upload://upload-{index})" for index in range(1, 5)),
    )

    placed = [
        (path, payload["children"][0]["image"]["file_upload"]["id"],
         payload["position"]["after_block"]["id"])
        for method, path, payload in requests
        if method == "PATCH" and "position" in (payload or {})
    ]
    assert placed == [
        ("blocks/full-text-heading/children", "upload-1", "inline-1"),
        ("blocks/full-text-heading/children", "upload-4", "inline-2"),
    ]
    # every upload still reaches the reader through the gallery
    gallery = requests[-1][2]["children"]
    assert [child["image"]["file_upload"]["id"] for child in gallery] == [
        "upload-1", "upload-2", "upload-3", "upload-4",
    ]


def test_inline_figure_reference_notion_dropped_fails_loudly(vault, notion_env):
    """A reference that came back as neither a slot nor text is a real drop."""
    store, _ = _inline_figure_page(
        vault, ["upload-1", "upload-2", "upload-3"], [_inline_slot("inline-1")]
    )

    with pytest.raises(MemError, match="1 of 3 inline figure"):
        store._append_inline_images(
            "papers/p.md",
            "\n".join(f"![](notion-upload://upload-{index})" for index in range(1, 4)),
        )


def test_inline_figure_references_out_of_order_fail_loudly(vault, notion_env):
    """The references Notion kept as text carry their upload id, so they anchor
    the positional pairing of the slots around them."""
    store, _ = _inline_figure_page(
        vault,
        ["upload-1", "upload-2"],
        [
            _verbatim_paragraph("verbatim", "prose ![](notion-upload://upload-2)"),
            _inline_slot("inline-1"),
        ],
    )

    with pytest.raises(MemError, match="expected upload-1, found upload-2"):
        store._append_inline_images(
            "papers/p.md",
            "![](notion-upload://upload-1)\n![](notion-upload://upload-2)",
        )


# What Notion answers a children append naming an upload it has expired: they
# live about an hour, so an ingest that died before its figures reached the page
# leaves ids every later write re-sent and was 400ed for. Id redacted (#148).
EXPIRED_UPLOAD_ERROR = {"object": "error", "status": 400, "code": "validation_error",
                        "message": "Invalid file upload ID: 7e6a1c2b-2f2a-4c1e-9f0f-6ab1."}


def _expired_upload_page(vault, *, attached=None, error=EXPIRED_UPLOAD_ERROR):
    """A page whose inline-image state names an upload Notion no longer accepts.
    ``attached`` is its ``Artifact Files``: the paper pipeline attaches every
    figure beside the page, and those bytes outlive the upload itself."""
    appended, uploaded = [], []

    def handler(request):
        path = request.url.path
        if path == "/v1/blocks/page-1/children" and request.method == "PATCH":
            ids = [c["image"]["file_upload"]["id"]
                   for c in json.loads(request.content)["children"]]
            if "upload-expired" in ids:
                return httpx.Response(400, json=error)
            appended.extend(ids)
        elif path == "/v1/pages/page-1":
            files = {"Artifact Files": {"files": attached}} if attached else {}
            return httpx.Response(200, json={"id": "page-1", "properties": files})
        elif path == "/v1/file_uploads":
            uploaded.append(json.loads(request.content)["filename"])
            return httpx.Response(200, json={"id": "upload-fresh"})
        elif path == "/bytes":
            return httpx.Response(200, content=b"\x89PNG\r\n\x1a\nfigure bytes")
        return httpx.Response(200, json={"results": [], "has_more": False})

    store = backend(vault, handler)
    store.state["pages"]["papers/p.md"] = {"page_id": "page-1", "inline_images": [
        {"name": "fig.png", "caption": "Figure 1", "upload_id": "upload-expired"},
        {"name": "live.png", "caption": "Figure 2", "upload_id": "upload-live"},
    ]}
    store._save_state()
    return store, appended, uploaded


def test_expired_inline_upload_is_renewed_from_the_attached_figure_artifact(vault, notion_env):
    """The upload expires; the artifact holding the same bytes does not. The
    fresh id has to be recorded, or the next write re-sends the expired one."""
    store, appended, uploaded = _expired_upload_page(vault, attached=[{
        "name": notion_filename("figures/fig.png"),
        "file": {"url": "https://files.test/bytes"}}])

    assert store._append_inline_images("papers/p.md", "body") is True

    assert (appended, uploaded) == (["upload-fresh", "upload-live"], ["fig.png"])
    saved = json.loads((vault.root / ".mem" / "notion-provider.json").read_text())["pages"]
    assert saved["papers/p.md"]["inline_images"][0]["upload_id"] == "upload-fresh"


def test_expired_inline_upload_without_recoverable_bytes_is_dropped(vault, notion_env, caplog):
    """An ingest that died before attaching the figures leaves nothing to
    re-upload from, and every later write re-sent the ids it left -- so each one
    failed and the entity stayed write-locked. Losing a figure mem can no longer
    place beats never accepting a write again; any other rejection stays loud."""
    store, appended, uploaded = _expired_upload_page(vault)

    with caplog.at_level(logging.WARNING):
        assert store._append_inline_images("papers/p.md", "body") is True

    assert (appended, uploaded) == (["upload-live"], [])
    assert "fig.png" in caplog.text
    store, _, _ = _expired_upload_page(vault, error={
        **EXPIRED_UPLOAD_ERROR, "message": "body failed validation: body.children[0]"})
    with pytest.raises(httpx.HTTPStatusError):
        store._append_inline_images("papers/p.md", "body")


def test_uploaded_figure_urls_restore_to_stable_upload_references(vault, notion_env):
    store = backend(vault, lambda request: httpx.Response(200, json={}))
    store.state["pages"]["papers/p.md"] = {
        "page_id": "page-1",
        "inline_images": [
            {"name": "first.png", "caption": "First", "upload_id": "upload-1"}
        ],
    }

    restored = store._restore_upload_refs(
        "before\n![First](https://signed.notion.test/expiring)\n"
        "![Unmanaged](https://example.test/keep.png)\nafter",
        "papers/p.md",
    )

    assert "![First](notion-upload://upload-1)" in restored
    assert "![Unmanaged](https://example.test/keep.png)" in restored


# The shape Notion serves for an uploaded image block (#111), identifiers
# redacted: the block's caption comes back as the alt text of a Markdown image
# whose URL is an hour-long signed S3 link -- never the alt text that was
# written, which the block replaced, and never a stable address.
LIVE_IMAGE_URL = (
    "https://prod-files-secure.s3.us-west-2.amazonaws.com/"
    "00000000-0000-0000-0000-000000000000/11111111-1111-1111-1111-111111111111/"
    "inline.png?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Date=20260731T204715Z"
    "&X-Amz-Expires=3600&X-Amz-Signature=redacted&X-Amz-SignedHeaders=host"
    "&x-id=GetObject"
)


def _image_client(requests):
    return SimpleNamespace(
        paginate=lambda method, path: iter([]),
        request=lambda method, path, **kwargs: (
            requests.append((method, path, kwargs.get("json"))) or SimpleNamespace()
        ),
    )


def test_inline_image_keeps_the_alt_text_its_author_wrote(vault, notion_env):
    """The caption is the only place a round trip can keep the alt text: the
    ``![alt](notion-upload://...)`` line is replaced by an image block, and
    Notion serves that block's caption back as the alt text. Captioning with
    the upload's filename instead rewrote every ``![alt]`` to ``![file.png]``."""
    store = backend(vault, lambda request: httpx.Response(200, json={}))
    store.state["pages"]["notes/n.md"] = {
        "page_id": "page-1",
        "inline_images": [
            {"name": "inline.png", "caption": "inline.png", "upload_id": "upload-1"}
        ],
    }
    requests = []
    store.client = _image_client(requests)

    store._adopt_inline_alt_text(
        "notes/n.md", "unique live body\n\n![inline test](notion-upload://upload-1)\n"
    )
    store._append_inline_images("notes/n.md", "unique live body")

    caption = requests[0][2]["children"][0]["image"]["caption"]
    assert caption[0]["text"]["content"] == "inline test"
    assert store._restore_upload_refs(
        f"unique live body\n![inline test]({LIVE_IMAGE_URL})", "notes/n.md"
    ) == "unique live body\n![inline test](notion-upload://upload-1)"


def test_repeated_alt_text_leaves_uploads_distinguishable(vault, notion_env):
    """A read maps a caption back to its upload, so two images may never share
    one. Filenames are unique per page; alt text an author repeats is not."""
    store = backend(vault, lambda request: httpx.Response(200, json={}))
    store.state["pages"]["notes/n.md"] = {
        "page_id": "page-1",
        "inline_images": [
            {"name": "first.png", "caption": "first.png", "upload_id": "upload-1"},
            {"name": "second.png", "caption": "second.png", "upload_id": "upload-2"},
        ],
    }

    store._adopt_inline_alt_text(
        "notes/n.md",
        "![figure](notion-upload://upload-1)\n![figure](notion-upload://upload-2)\n",
    )

    assert [image["caption"] for image in store.state["pages"]["notes/n.md"]
            ["inline_images"]] == ["first.png", "second.png"]


def test_replace_captions_inline_images_with_the_alt_text_it_was_given(vault, notion_env):
    """Wiring check: ``replace`` must adopt the alt text before the blocks that
    carry it are (re)created, or the page keeps the previous write's captions."""
    mock = NotionMock()
    store = backend(vault, mock)
    created = store.create("papers/p.md", CONTENT)
    store.state["pages"]["papers/p.md"]["inline_images"] = [
        {"name": "inline.png", "caption": "inline.png", "upload_id": "upload-1"}
    ]

    store.replace(
        created.ref,
        f"{created.content}\n\n![inline test](notion-upload://upload-1)\n",
        created.revision,
    )

    assert mock.image_captions == ["inline test"]


def test_post_write_interference_raises_storage_conflict(vault, notion_env):
    reads = 0

    def handler(request):
        nonlocal reads
        if request.url.path.endswith("/markdown") and request.method == "GET":
            reads += 1
            content = CONTENT if reads == 1 else CONTENT + "interference"
            return httpx.Response(200, json={"markdown": content})
        if request.url.path.endswith("/markdown"):
            replacement = json.loads(request.content)["replace_content"]["new_str"]
            return httpx.Response(200, json={"markdown": replacement})
        if request.method == "GET" and request.url.path == "/v1/pages/page-1":
            return httpx.Response(200, json={"id": "page-1", "properties": {}})
        raise AssertionError(f"unexpected request {request.method} {request.url.path}")

    store = backend(vault, handler)
    store.state["pages"]["papers/test.md"] = {
        "page_id": "page-1",
        "revision": "old",
        "category": "paper",
    }
    current = store.read("papers/test.md")
    reads = 0
    with pytest.raises(StorageConflictError):
        store.replace("papers/test.md", CONTENT + "ours", current.revision)


def test_schema_diff_is_structured_and_read_only(vault, notion_env):
    def handler(request):
        assert request.method == "GET"
        return httpx.Response(200, json={"properties": {"Title": {}, "Mem ID": {}}})

    store = backend(vault, handler)
    store.state["categories"]["paper"] = "source"
    diff = store.schema_diff()
    assert "Revision" in diff["missing_properties"]["paper"]


def test_schema_diff_reports_relation_shapes_the_workspace_cannot_express(vault, notion_env):
    """Issue #118: a workspace that cannot hold a portable relation shape is not
    clean -- the diff has to name the shapes `mem schema apply` still owes it."""
    def handler(request):
        return httpx.Response(200, json={"properties": {"Title": {}}})

    store = backend(vault, handler)
    store.state["categories"]["paper"] = "source"
    store.state["relations"] = [["references", "paper", "problem"]]
    portable = {"categories": {"paper": {}}, "relations": [
        {"type": "references", "source": "paper", "target": "problem"},
        {"type": "based-on", "source": "paper", "target": "hypothesis"},
    ]}
    assert store.schema_diff(portable)["missing_relations"] == {
        "paper": ["based-on · hypothesis"]}
    store.state["relations"].append(["based-on", "paper", "hypothesis"])
    assert store.schema_diff(portable)["missing_relations"] == {}


def test_normal_schema_apply_does_not_retype_native_status(vault, notion_env):
    patches = []

    def handler(request):
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "properties": {
                        "Title": {"id": "title", "type": "title", "title": {}},
                        "Status": {"id": "status", "type": "status", "status": {}},
                    }
                },
            )
        patches.append(json.loads(request.content))
        return httpx.Response(200, json={})

    store = backend(vault, handler)
    store.state["categories"]["experiment"] = "source-experiment"
    applied = store.apply_schema()

    assert "Status" not in applied["experiment"]
    assert all("Status" not in patch["properties"] for patch in patches)


def test_scan_paginates_remote_metadata(vault, notion_env):
    responses = [
        {
            "results": [
                {
                    "id": "page-1",
                    "properties": {
                        "Mem Manifest": {
                            "type": "rich_text",
                            "rich_text": [{"plain_text": '{"_mem_ref":"papers/a.md","id":"01A"}'}],
                        },
                        "Revision": {
                            "type": "rich_text",
                            "rich_text": [{"plain_text": "rev-a"}],
                        },
                    },
                }
            ],
            "has_more": True,
            "next_cursor": "next",
        },
        {"results": [], "has_more": False},
    ]

    def handler(request):
        if request.url.path.endswith("/markdown"):
            return httpx.Response(200, json={"markdown": CONTENT})
        if request.method == "GET":
            return httpx.Response(200, json={"last_edited_time": "2026-01-01T00:00:00Z"})
        return httpx.Response(200, json=responses.pop(0))

    store = backend(vault, handler)
    store.state["categories"]["paper"] = "source"
    batch = store.scan()
    assert [item.ref for item in batch.items] == ["papers/a.md"]
    assert batch.complete_snapshot and batch.cursor.startswith("snapshot:")
    assert store.state["pages"]["papers/a.md"]["page_id"] == "page-1"


def test_scan_hashes_markdown_without_persisting_content(vault, notion_env):
    markdown_reads = 0

    def handler(request):
        nonlocal markdown_reads
        if request.url.path.endswith("/markdown"):
            markdown_reads += 1
            return httpx.Response(200, json={"markdown": CONTENT})
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "id": "page-1",
                        "properties": {
                            "Mem Manifest": {
                                "type": "rich_text",
                                "rich_text": [
                                    {"plain_text": '{"_mem_ref":"papers/a.md","id":"01A"}'}
                                ],
                            },
                            "Revision": {
                                "type": "rich_text",
                                "rich_text": [{"plain_text": "known-revision"}],
                            },
                        },
                    }
                ],
                "has_more": False,
            },
        )

    store = backend(vault, handler)
    store.state["categories"]["paper"] = "source"
    store.state["pages"]["papers/a.md"] = {
        "page_id": "page-1",
        "revision": "known-revision",
        "last_edited_time": "same",
    }
    batch = store.scan("old-cursor")
    assert batch.items[0].revision != "known-revision"
    assert markdown_reads == 1
    assert store._scan_content["papers/a.md"] == CONTENT
    assert "content" not in store.state["pages"]["papers/a.md"]


def test_event_scan_fetches_only_dirty_content_and_acknowledges_after_cursor(vault, notion_env):
    markdown_reads = []

    def handler(request):
        if request.url.path.endswith("/markdown"):
            markdown_reads.append(request.url.path)
            return httpx.Response(200, json={"markdown": CONTENT + request.url.path})
        raise AssertionError(f"unexpected request {request.method} {request.url.path}")

    store = backend(vault, handler, event_source=True)
    for suffix in ("a", "b"):
        store.state["pages"][f"papers/{suffix}.md"] = {
            "page_id": f"page-{suffix}",
            "revision": f"revision-{suffix}",
            "category": "paper",
            "entity_id": f"01{suffix.upper()}",
        }
    store.ingest_events([{"page_id": "page-a"}], cursor="event-1")

    batch = store.scan()
    assert [item.ref for item in batch.items] == ["papers/a.md"]
    assert markdown_reads == ["/v1/pages/page-a/markdown"]
    assert not batch.complete_snapshot
    assert store.state["events"]["dirty_pages"]  # not acknowledged before core succeeds

    empty = store.scan(batch.cursor)
    assert empty.items == []
    assert store.state["events"]["dirty_pages"] == {}
    assert "content" not in store.state["pages"]["papers/a.md"]


def test_event_scan_replays_unacknowledged_dirty_page(vault, notion_env):
    reads = 0

    def handler(request):
        nonlocal reads
        reads += 1
        return httpx.Response(200, json={"markdown": CONTENT})

    store = backend(vault, handler, event_source=True)
    store.state["pages"]["papers/a.md"] = {
        "page_id": "page-a",
        "revision": "old",
        "category": "paper",
    }
    store.ingest_events([{"page_id": "page-a"}], cursor="event-1")
    first = store.scan()
    replay = store.scan()  # core did not persist/pass first.cursor
    assert first.items == replay.items
    assert reads == 2


def test_event_tombstone_removes_known_page_without_fetch(vault, notion_env):
    def handler(request):
        raise AssertionError("tombstones must not fetch content")

    store = backend(vault, handler, event_source=True)
    store.state["pages"]["papers/a.md"] = {
        "page_id": "page-a",
        "revision": "old",
        "category": "paper",
    }
    store.ingest_events([{"page_id": "page-a", "deleted": True}], cursor="event-2")
    batch = store.scan()
    assert batch.items == [StoredContent("papers/a.md", "old", deleted=True)]


def test_event_for_new_page_retrieves_metadata_then_content(vault, notion_env):
    requests = []

    def handler(request):
        requests.append((request.method, request.url.path))
        if request.url.path == "/v1/pages/page-new":
            return httpx.Response(
                200,
                json={
                    "id": "page-new",
                    "parent": {"type": "data_source_id", "data_source_id": "source-paper"},
                    "properties": {
                        "Mem Manifest": {
                            "type": "rich_text",
                            "rich_text": [
                                {"plain_text": '{"_mem_ref":"papers/new.md","id":"01NEW"}'}
                            ],
                        },
                        "Revision": {
                            "type": "rich_text",
                            "rich_text": [{"plain_text": "remote-revision"}],
                        },
                    },
                },
            )
        if request.url.path == "/v1/pages/page-new/markdown":
            return httpx.Response(200, json={"markdown": CONTENT.replace("01A", "01NEW")})
        raise AssertionError(f"unexpected request {request.method} {request.url.path}")

    store = backend(vault, handler, event_source=True)
    store.state["categories"]["paper"] = "source-paper"
    store.ingest_events([{"page_id": "page-new"}], cursor="event-3")
    batch = store.scan()
    assert [item.ref for item in batch.items] == ["papers/new.md"]
    assert requests == [
        ("GET", "/v1/pages/page-new"),
        ("GET", "/v1/pages/page-new/markdown"),
    ]
    assert "content" not in json.loads(store.state_path.read_text())["pages"]["papers/new.md"]


def test_direct_edit_marked_dirty_updates_core_without_canonical_copy(
    tmp_path, notion_env
):
    root = tmp_path / "workspace"
    Vault.init(root)
    service = MemService(root, embedder=None, plugins=False)
    mock = NotionMock()
    service.storage = backend(service.vault, mock, event_source=True)
    try:
        saved = service.save(category="paper", title="Event sync", body="before")
        mock.pages["page-1"] = mock.pages["page-1"].replace("before", "after-direct-edit")
        service.storage.ingest_events([{"page_id": "page-1"}], cursor="webhook-1")

        report, _ = service.sync()

        assert report.updated == [saved.path]
        assert [hit.entity_id for hit in service.search("after-direct-edit")] == [saved.id]
        assert not list(root.rglob("*.md"))
    finally:
        service.close()


def test_declared_relation_creates_notion_property(vault, notion_env):
    patches = []
    databases = iter(["source-project", "source-paper", "source-note"])

    def handler(request):
        if request.url.path == "/v1/databases":
            source_id = next(databases)
            return httpx.Response(
                200, json={"id": f"database-{source_id}", "data_sources": [{"id": source_id}]}
            )
        if request.url.path == "/v1/views" and request.method == "GET":
            database_id = request.url.params["database_id"]
            return httpx.Response(
                200,
                json={"results": [{"id": f"view-{database_id}"}], "has_more": False},
            )
        if request.url.path.startswith("/v1/views/"):
            return httpx.Response(200, json={"id": request.url.path.rsplit("/", 1)[-1]})
        if request.method == "GET":
            return httpx.Response(200, json={"properties": STANDARD_PROPERTIES})
        patches.append(json.loads(request.content))
        return httpx.Response(200, json={"properties": {}})

    store = backend(vault, handler)
    store.declare_relation("references", "paper", "research-note")
    relation = next(
        payload["properties"]["references · research-note"]["relation"]
        for payload in patches
        if "references · research-note" in payload.get("properties", {})
    )
    assert relation["data_source_id"] == "source-note"
    assert relation["single_property"] == {}


def test_fresh_vault_vocabulary_reaches_the_workspace_and_a_link_write(tmp_path, notion_env):
    """Issue #118: a fresh vault declared no shapes, so every documented `mem link`
    failed against Notion. The suggested vocabulary now travels in the portable
    schema, so one `mem schema apply` makes the whole vocabulary writable."""
    root = tmp_path / "workspace"
    Vault.init(root)
    service = MemService(root, embedder=None, plugins=False)

    def handler(request):
        body = json.loads(request.content) if request.content else {}
        if request.url.path == "/v1/databases":
            name = body["title"][0]["text"]["content"].rsplit(" · ", 1)[-1]
            return httpx.Response(200, json={
                "id": f"database-{name}", "data_sources": [{"id": f"source-{name}"}]})
        return httpx.Response(200, json={
            "id": request.url.path.rsplit("/", 1)[-1], "properties": {},
            "results": [{"id": "view-1"}], "has_more": False})

    store = NotionStorageBackend(service.vault, client=NotionClient(  # unthrottled: 36 calls
        "x", client=httpx.Client(transport=httpx.MockTransport(handler)),
        requests_per_second=1_000_000))
    try:
        portable = service.portable_schema()
        assert "addresses · problem" in store.schema_diff(portable)["missing_relations"][
            "hypothesis"]
        store.schema_apply(portable)
        assert store.schema_diff(portable)["missing_relations"] == {}
        store.state["pages"]["problems/p.md"] = {
            "page_id": "problem-page", "entity_id": "01P",
            "category": "problem", "revision": "x"}
        _, properties = store._properties(
            "---\nid: 01H\ncategory: hypothesis\ntitle: H\n"
            "relations:\n  - {type: addresses, target: 01P}\n---\nbody\n", "revision")
        assert properties["addresses · problem"]["relation"] == [{"id": "problem-page"}]
    finally:
        service.close()


def test_schema_import_and_repair_requires_confirmation(vault, notion_env):
    store = backend(vault, lambda request: httpx.Response(200, json={}))
    store.state["categories"]["paper"] = "source"
    imported = store.schema_import({"categories": {"note": {}}})
    assert set(imported["categories"]) == {"note", "paper"}
    with pytest.raises(Exception, match="confirmation"):
        store.schema_repair(imported)


def test_schema_repair_migrates_values_before_retaining_legacy(vault, notion_env):
    requests = []

    def handler(request):
        requests.append(request)
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "properties": {
                        "Status": {"id": "old-status", "type": "rich_text", "rich_text": {}}
                    }
                },
            )
        if request.url.path.endswith("/query"):
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "page-1",
                            "properties": {
                                "Status": {
                                    "type": "rich_text",
                                    "rich_text": [{"plain_text": "reviewed"}],
                                }
                            },
                        }
                    ],
                    "has_more": False,
                },
            )
        return httpx.Response(200, json={})

    store = backend(vault, handler)
    store.state["categories"]["paper"] = "source"
    repaired = store.schema_repair({"categories": {"paper": {}}}, confirmed=True)
    assert repaired == {"paper": ["Status"]}
    payloads = [json.loads(request.content) for request in requests if request.content]
    schema_patch = next(p for p in payloads if "old-status" in p.get("properties", {}))
    assert schema_patch["properties"]["old-status"]["name"] == "Legacy Status"
    page_patch = next(
        p
        for p in payloads
        if p.get("properties", {}).get("Status", {}).get("select", {}).get("name")
    )
    assert page_patch["properties"]["Status"]["select"]["name"] == "reviewed"


def test_confirmed_legacy_project_migration_is_ordered_and_checkpointed(
    vault, notion_env
):
    requests = []
    legacy_property = {
        "id": "legacy-project-property",
        "type": "rich_text",
        "rich_text": {},
    }

    def handler(request):
        body = json.loads(request.content) if request.content else {}
        requests.append((request.method, request.url.path, body))
        if request.method == "GET":
            properties = (
                {"Project": legacy_property}
                if request.url.path.endswith("source-paper")
                else {"Project Key": {"type": "rich_text", "rich_text": {}}}
            )
            return httpx.Response(200, json={"properties": properties})
        if request.url.path.endswith("source-paper/query"):
            return httpx.Response(
                200,
                json={
                    "results": [{
                        "id": "paper-page",
                        "properties": {
                            "Project": {
                                "type": "rich_text",
                                "rich_text": [{"plain_text": "compiler"}],
                            }
                        },
                    }],
                    "has_more": False,
                },
            )
        if request.url.path.endswith("source-project/query"):
            return httpx.Response(
                200, json={"results": [], "has_more": False}
            )
        if request.method == "POST" and request.url.path == "/v1/pages":
            return httpx.Response(200, json={"id": "created-project-page"})
        return httpx.Response(200, json={})

    store = backend(vault, handler)
    store.state["categories"].update(
        {"paper": "source-paper", "project": "source-project"}
    )
    repaired = store.schema_repair(
        {"categories": {"paper": {}, "project": {}}}, confirmed=True
    )

    create_index = next(
        i for i, item in enumerate(requests)
        if item[0:2] == ("POST", "/v1/pages")
    )
    backfill_index = next(
        i for i, item in enumerate(requests)
        if item[0:2] == ("PATCH", "/v1/pages/paper-page")
    )
    rename_index = next(
        i for i, item in enumerate(requests)
        if item[0:2] == ("PATCH", "/v1/data_sources/source-paper")
        and "legacy-project-property" in item[2].get("properties", {})
    )
    assert create_index < backfill_index < rename_index
    assert repaired["legacy_project_pages"] == ["paper-page"]
    assert store.state["legacy_project_migration"]["completed_pages"] == [
        "paper-page"
    ]
    assert requests[backfill_index][2]["properties"]["Projects"]["relation"] == [
        {"id": "created-project-page"}
    ]


def test_confirmed_repair_relocates_only_tracked_databases_once(vault, notion_env):
    requests = []
    store = None

    def handler(request):
        nonlocal store
        body = json.loads(request.content) if request.content else {}
        requests.append((request.method, request.url.path, body))
        if request.method == "GET":
            category = request.url.path.rsplit("-", 1)[-1]
            desired = store._desired_properties(category)
            properties = {
                name: {"id": f"{category}-{name}", "type": next(iter(shape)), **shape}
                for name, shape in desired.items()
            }
            return httpx.Response(
                200, json={"properties": properties}
            )
        if request.method == "POST" and request.url.path == "/v1/pages":
            return httpx.Response(
                200, json={"id": f"workspace-page-{len(requests)}"}
            )
        return httpx.Response(200, json={})

    store = backend(vault, handler)
    store.state["categories"].update(
        {"project": "source-project", "paper": "source-paper"}
    )
    store.state["databases"].update(
        {"project": "database-project", "paper": "database-paper"}
    )
    portable = {"categories": {"project": {}, "paper": {}}}

    repaired = store.schema_repair(portable, confirmed=True)
    moved_calls = [
        item for item in requests
        if item[0] == "PATCH" and item[1].startswith("/v1/databases/")
    ]
    assert repaired["relocated_databases"] == ["paper", "project"]
    assert len(moved_calls) == 2

    store.schema_repair(portable, confirmed=True)
    assert len([
        item for item in requests
        if item[0] == "PATCH" and item[1].startswith("/v1/databases/")
    ]) == 2


def test_schema_apply_accepts_portable_source_target(vault, notion_env, monkeypatch):
    store = backend(vault, lambda request: httpx.Response(200, json={}))
    calls = []
    monkeypatch.setattr(store, "provision", lambda category: calls.append(("category", category)))
    monkeypatch.setattr(
        store,
        "declare_relation",
        lambda kind, source, target: calls.append((kind, source, target)),
    )
    monkeypatch.setattr(store, "_execute_resources", lambda resources: {})
    monkeypatch.setattr(store, "apply_schema", dict)
    store.schema_apply(
        {
            "categories": {"paper": {}, "note": {}},
            "relations": [{"type": "references", "source": "paper", "target": "note"}],
        }
    )
    assert ["references", "paper", "note"] in store.state["relations"]


def test_relations_require_declared_category_pair(vault, notion_env):
    store = backend(vault, lambda request: httpx.Response(200, json={}))
    store.state["pages"]["notes/a.md"] = {
        "page_id": "target-page",
        "entity_id": "NOTE-1",
        "category": "research-note",
        "revision": "x",
    }
    related = CONTENT.replace(
        "---\nbody", "relations:\n  - {type: references, target: NOTE-1}\n---\nbody"
    )
    with pytest.raises(Exception, match="undeclared relation"):
        store._properties(related, "revision")
    store.state["relations"] = [["references", "paper", "research-note"]]
    _, properties = store._properties(related, "revision")
    assert properties["references · research-note"]["relation"] == [{"id": "target-page"}]


def test_a_stale_writer_cannot_silently_overwrite_a_properties_only_change(
    vault, notion_env
):
    """Frontmatter lives in Notion properties, so a properties-only change leaves
    the page Markdown untouched. Reading cached properties made the revision
    check blind to it, and the second writer clobbered the first."""
    mock = NotionMock()
    first = backend(vault, mock)
    created = first.create("papers/test.md", CONTENT)
    second = backend(vault, mock)
    stale = second.read(created.ref)

    renamed = CONTENT.replace("title: Test", "title: Renamed")
    first.replace(created.ref, renamed, first.read(created.ref).revision)

    with pytest.raises(RevisionMismatchError):
        second.replace(created.ref, CONTENT.replace("title: Test", "title: Other"),
                       stale.revision)


def test_a_second_backend_instance_does_not_lose_the_first_ones_pages(
    vault, notion_env
):
    """Provider state is one JSON blob. Two backends on one vault -- which a
    single `mem serve` already creates, one for requests and one for the job
    worker -- must not overwrite each other's page registrations."""
    mock = NotionMock()
    first = backend(vault, mock)
    second = backend(vault, mock)  # loaded its own snapshot before `first` wrote

    first.create("papers/first.md", CONTENT)
    second.create("papers/second.md", CONTENT.replace("01A", "01B"))

    on_disk = json.loads((vault.root / ".mem" / "notion-provider.json").read_text())
    assert set(on_disk["pages"]) == {"papers/first.md", "papers/second.md"}


def test_state_is_written_atomically(vault, notion_env):
    store = backend(vault, lambda request: httpx.Response(200, json={}))
    store._save_state()

    mem_dir = vault.root / ".mem"
    assert (mem_dir / "notion-provider.json").exists()
    assert not [p for p in mem_dir.iterdir() if p.suffix == ".tmp"]


ANCHORED_FIGURE_PAPER = """---
id: 01Q
category: paper
title: Anchored Figures
created: 2026-01-01T00:00:00Z
updated: 2026-01-02T00:00:00Z
---
<!-- mem:digest:start -->
<!-- mem:digest:end -->

<!-- mem:full-text:start -->
# Paper

<span id="page-3-1"></span>![](notion-upload://upload-1)

![](notion-upload://upload-2)
<!-- mem:full-text:end -->

<!-- mem:figures:start -->
<!-- mem:figures:end -->
"""


def test_anchored_figure_gets_its_own_line_so_notion_renders_every_upload(
    vault, notion_env
):
    """Marker prefixes most figures with a ``<span id=...>`` anchor on the same
    line. Notion only turns an image into an image block when it is the whole
    line, so an anchored image is silently dropped -- leaving fewer empty slots
    than uploads and failing the substitution in ``_append_inline_images``."""
    mock = NotionMock()
    store = backend(vault, mock)
    store.create("papers/anchored.md", ANCHORED_FIGURE_PAPER)
    sent = mock.pages["page-1"]

    standalone = [
        line.strip() for line in sent.splitlines()
        if line.strip().startswith("![") and "notion-upload://" in line
    ]
    assert standalone == [
        "![](notion-upload://upload-1)",
        "![](notion-upload://upload-2)",
    ]
    # the anchor survives, just no longer sharing the image's line
    assert '<span id="page-3-1"></span>' in sent
    # every ref mem counts must be one Notion will actually materialize
    assert len(store._upload_ids(sent)) == len(standalone)


WRAPPED_BODY = """A sentence that the writer hard-wrapped
across three source lines but which is one
paragraph.

- A list item whose text also wraps
  onto a second line.

| Method | Score |
|--------|-------|
| Spatia | 69.73 |

```python
first = 1
second = 2
```

## A heading

<!-- mem:marker -->
Tail paragraph.
"""


def test_wrapped_prose_is_rejoined_but_structure_is_left_alone():
    """Notion's Markdown import makes one block per line -- it has no notion of
    a soft break -- so hard-wrapped prose arrives as one paragraph block per
    line and sentences read as fragments."""
    unwrapped = _unwrap_paragraphs(WRAPPED_BODY)
    lines = unwrapped.splitlines()

    assert lines[0] == (
        "A sentence that the writer hard-wrapped across three source lines "
        "but which is one paragraph."
    )
    assert "- A list item whose text also wraps onto a second line." in lines
    # tables, fences, headings and markers keep their own lines verbatim
    assert "| Method | Score |" in lines and "| Spatia | 69.73 |" in lines
    assert lines.count("```python") == 1
    assert "first = 1" in lines and "second = 2" in lines  # never joined
    assert "## A heading" in lines
    assert "<!-- mem:marker -->" in lines
    assert "Tail paragraph." in lines


def test_unwrapping_keeps_isolated_upload_images_on_their_own_line():
    body = '<span id="a"></span>![](notion-upload://u1)\ntrailing prose\n'
    rendered = _unwrap_paragraphs(_isolate_upload_images(body))
    assert "![](notion-upload://u1)" in rendered.splitlines()


def test_deliberate_hard_breaks_survive_unwrapping():
    """Two trailing spaces and a trailing backslash are Markdown's only ways to
    ask for a line break. Reflowing them would discard the one thing the author
    was explicit about -- an address or a verse would collapse into a run-on."""
    spaces = _unwrap_paragraphs("Ada Lovelace  \n12 Mayfair  \nLondon\n")
    assert spaces.splitlines() == ["Ada Lovelace  ", "12 Mayfair  ", "London"]

    backslash = _unwrap_paragraphs("First line\\\nsecond line\n")
    assert backslash.splitlines() == ["First line\\", "second line"]

    # a wrapped paragraph next to them is still rejoined
    mixed = _unwrap_paragraphs("Signed,  \nprose that wraps\nonto two lines.\n")
    assert mixed.splitlines() == ["Signed,  ", "prose that wraps onto two lines."]


def test_provider_lock_admits_waiters_in_arrival_order(vault, notion_env):
    """``flock`` picks an arbitrary waiter, so under a migration's job load an
    interactive read could sit behind an unbounded run of worker writes."""
    store = backend(vault, lambda request: httpx.Response(200, json={}))
    gate = _admission(store.lock_path)
    order: list[str] = []
    entered, keep_going = threading.Event(), threading.Event()

    def hold() -> None:
        with store._state_lock():
            entered.set()
            keep_going.wait(5)

    def wait_then_record(name: str) -> None:
        with store._state_lock():
            order.append(name)

    holder = threading.Thread(target=hold)
    holder.start()
    assert entered.wait(5)
    waiters = []
    for name in ("first", "second", "third"):
        thread = threading.Thread(target=wait_then_record, args=(name,))
        thread.start()
        waiters.append(thread)
        deadline = time.monotonic() + 5
        while len(gate._waiting) < len(waiters) and time.monotonic() < deadline:
            time.sleep(0.001)  # each is queued before the next one asks

    keep_going.set()
    holder.join(5)
    for thread in waiters:
        thread.join(5)
    assert order == ["first", "second", "third"]


def test_saturating_writers_cannot_overtake_an_already_queued_reader(vault, notion_env):
    """The reported failure: a job worker taking the provider lock in a tight
    loop starved interactive reads for minutes. Once the reader is queued, only
    the writers already ahead of it may go first -- one turn each."""
    store = backend(vault, lambda request: httpx.Response(200, json={}))
    gate = _admission(store.lock_path)
    stop, counting, acquired = threading.Event(), threading.Event(), threading.Event()
    overtakes = []

    def saturate() -> None:
        while not stop.is_set():
            with store._state_lock():
                if counting.is_set() and not acquired.is_set():
                    overtakes.append(1)

    def read_once() -> None:
        with store._state_lock():
            acquired.set()

    hogs = [threading.Thread(target=saturate) for _ in range(4)]
    for hog in hogs:
        hog.start()
    reader = threading.Thread(target=read_once)
    reader.start()
    deadline = time.monotonic() + 5
    while not gate._waiting and not acquired.is_set() and time.monotonic() < deadline:
        time.sleep(0.0005)
    counting.set()
    assert acquired.wait(5)
    stop.set()
    for thread in [*hogs, reader]:
        thread.join(5)
    assert len(overtakes) <= len(hogs)
