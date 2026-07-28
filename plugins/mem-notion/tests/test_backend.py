import json
from types import SimpleNamespace

import httpx
import pytest
from mem.errors import NotFoundError, RevisionMismatchError, StorageConflictError
from mem.frontmatter import parse_document
from mem.service import MemService
from mem.storage import StoredContent
from mem.vault import Vault

from mem_notion.backend import (
    DEFAULT_HIDDEN_PROPERTIES,
    STANDARD_PROPERTIES,
    NotionStorageBackend,
    normalize_markdown,
)
from mem_notion.client import NotionClient

CONTENT = "---\nid: 01A\ncategory: paper\ntitle: Test\n---\nbody\n"


def test_normalize_notion_tab_indented_frontmatter():
    content = "---\nid: 01A\nprovenance:\n\twriter: integration\n---\nbody"
    normalized = normalize_markdown(content)
    assert "\n  writer: integration" in normalized
    assert parse_document(normalized).frontmatter["provenance"]["writer"] == "integration"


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


class NotionMock:
    def __init__(self):
        self.pages = {}
        self.properties = {}
        self.created_databases = 0
        self.view_properties = []

    def __call__(self, request):
        path = request.url.path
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
            self.pages["page-1"] = body["markdown"]
            self.properties["page-1"] = body["properties"]
            return httpx.Response(200, json={"id": "page-1"})
        if path == "/v1/pages/page-1/markdown" and request.method == "GET":
            return httpx.Response(200, json={"markdown": self.pages["page-1"]})
        if path == "/v1/pages/page-1/markdown":
            self.pages["page-1"] = body["replace_content"]["new_str"]
            return httpx.Response(200, json={"markdown": self.pages["page-1"]})
        if path == "/v1/pages/page-1":
            if body.get("in_trash"):
                del self.pages["page-1"]
            self.properties["page-1"] = body.get("properties", self.properties["page-1"])
            return httpx.Response(200, json={"id": "page-1"})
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
    assert mock.created_databases == 1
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
    assert props["Project"]["rich_text"][0]["text"]["content"] == "compiler"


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
    service = MemService(root, plugins=False)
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
    databases = iter(["source-paper", "source-note"])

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
    relation = patches[-1]["properties"]["references · research-note"]["relation"]
    assert relation["data_source_id"] == "source-note"
    assert relation["single_property"] == {}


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


def test_schema_apply_accepts_portable_source_target(vault, notion_env, monkeypatch):
    store = backend(vault, lambda request: httpx.Response(200, json={}))
    calls = []
    monkeypatch.setattr(store, "provision", lambda category: calls.append(("category", category)))
    monkeypatch.setattr(
        store,
        "declare_relation",
        lambda kind, source, target: calls.append((kind, source, target)),
    )
    monkeypatch.setattr(store, "apply_schema", dict)
    store.schema_apply(
        {
            "categories": {"paper": {}, "note": {}},
            "relations": [{"type": "references", "source": "paper", "target": "note"}],
        }
    )
    assert ("references", "paper", "note") in calls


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
