"""Zotero web-API client (mem spec §12): files papers into a Zotero library
from a headless server via api.zotero.org. Accepts an injected
``httpx.Client`` for testing (MockTransport) and defaults to a real one
otherwise.
"""
import hashlib
import time
from pathlib import Path

import httpx

API_VERSION = "3"


class ZoteroWebClient:
    """Talks to api.zotero.org. Every request carries the API key + version
    headers Zotero requires (spec §12: "web API + API key ... works when the
    service runs on a headless remote box")."""

    def __init__(self, api_key: str, library_id: str,
                 base_url: str = "https://api.zotero.org", client: httpx.Client | None = None):
        self.api_key = api_key
        self.library_id = library_id
        self.base_url = base_url.rstrip("/")
        self._client = client or httpx.Client()

    def trash_item(self, item_key: str, version: int) -> None:
        """Move an item to the trash (a normal item update -- syncs to
        desktop clients without a delete-tombstone conflict)."""
        r = self._client.patch(self._url(f"/items/{item_key}"), json={"deleted": 1},
                               headers=self._headers(**{"If-Unmodified-Since-Version": str(version)}))
        r.raise_for_status()

    def list_trash(self, limit: int = 100) -> list[dict]:
        r = self._client.get(self._url(f"/items/trash?limit={limit}"), headers=self._headers())
        r.raise_for_status()
        return r.json()

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "ZoteroWebClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _headers(self, **extra: str) -> dict:
        return {"Zotero-API-Key": self.api_key, "Zotero-API-Version": API_VERSION, **extra}

    def _url(self, path: str) -> str:
        return f"{self.base_url}/users/{self.library_id}{path}"

    @staticmethod
    def resolve_user_id(api_key: str, base_url: str = "https://api.zotero.org",
                        client: httpx.Client | None = None) -> str:
        """Return the numeric userID belonging to *api_key* via /keys/current.

        Lets callers derive the correct library id from the key alone —
        no credential value ever needs to be inspected by a human.
        """
        c = client or httpx.Client()
        try:
            resp = c.get(f"{base_url.rstrip('/')}/keys/current",
                         headers={"Zotero-API-Key": api_key, "Zotero-API-Version": API_VERSION},
                         timeout=10)
            resp.raise_for_status()
            return str(resp.json()["userID"])
        finally:
            if client is None:
                c.close()

    def find_by_doi_or_arxiv(self, doi: str | None = None,
                              arxiv_id: str | None = None) -> dict | None:
        """Search by DOI first, falling back to the arXiv id, so callers can dedupe an
        incoming paper against the library before creating a new item. The ``q=`` search
        is fuzzy, so a candidate counts as a hit ONLY when its data confirms the exact id
        -- ``data.DOI`` for a DOI query, the arXiv id inside ``data.extra`` for an arXiv
        query -- otherwise it is treated as a miss (a fuzzy near-match is not a dedupe)."""
        for query, field in ((doi, "doi"), (arxiv_id, "arxiv")):
            if not query:
                continue
            resp = self._client.get(self._url("/items"), headers=self._headers(),
                                     params={"q": query, "qmode": "everything"})
            resp.raise_for_status()
            for item in resp.json():
                if self._confirms(item, field, query):
                    return item
        return None

    @staticmethod
    def _confirms(item: dict, field: str, query: str) -> bool:
        data = item.get("data", {})
        if field == "doi":
            return (data.get("DOI") or "").strip().lower() == query.strip().lower()
        return query in (data.get("extra") or "")  # arXiv id lives in the extra field

    def create_item(self, metadata: dict) -> str:
        resp = self._client.post(self._url("/items"), headers=self._headers(), json=[metadata])
        resp.raise_for_status()
        return resp.json()["successful"]["0"]["key"]

    def list_children(self, item_key: str) -> list[dict]:
        """The item's child attachments/notes (GET /items/{key}/children) -- used to
        keep ``attach_pdf`` idempotent so a re-ingest never adds a duplicate linked_file."""
        resp = self._client.get(self._url(f"/items/{item_key}/children"), headers=self._headers())
        resp.raise_for_status()
        return resp.json()

    def attach_pdf(self, item_key: str, pdf_path: Path) -> None:
        """v1: registers a ``linked_file`` attachment pointing at ``pdf_path`` on
        disk -- Zotero opens the file from that path directly. This does NOT
        upload the PDF bytes to Zotero storage (the two-step storage upload API
        is a later addition); the path must be reachable from wherever the
        Zotero client that opens the item runs. Idempotent: skip when a linked_file
        child already points at ``pdf_path`` so re-ingest does not duplicate it."""
        target = str(pdf_path)
        for child in self.list_children(item_key):
            data = child.get("data", {})
            if data.get("linkMode") == "linked_file" and data.get("path") == target:
                return  # already attached -> no duplicate
        attachment = {
            "itemType": "attachment",
            "parentItem": item_key,
            "linkMode": "linked_file",
            "title": pdf_path.name,
            "path": str(pdf_path),
            "contentType": "application/pdf",
        }
        resp = self._client.post(self._url("/items"), headers=self._headers(), json=[attachment])
        resp.raise_for_status()

    def attach_pdf_bytes(self, item_key: str, content: bytes, filename: str) -> str | None:
        """Upload a PDF as an imported-file child using Zotero's three-step API."""
        for child in self.list_children(item_key):
            data = child.get("data", {})
            if data.get("linkMode") == "imported_file" and data.get("filename") == filename:
                return None
        attachment = {
            "itemType": "attachment", "parentItem": item_key,
            "linkMode": "imported_file", "title": filename, "filename": filename,
            "contentType": "application/pdf",
        }
        created = self._client.post(
            self._url("/items"), headers=self._headers(), json=[attachment])
        created.raise_for_status()
        attachment_key = created.json()["successful"]["0"]["key"]
        self._attachment_created(attachment_key)
        authorization = self._client.post(
            self._url(f"/items/{attachment_key}/file"),
            headers=self._headers(**{"If-None-Match": "*"}),
            data={
                "md5": hashlib.md5(content, usedforsecurity=False).hexdigest(),
                "filename": filename, "filesize": str(len(content)),
                "mtime": str(time.time_ns() // 1_000_000),
            },
        )
        authorization.raise_for_status()
        upload = authorization.json()
        if upload.get("exists"):
            return attachment_key
        body = upload.get("prefix", "").encode() + content + upload.get("suffix", "").encode()
        sent = self._client.post(
            upload["url"], content=body,
            headers={"Content-Type": upload.get("contentType", "application/octet-stream")},
        )
        sent.raise_for_status()
        registered = self._client.post(
            self._url(f"/items/{attachment_key}/file"), headers=self._headers(),
            data={"upload": upload["uploadKey"]},
        )
        registered.raise_for_status()
        return attachment_key

    def create_webdav_attachment(
        self, item_key: str, content: bytes, filename: str, *, mtime: int
    ) -> str | None:
        """Create imported-file metadata whose bytes live in Zotero WebDAV."""
        metadata = {
            "md5": hashlib.md5(content, usedforsecurity=False).hexdigest(),
            "mtime": str(mtime),
        }
        for child in self.list_children(item_key):
            data = child.get("data", {})
            if data.get("linkMode") == "imported_file" and data.get("filename") == filename:
                attachment_key = child.get("key") or data.get("key")
                updated = self._client.patch(
                    self._url(f"/items/{attachment_key}"),
                    headers=self._headers(**{
                        "If-Unmodified-Since-Version": str(child["version"])}),
                    json=metadata,
                )
                updated.raise_for_status()
                return attachment_key
        attachment = {
            "itemType": "attachment",
            "parentItem": item_key,
            "linkMode": "imported_file",
            "title": filename,
            "filename": filename,
            "contentType": "application/pdf",
            **metadata,
        }
        created = self._client.post(
            self._url("/items"), headers=self._headers(), json=[attachment])
        created.raise_for_status()
        attachment_key = created.json()["successful"]["0"]["key"]
        self._attachment_created(attachment_key)
        return attachment_key

    def _attachment_created(self, attachment_key: str) -> None:
        """Hook for fixture ownership tracking immediately after metadata creation."""

    def ensure_collection(self, name: str) -> str:
        resp = self._client.get(self._url("/collections"), headers=self._headers())
        resp.raise_for_status()
        for collection in resp.json():
            if collection["data"]["name"] == name:
                return collection["data"]["key"]
        resp = self._client.post(self._url("/collections"), headers=self._headers(),
                                  json=[{"name": name}])
        resp.raise_for_status()
        return resp.json()["successful"]["0"]["key"]

    def add_to_collection(self, item_key: str, collection_key: str) -> None:
        item = self.get_item(item_key)
        collections = list(item["data"].get("collections", []))
        if collection_key not in collections:
            collections.append(collection_key)
        resp = self._client.patch(
            self._url(f"/items/{item_key}"), json={"collections": collections},
            headers=self._headers(**{"If-Unmodified-Since-Version": str(item["version"])}))
        resp.raise_for_status()

    def get_item(self, item_key: str) -> dict:
        resp = self._client.get(self._url(f"/items/{item_key}"), headers=self._headers())
        resp.raise_for_status()
        return resp.json()

    def delete_item(self, item_key: str, version: int) -> None:
        """Deletes a single item; Zotero's optimistic-concurrency check requires
        the item's current version. Only ever called for best-effort cleanup of
        test-created items -- never from the paper.ingested filing path."""
        resp = self._client.delete(
            self._url(f"/items/{item_key}"),
            headers=self._headers(**{"If-Unmodified-Since-Version": str(version)}))
        resp.raise_for_status()
