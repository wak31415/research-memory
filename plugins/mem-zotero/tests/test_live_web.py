"""Hard-gated live writes, contained in one uniquely named test collection."""
import os
import uuid

import pytest

from mem_zotero.web import ZoteroWebClient

pytestmark = pytest.mark.skipif(
    not (os.environ.get("ZOTERO_API_KEY") and os.environ.get("ZOTERO_LIBRARY_ID")),
    reason="ZOTERO_API_KEY/ZOTERO_LIBRARY_ID not set — live web-API write tests "
           "skipped (need user-supplied key)",
)


def _client() -> ZoteroWebClient:
    return ZoteroWebClient(os.environ["ZOTERO_API_KEY"], os.environ["ZOTERO_LIBRARY_ID"])


@pytest.fixture(scope="module")
def test_collection():
    """Every item is born inside this run's dedicated collection."""
    with _client() as c:
        yield c.ensure_collection(f"mem-test-{uuid.uuid4().hex}")


def _mem_test_item(label: str, collection: str) -> tuple[dict, str]:
    """A uniquely-identifiable, clearly-marked item so a stray leftover is
    both harmless (dedicated collection) and unmistakable (title prefix)."""
    doi = f"10.9999/mem-test-{label}-{uuid.uuid4().hex[:10]}"
    return {
        "itemType": "journalArticle", "title": f"[mem-test] {label} {doi}",
        "DOI": doi, "collections": [collection],
    }, doi


def test_create_and_find_by_doi_round_trips_against_live_zotero(test_collection):
    client = _client()
    metadata, doi = _mem_test_item("round-trip", test_collection)
    item_key = client.create_item(metadata)
    try:
        found = client.find_by_doi_or_arxiv(doi=doi)
        assert found is not None and found["key"] == item_key
    finally:
        item = client.get_item(item_key)  # best-effort cleanup of only this item
        client.trash_item(item_key, item["version"])


def test_add_to_collection_files_item_into_dedicated_mem_test_collection(test_collection):
    client = _client()
    collection_key = test_collection
    metadata, _ = _mem_test_item("collection", collection_key)
    item_key = client.create_item(metadata)
    try:
        client.add_to_collection(item_key, collection_key)
        item = client.get_item(item_key)
        assert collection_key in item["data"]["collections"]
    finally:
        item = client.get_item(item_key)  # best-effort cleanup of only this item
        client.trash_item(item_key, item["version"])
