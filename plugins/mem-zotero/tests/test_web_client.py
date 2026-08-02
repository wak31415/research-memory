"""Pins request shape (URL, headers, payload) for every ZoteroWebClient
method against a mocked transport -- no real network calls."""
import hashlib
import json
from pathlib import Path

import httpx
import pytest

from mem_zotero.web import DEFAULT_TIMEOUT, ZoteroWebClient

API_KEY = "test-key-123"
LIBRARY_ID = "9999"


def web_client(handler) -> ZoteroWebClient:
    transport = httpx.MockTransport(handler)
    return ZoteroWebClient(API_KEY, LIBRARY_ID, client=httpx.Client(transport=transport))


def assert_headers(request: httpx.Request) -> None:
    assert request.headers["Zotero-API-Key"] == API_KEY
    assert request.headers["Zotero-API-Version"] == "3"


HIT_ITEM = {"key": "K", "data": {"DOI": "hit", "extra": "arXiv: hit"}}  # confirms either query


def test_find_by_doi_or_arxiv_tries_doi_then_falls_back_to_arxiv():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert_headers(request)
        assert request.url.path == f"/users/{LIBRARY_ID}/items"
        q = dict(request.url.params)
        calls.append(q)
        assert q["qmode"] == "everything"
        return httpx.Response(200, json=[HIT_ITEM] if q["q"] == "hit" else [])

    client = web_client(handler)
    assert client.find_by_doi_or_arxiv(doi="hit", arxiv_id="unused")["key"] == "K"
    assert len(calls) == 1  # doi hit short-circuits the arxiv lookup
    calls.clear()
    assert client.find_by_doi_or_arxiv(doi="miss", arxiv_id="hit")["key"] == "K"
    assert [c["q"] for c in calls] == ["miss", "hit"]  # doi miss -> falls back to arxiv
    calls.clear()
    assert client.find_by_doi_or_arxiv(doi="miss") is None  # no match anywhere -> None


def test_find_rejects_fuzzy_false_positive_whose_id_differs():
    def handler(request: httpx.Request) -> httpx.Response:
        # q= is fuzzy: Zotero returns a near-match item whose DOI is NOT the query
        return httpx.Response(200, json=[{"key": "WRONG", "data": {"DOI": "10.1/other"}}])

    assert web_client(handler).find_by_doi_or_arxiv(doi="10.1/wanted") is None


def test_create_item_posts_wrapped_payload_and_returns_created_key():
    metadata = {"itemType": "journalArticle", "title": "A Paper"}

    def handler(request: httpx.Request) -> httpx.Response:
        assert_headers(request)
        assert request.method == "POST" and request.url.path == f"/users/{LIBRARY_ID}/items"
        assert json.loads(request.content) == [metadata]
        return httpx.Response(200, json={"successful": {"0": {"key": "NEWKEY1"}}})

    assert web_client(handler).create_item(metadata) == "NEWKEY1"


def test_attach_pdf_creates_linked_file_attachment_not_an_upload():
    pdf_path = Path("/papers/example.pdf")

    def handler(request: httpx.Request) -> httpx.Response:
        assert_headers(request)
        if request.method == "GET":  # idempotency probe -- no children yet, so attach proceeds
            assert request.url.path == f"/users/{LIBRARY_ID}/items/PARENT1/children"
            return httpx.Response(200, json=[])
        assert request.method == "POST" and request.url.path == f"/users/{LIBRARY_ID}/items"
        [payload] = json.loads(request.content)
        assert payload["itemType"] == "attachment" and payload["linkMode"] == "linked_file"
        assert payload["parentItem"] == "PARENT1" and payload["path"] == str(pdf_path)
        assert payload["title"] == "example.pdf"
        return httpx.Response(200, json={"successful": {"0": {"key": "ATT1"}}})

    web_client(handler).attach_pdf("PARENT1", pdf_path)  # returns None; assertions are the check


def test_attach_pdf_is_idempotent_when_the_same_linked_file_exists():
    pdf_path = Path("/papers/example.pdf")
    methods = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        if request.method == "GET":
            return httpx.Response(200, json=[
                {"data": {"linkMode": "linked_file", "path": str(pdf_path)}}])
        raise AssertionError("must not POST a duplicate attachment")

    web_client(handler).attach_pdf("PARENT1", pdf_path)
    assert methods == ["GET"]  # existing linked_file at the same path -> no create POST


def test_attach_pdf_bytes_uses_zotero_upload_protocol():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url), request))
        if request.method == "GET":
            return httpx.Response(200, json=[])
        if request.url.path.endswith("/items"):
            [attachment] = json.loads(request.content)
            assert attachment["linkMode"] == "imported_file"
            assert attachment["filename"] == "paper.pdf"
            return httpx.Response(200, json={"successful": {"0": {"key": "ATT1"}}})
        if request.url.path.endswith("/items/ATT1/file"):
            if b"upload=" in request.content:
                assert b"upload=UPLOAD1" in request.content
                return httpx.Response(204)
            assert request.headers["If-None-Match"] == "*"
            assert b"filename=paper.pdf" in request.content
            assert b"mtime=0" not in request.content
            return httpx.Response(200, json={
                "url": "https://upload.example/file", "uploadKey": "UPLOAD1",
                "prefix": "before", "suffix": "after", "contentType": "application/pdf",
            })
        assert str(request.url) == "https://upload.example/file"
        assert request.content == b"before%PDF-bytesafter"
        return httpx.Response(201)

    client = web_client(handler)
    created = []
    client._attachment_created = created.append
    assert client.attach_pdf_bytes("PARENT1", b"%PDF-bytes", "paper.pdf") == "ATT1"
    assert created == ["ATT1"]
    assert [call[0] for call in calls] == ["GET", "POST", "POST", "POST", "POST"]


def test_create_webdav_attachment_sets_hash_and_mtime_on_imported_file():
    content = b"%PDF-webdav"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=[])
        [attachment] = json.loads(request.content)
        assert attachment["linkMode"] == "imported_file"
        assert attachment["filename"] == "paper.pdf"
        assert attachment["md5"] == hashlib.md5(
            content, usedforsecurity=False).hexdigest()
        assert attachment["mtime"] == "1234567890000"
        return httpx.Response(200, json={"successful": {"0": {"key": "ATTWD"}}})

    assert web_client(handler).create_webdav_attachment(
        "PARENT1", content, "paper.pdf", mtime=1234567890000
    ) == "ATTWD"


def test_create_webdav_attachment_reuses_existing_key_for_retry():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=[{
                "key": "EXISTING",
                "version": 7,
                "data": {"linkMode": "imported_file", "filename": "paper.pdf"},
            }])
        assert request.method == "PATCH"
        assert request.headers["If-Unmodified-Since-Version"] == "7"
        assert json.loads(request.content)["mtime"] == "1"
        return httpx.Response(204)

    assert web_client(handler).create_webdav_attachment(
        "PARENT1", b"pdf", "paper.pdf", mtime=1
    ) == "EXISTING"


def test_ensure_collection_matches_by_name_or_creates_when_absent():
    def match_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[{"data": {"key": "COLL1", "name": "mem"}}])

    assert web_client(match_handler).ensure_collection("mem") == "COLL1"

    calls = []

    def create_handler(request: httpx.Request) -> httpx.Response:
        assert_headers(request)
        calls.append(request.method)
        if request.method == "GET":
            assert request.url.path == f"/users/{LIBRARY_ID}/collections"
            return httpx.Response(200, json=[])
        assert json.loads(request.content) == [{"name": "new-coll"}]
        return httpx.Response(200, json={"successful": {"0": {"key": "COLLNEW"}}})

    assert web_client(create_handler).ensure_collection("new-coll") == "COLLNEW"
    assert calls == ["GET", "POST"]


def test_add_to_collection_patches_merged_list_with_version_header():
    def handler(request: httpx.Request) -> httpx.Response:
        assert_headers(request)
        if request.method == "GET":
            assert request.url.path == f"/users/{LIBRARY_ID}/items/ITEM1"
            return httpx.Response(200, json={"version": 42,
                                              "data": {"collections": ["EXISTING"]}})
        assert request.method == "PATCH" and request.url.path == f"/users/{LIBRARY_ID}/items/ITEM1"
        assert request.headers["If-Unmodified-Since-Version"] == "42"
        assert json.loads(request.content) == {"collections": ["EXISTING", "COLL1"]}
        return httpx.Response(204)

    web_client(handler).add_to_collection("ITEM1", "COLL1")


def test_get_item_returns_parsed_json():
    def handler(request: httpx.Request) -> httpx.Response:
        assert_headers(request)
        assert request.method == "GET" and request.url.path == f"/users/{LIBRARY_ID}/items/ITEM1"
        return httpx.Response(200, json={"version": 5, "data": {"key": "ITEM1"}})

    assert web_client(handler).get_item("ITEM1") == {"version": 5, "data": {"key": "ITEM1"}}


def test_delete_item_sends_if_unmodified_since_version_header():
    def handler(request: httpx.Request) -> httpx.Response:
        assert_headers(request)
        assert request.method == "DELETE" and request.url.path == f"/users/{LIBRARY_ID}/items/ITEM1"
        assert request.headers["If-Unmodified-Since-Version"] == "9"
        return httpx.Response(204)

    web_client(handler).delete_item("ITEM1", 9)  # returns None; assertions are the check


def test_resolve_user_id_hits_keys_current_and_returns_numeric_id():
    def handler(request):
        assert request.url.path == "/keys/current"
        assert request.headers["Zotero-API-Key"] == "k123"
        assert request.headers["Zotero-API-Version"] == "3"
        return httpx.Response(200, json={"userID": 4242, "access": {}})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert ZoteroWebClient.resolve_user_id("k123", client=client) == "4242"


def test_trash_item_patches_deleted_flag_with_version_header():
    def handler(request):
        assert request.method == "PATCH"
        assert request.url.path.endswith("/items/K1")
        assert request.headers["If-Unmodified-Since-Version"] == "7"
        assert json.loads(request.content) == {"deleted": 1}
        return httpx.Response(204)

    client = web_client(handler)
    client.trash_item("K1", 7)


def retrying_client(handler, sleeps: list) -> ZoteroWebClient:
    """A client whose sleeps are recorded instead of actually waiting."""
    return ZoteroWebClient(
        API_KEY, LIBRARY_ID, client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=sleeps.append, clock=lambda: 0.0,
    )


def test_real_client_gets_a_generous_timeout_not_the_5s_httpx_default():
    """Zotero's fuzzy ``q=`` dedupe search routinely outruns httpx's 5s default,
    and a WebDAV-sized PDF body outruns it by more."""
    client = ZoteroWebClient(API_KEY, LIBRARY_ID)
    try:
        assert client._client.timeout.read == DEFAULT_TIMEOUT
        assert client._client.timeout.write == DEFAULT_TIMEOUT
    finally:
        client.close()


def test_429_is_retried_honouring_retry_after():
    seen = []

    def handler(request):
        seen.append(request.url.path)
        if len(seen) == 1:
            return httpx.Response(429, headers={"Retry-After": "7"}, json={})
        return httpx.Response(200, json=[])

    sleeps = []
    assert retrying_client(handler, sleeps).find_by_doi_or_arxiv(doi="x") is None
    assert len(seen) == 2 and sleeps == [7.0]


def test_backoff_header_delays_the_next_request():
    """Zotero's ``Backoff`` asks for a pause before the NEXT call, not a retry."""
    def handler(request):
        return httpx.Response(200, headers={"Backoff": "3"}, json=[])

    sleeps = []
    client = retrying_client(handler, sleeps)
    client.find_by_doi_or_arxiv(doi="x")
    assert sleeps == []  # the first response only arms the backoff
    client.find_by_doi_or_arxiv(doi="y")
    assert sleeps == [3.0]  # ... which is paid before the next request


def test_persistent_429_eventually_raises_rather_than_looping_forever():
    def handler(request):
        return httpx.Response(429, json={})

    sleeps = []
    with pytest.raises(httpx.HTTPStatusError):
        retrying_client(handler, sleeps).find_by_doi_or_arxiv(doi="x")
    assert len(sleeps) == 4  # bounded: max_retries sleeps, then it gives up


def test_create_is_not_replayed_after_a_transport_error():
    """A create Zotero may already have applied must never be sent twice."""
    attempts = []

    def handler(request):
        attempts.append(request.url.path)
        raise httpx.ConnectError("boom")

    sleeps = []
    with pytest.raises(httpx.ConnectError):
        retrying_client(handler, sleeps).create_item({"itemType": "journalArticle"})
    assert len(attempts) == 1 and sleeps == []
