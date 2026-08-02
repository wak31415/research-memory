"""Zotero-compatible WebDAV storage for imported PDF attachments."""

import hashlib
import zipfile
from io import BytesIO
from urllib.parse import urlsplit

import httpx

# httpx defaults to 5s, which a multi-megabyte PDF PUT exceeds routinely.
DEFAULT_TIMEOUT = 300.0


class ZoteroWebDAV:
    """Write Zotero's ``<key>.zip`` and ``<key>.prop`` WebDAV pair."""

    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        *,
        auth: str = "basic",
        client: httpx.Client | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ):
        parsed = urlsplit(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("WebDAV URL must be an absolute HTTP(S) URL")
        if parsed.username or parsed.password:
            raise ValueError("WebDAV credentials must not be embedded in the URL")
        root = base_url.rstrip("/")
        self.root_url = root if root.rsplit("/", 1)[-1] == "zotero" else f"{root}/zotero"
        if auth not in {"basic", "digest"}:
            raise ValueError("WebDAV auth must be 'basic' or 'digest'")
        credentials = (
            httpx.BasicAuth(username, password)
            if auth == "basic"
            else httpx.DigestAuth(username, password)
        )
        self._client = client or httpx.Client(auth=credentials, timeout=timeout)
        if client is not None:
            client.auth = credentials

    def upload(
        self, attachment_key: str, content: bytes, filename: str, *, mtime: int
    ) -> None:
        digest = hashlib.md5(content, usedforsecurity=False).hexdigest()
        archive = BytesIO()
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zipped:
            zipped.writestr(filename, content)
        zipped_response = self._client.put(
            f"{self.root_url}/{attachment_key}.zip",
            content=archive.getvalue(),
            headers={"Content-Type": "application/zip"},
        )
        zipped_response.raise_for_status()
        properties = (
            f'<properties version="1"><mtime>{mtime}</mtime>'
            f"<hash>{digest}</hash></properties>"
        )
        prop_response = self._client.put(
            f"{self.root_url}/{attachment_key}.prop",
            content=properties,
            headers={"Content-Type": "text/xml"},
        )
        prop_response.raise_for_status()

    def read(self, attachment_key: str) -> tuple[bytes, bytes]:
        """Read one attachment pair, primarily for verification."""
        objects = []
        for suffix in ("zip", "prop"):
            response = self._client.get(f"{self.root_url}/{attachment_key}.{suffix}")
            response.raise_for_status()
            objects.append(response.content)
        return objects[0], objects[1]

    def exists(self, attachment_key: str) -> bool:
        """Return whether this key already has either WebDAV object."""
        for suffix in ("zip", "prop"):
            response = self._client.head(f"{self.root_url}/{attachment_key}.{suffix}")
            if response.status_code != 404:
                response.raise_for_status()
                return True
        return False

    def delete(self, attachment_key: str) -> None:
        """Delete only the two objects belonging to ``attachment_key``."""
        for suffix in ("zip", "prop"):
            response = self._client.delete(f"{self.root_url}/{attachment_key}.{suffix}")
            if response.status_code != 404:
                response.raise_for_status()

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "ZoteroWebDAV":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
