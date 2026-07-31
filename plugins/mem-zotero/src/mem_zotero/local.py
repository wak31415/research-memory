"""Local-Zotero client (mem spec §12): reads the Zotero 7 desktop app's
local HTTP API (127.0.0.1:23119) during interactive development -- no API
key needed since it's the same machine's own library. Accepts an injected
``httpx.Client`` for testing (MockTransport) and defaults to a real one
otherwise.
"""
import httpx


class LocalZotero:
    """Talks to the Zotero 7 desktop app's local HTTP API (127.0.0.1:23119) --
    no API key needed since it's the same machine's own library."""

    def __init__(self, base_url: str = "http://127.0.0.1:23119", client: httpx.Client | None = None):
        self.base_url = base_url.rstrip("/")
        self._client = client or httpx.Client()

    def ping(self) -> bool:
        try:
            resp = self._client.get(f"{self.base_url}/connector/ping")
        except httpx.HTTPError:
            return False
        return resp.status_code == 200 and "Zotero is running" in resp.text

    def read_items(self, limit: int = 5) -> list[dict]:
        resp = self._client.get(f"{self.base_url}/api/users/0/items", params={"limit": limit})
        resp.raise_for_status()
        return resp.json()
