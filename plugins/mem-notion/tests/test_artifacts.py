import json
from itertools import pairwise

import httpx
import pytest
from mem.errors import MemError, NotFoundError, RevisionMismatchError
from mem.storage import ArtifactInfo

from mem_notion import artifacts
from mem_notion.artifacts import (
    NotionArtifactStore,
    notion_filename,
    notion_wire_file,
    upload_file,
)
from mem_notion.backend import revision
from mem_notion.client import NotionClient


def multipart_payload(request) -> bytes:
    """The exact file bytes Cloudflare's WAF gets to score."""
    boundary = request.headers["content-type"].split("boundary=")[1].encode()
    part = request.content.split(b"--" + boundary + b"\r\n")[1]
    return part.split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n--" + boundary, 1)[0]


def client(handler, **kwargs):
    kwargs.setdefault("requests_per_second", 1_000_000)
    return NotionClient(
        "x", client=httpx.Client(transport=httpx.MockTransport(handler)), **kwargs
    )


def test_single_and_multipart_upload(monkeypatch):
    requests = []
    now = 0.0
    waits = []

    def clock():
        return now

    def sleep(seconds):
        nonlocal now
        waits.append(seconds)
        now += seconds

    def handler(request):
        requests.append((request, now))
        if request.url.path == "/v1/file_uploads":
            body = json.loads(request.content)
            return httpx.Response(200, json={"id": f"upload-{body.get('number_of_parts', 1)}"})
        return httpx.Response(200, json={})

    notion = client(
        handler, clock=clock, sleep=sleep, requests_per_second=3
    )
    assert upload_file(notion, "x.png", b"abc", "image/png") == "upload-1"
    monkeypatch.setattr(artifacts, "PART_SIZE", 4)
    assert upload_file(notion, "big.pdf", b"123456789", "application/pdf") == "upload-3"
    paths = [request.url.path for request, _ in requests]
    assert paths.count("/v1/file_uploads/upload-3/send") == 3
    assert paths[-1] == "/v1/file_uploads/upload-3/complete"
    times = [called_at for _, called_at in requests]
    assert all(
        later - earlier == pytest.approx(1 / 3)
        for earlier, later in pairwise(times)
    )
    assert waits


class ArtifactMock:
    def __init__(self):
        self.files = []
        self.refresh = 0
        self.sent = b""

    def __call__(self, request):
        path = request.url.path
        body = json.loads(request.content) if request.content and "json" in request.headers.get(
            "content-type", ""
        ) else {}
        if path == "/v1/file_uploads":
            return httpx.Response(200, json={"id": "upload-1"})
        if path == "/v1/file_uploads/upload-1/send":
            self.sent = multipart_payload(request)
            return httpx.Response(200, json={"status": "uploaded"})
        if path == "/v1/pages/page-1" and request.method == "GET":
            self.refresh += 1
            for item in self.files:
                if item.get("file"):
                    item["file"]["url"] = (
                        f"https://download.test/artifact?refresh={self.refresh}"
                    )
            return httpx.Response(
                200, json={"properties": {"Artifact Files": {"files": self.files}}}
            )
        if path == "/v1/pages/page-1" and request.method == "PATCH":
            self.files = body["properties"]["Artifact Files"]["files"]
            if self.files and self.files[0]["type"] == "file_upload":
                self.files[0] = {
                    "name": self.files[0]["name"],
                    "type": "file",
                    "file": {"url": "https://download.test/artifact"},
                    "content_type": "application/zip",
                }
            return httpx.Response(200, json={})
        if request.url.host == "download.test":
            return httpx.Response(200, content=self.sent)
        raise AssertionError(f"unexpected request {request.method} {request.url}")


def test_artifact_contract_refreshes_owner_page(vault, notion_env):
    state_path = vault.root / ".mem" / "notion-provider.json"
    state_path.parent.mkdir()
    state_path.write_text(json.dumps({"pages": {"paper.md": {"page_id": "page-1"}}}))
    mock = ArtifactMock()
    store = NotionArtifactStore(vault, client=client(mock))

    saved = store.put("paper.md::source.txt", b"artifact bytes", "text/plain")
    assert store.open(saved.ref).read() == b"artifact bytes"
    assert store.stat(saved.ref) == saved
    with pytest.raises(RevisionMismatchError):
        store.delete(saved.ref, "stale")
    store.delete(saved.ref, saved.revision)
    with pytest.raises(NotFoundError):
        store.open(saved.ref)


def test_artifact_ref_requires_owner(vault, notion_env):
    store = NotionArtifactStore(vault, client=client(lambda request: None))
    with pytest.raises(ValueError):
        store.put("../bad", b"x")


def test_nested_artifact_names_map_to_safe_stable_unique_notion_filenames():
    first = notion_filename("figures/result.png")
    same_basename = notion_filename("evaluation/result.png")
    assert "/" not in first
    assert first.endswith(".png")
    assert first == notion_filename("figures/result.png")
    assert first != same_basename
    assert notion_filename("full-text.md") == "full-text.md"


def test_logical_paper_artifacts_get_supported_wire_names_and_media_types():
    assert notion_wire_file("source-pdf", "application/pdf") == (
        "source-pdf.pdf",
        "application/pdf",
    )
    assert notion_wire_file("full-text.md", "text/markdown") == (
        "full-text.zip",
        "application/zip",
    )
    assert notion_wire_file("mem.blocks.v1.jsonl", "application/jsonl") == (
        "mem.blocks.v1.zip",
        "application/zip",
    )
    with pytest.raises(MemError, match="unsupported"):
        notion_wire_file("checkpoint.bin", "application/octet-stream")


class NestedArtifactMock:
    def __init__(self):
        self.files = []
        self.uploads = {}
        self.sent = {}

    def __call__(self, request):
        path = request.url.path
        is_json = "json" in request.headers.get("content-type", "")
        body = json.loads(request.content) if request.content and is_json else {}
        if path == "/v1/file_uploads":
            upload_id = f"upload-{len(self.uploads) + 1}"
            self.uploads[upload_id] = body
            return httpx.Response(200, json={"id": upload_id})
        if path.startswith("/v1/file_uploads/") and path.endswith("/send"):
            upload_id = path.split("/")[-2]
            self.sent[upload_id] = multipart_payload(request)
            return httpx.Response(200, json={"status": "uploaded"})
        if path == "/v1/pages/page-1" and request.method == "GET":
            return httpx.Response(
                200, json={"properties": {"Artifact Files": {"files": self.files}}}
            )
        if path == "/v1/pages/page-1" and request.method == "PATCH":
            self.files = body["properties"]["Artifact Files"]["files"]
            self.files = [
                {
                    "name": item["name"],
                    "type": "file",
                    "file": {"url": f"https://download.test/{item['file_upload']['id']}"},
                    "content_type": self.uploads[item["file_upload"]["id"]]["content_type"],
                }
                if item.get("type") == "file_upload"
                else item
                for item in self.files
            ]
            return httpx.Response(200, json={})
        if request.url.host == "download.test":
            return httpx.Response(200, content=self.sent[request.url.path.lstrip("/")])
        raise AssertionError(f"unexpected request {request.method} {request.url}")


def nested_store(vault, mock):
    state_path = vault.root / ".mem" / "notion-provider.json"
    state_path.parent.mkdir(exist_ok=True)
    state_path.write_text(json.dumps({"pages": {"papers/p.md": {"page_id": "page-1"}}}))
    return NotionArtifactStore(vault, client=client(mock))


def test_nested_owner_qualified_refs_support_crud(vault, notion_env):
    mock = NestedArtifactMock()
    store = nested_store(vault, mock)
    refs = [
        "papers/p.md::figures/result.png",
        "papers/p.md::evaluation/result.png",
    ]

    saved = [store.put(ref, ref.encode(), "image/png") for ref in refs]

    names = [upload["filename"] for upload in mock.uploads.values()]
    assert len(set(names)) == 2 and all("/" not in name for name in names)
    for info in saved:
        assert store.open(info.ref).read() == info.ref.encode()
        assert store.stat(info.ref) == info
        store.delete(info.ref, info.revision)
    assert mock.files == []


def test_identical_put_reuses_existing_upload(vault, notion_env):
    mock = NestedArtifactMock()
    store = nested_store(vault, mock)
    ref = "papers/p.md::figures/result.png"

    first = store.put(ref, b"same", "image/png")
    second = store.put(ref, b"same", "image/png")

    assert first == second
    assert len(mock.uploads) == 1


# Cloudflare 403s this verbatim on file_uploads/*/send; real Marker output is full
# of the shape. Reproduced against api.notion.com while fixing #108.
WAF_TRIPPING_TEXT = b"MultiHead(Q, K, V) = Concat(head_1, ..., head_h) W^O\n" * 40


def test_text_artifacts_travel_deflated_so_the_waf_never_sees_the_text(vault, notion_env):
    """Cloudflare scores the raw multipart body and blocks attack-shaped scientific
    text; deflated archive bytes carry no signature and Notion accepts them (#108)."""
    mock = NestedArtifactMock()
    store = nested_store(vault, mock)

    store.put("papers/p.md::full-text.md", WAF_TRIPPING_TEXT, "text/markdown")

    assert mock.uploads["upload-1"] == {
        "filename": "full-text.zip", "content_type": "application/zip"
    }
    sent = mock.sent["upload-1"]
    assert sent.startswith(b"PK\x03\x04")
    assert b"Concat" not in sent and len(sent) < len(WAF_TRIPPING_TEXT)


def test_artifacts_round_trip_byte_exact_and_only_text_is_packed(vault, notion_env):
    """PDFs and images already pass the WAF, and packing them would cost Notion's
    inline preview for nothing, so only text-class artifacts are wrapped."""
    mock = NestedArtifactMock()
    store = nested_store(vault, mock)
    cases = [
        ("full-text.md", WAF_TRIPPING_TEXT, "text/markdown", True),
        ("mem.blocks.v1.jsonl", b'{"t": "a<b"}\n' * 30, "application/jsonl", True),
        ("notes.txt", b"or 1=1 --", "text/plain", True),
        ("source-pdf", b"%PDF-1.7\ntrailer", "application/pdf", False),
        ("figures/f.png", b"\x89PNG\r\n", "image/png", False),
    ]

    for index, (name, content, media_type, packed) in enumerate(cases, start=1):
        ref = f"papers/p.md::{name}"
        saved = store.put(ref, content, media_type)
        assert store.open(ref).read() == content
        assert saved == ArtifactInfo(ref, revision(content), len(content), media_type)
        assert store.stat(ref) == saved
        assert store.put(ref, content, media_type) == saved  # same bytes, no reupload
        upload = mock.uploads[f"upload-{index}"]
        assert upload["content_type"] == ("application/zip" if packed else media_type)
        assert mock.sent[f"upload-{index}"].startswith(b"PK\x03\x04") is packed
    assert len(mock.uploads) == len(cases)


def test_reads_still_resolve_text_artifacts_written_before_packing(vault, notion_env):
    """Vaults ingested before this fix hold unpacked .txt/.json attachments."""
    mock = NestedArtifactMock()
    store = nested_store(vault, mock)
    mock.sent["legacy"] = b"# plain markdown\n"
    mock.files = [{
        "name": "full-text.txt", "type": "file", "content_type": "text/plain",
        "file": {"url": "https://download.test/legacy"},
    }]

    assert store.open("papers/p.md::full-text.md").read() == b"# plain markdown\n"
    assert store.stat("papers/p.md::full-text.md").media_type == "text/markdown"
