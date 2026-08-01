"""Notion-hosted ArtifactStore with direct and multipart uploads."""
from __future__ import annotations

import io
import json
import math
import mimetypes
import os
import re
import zipfile
from pathlib import Path, PurePosixPath

from mem.errors import MemError, NotFoundError, RevisionMismatchError
from mem.storage import ArtifactInfo

from .backend import revision
from .client import NotionClient

PART_SIZE = 20 * 1024 * 1024

# Cloudflare's WAF in front of file_uploads/*/send scores the raw multipart body
# and 403s scientific text that merely looks attack-shaped -- "x = Concat(a, b)"
# alone is enough, so real Marker output is blocked deterministically (#108).
# Deflating hides the signature (a *stored* zip of the same text is still blocked)
# and Notion accepts application/zip, so text-class artifacts travel packed and are
# unpacked on read. Binaries already pass and keep their Notion preview.
PACKED = (".zip", "application/zip")
WIRE_TYPES = {
    "application/pdf": (".pdf", "application/pdf"),
    "application/json": PACKED,
    "application/jsonl": PACKED,
    "application/x-ndjson": PACKED,
    "application/zip": PACKED,
    "text/plain": PACKED,
    "text/markdown": PACKED,
    "image/png": (".png", "image/png"),
    "image/jpeg": (".jpg", "image/jpeg"),
    "image/gif": (".gif", "image/gif"),
    "image/svg+xml": (".svg", "image/svg+xml"),
}
# Suffixes text artifacts were uploaded under before packing landed; reads still
# have to find those attachments in vaults ingested earlier.
LEGACY_SUFFIXES = (".txt", ".json")


def notion_filename(name: str) -> str:
    """Flatten a nested stable artifact name into a unique upload filename."""
    if "/" not in name:
        return name
    path = PurePosixPath(name)
    suffix = re.sub(r"[^A-Za-z0-9.]", "_", path.suffix)[:20]
    flattened = "__".join(path.parts)
    if suffix:
        flattened = flattened[: -len(path.suffix)]
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", flattened).strip("._-") or "artifact"
    digest = revision(name)[:12]
    safe = safe[: 180 - len(suffix) - len(digest)]
    return f"{safe}--{digest}{suffix}"


def retype(filename: str, suffix: str) -> str:
    current = PurePosixPath(filename).suffix
    return filename if current.lower() == suffix else filename.removesuffix(current) + suffix


def notion_wire_file(filename: str, media_type: str) -> tuple[str, str]:
    """Return a Notion-supported filename/MIME pair without changing the stable ref."""
    try:
        suffix, wire_type = WIRE_TYPES[media_type]
    except KeyError as exc:
        raise MemError(f"unsupported Notion artifact media type: {media_type}") from exc
    return retype(filename, suffix), wire_type


def pack(filename: str, content: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(filename, content)
    return buffer.getvalue()


def unpack(content: bytes) -> bytes:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        return archive.read(archive.namelist()[0])


def upload_file(
    client: NotionClient, filename: str, content: bytes, media_type: str
) -> str:
    """Upload ``content`` under its logical ``filename`` and declared ``media_type``,
    packing it if that type is one Cloudflare would otherwise scan as text."""
    wire_name, wire_type = notion_wire_file(filename, media_type)
    if wire_type == PACKED[1] and media_type != PACKED[1]:
        content = pack(filename, content)
    parts = max(1, math.ceil(len(content) / PART_SIZE))
    payload = {"filename": wire_name, "content_type": wire_type}
    if parts > 1:
        payload.update(mode="multi_part", number_of_parts=parts)
    upload = client.request("POST", "file_uploads", json=payload).json()
    upload_id = upload["id"]
    for index in range(parts):
        chunk = content[index * PART_SIZE : (index + 1) * PART_SIZE]
        data = {"part_number": str(index + 1)} if parts > 1 else None
        client.request(
            "POST",
            f"file_uploads/{upload_id}/send",
            files={"file": (wire_name, chunk, wire_type)},
            data=data,
        )
    if parts > 1:
        client.request("POST", f"file_uploads/{upload_id}/complete", json={})
    return upload_id


class NotionArtifactStore:
    """Artifacts attach to an entity's ``Artifact Files`` property.

    References use ``<entity-ref>::<artifact-name>`` so the store can refresh
    expiring download URLs by retrieving the owning page.
    """

    def __init__(self, vault, *, client: NotionClient | None = None):
        section = vault.config.storage.notion
        token = os.environ.get(section.token_env)
        if not token:
            raise MemError("Notion artifacts require the configured token environment")
        self.client = client or NotionClient(token)
        self.state_path = Path(vault.root) / ".mem" / "notion-provider.json"

    def _state(self):
        try:
            return json.loads(self.state_path.read_text())
        except FileNotFoundError as exc:
            raise NotFoundError("Notion provider state") from exc

    @staticmethod
    def _split(ref: str) -> tuple[str, str]:
        try:
            owner, name = ref.rsplit("::", 1)
        except ValueError as exc:
            raise ValueError("Notion artifact ref must be '<entity-ref>::<name>'") from exc
        path = PurePosixPath(name)
        if not owner or not name or path.is_absolute() or ".." in path.parts:
            raise ValueError("unsafe Notion artifact reference")
        return owner, name

    def _owner(self, ref: str) -> tuple[str, str]:
        owner, name = self._split(ref)
        try:
            return self._state()["pages"][owner]["page_id"], name
        except KeyError as exc:
            raise NotFoundError(owner) from exc

    def put(
        self, ref: str, content: bytes, media_type: str = "application/octet-stream"
    ) -> ArtifactInfo:
        digest = revision(content)
        try:
            current = self.stat(ref)
        except NotFoundError:
            pass
        else:
            if current.revision == digest:
                return ArtifactInfo(ref, digest, len(content), media_type)
        page_id, name = self._owner(ref)
        logical = notion_filename(name)
        remote_name = notion_wire_file(logical, media_type)[0]
        upload_id = upload_file(self.client, logical, content, media_type)
        page = self.client.request("GET", f"pages/{page_id}").json()
        existing = page["properties"]["Artifact Files"].get("files", [])
        files = [
            item for item in existing
            if item.get("name") not in {name, remote_name}
        ]
        files.append(
            {"name": remote_name, "type": "file_upload", "file_upload": {"id": upload_id}}
        )
        self.client.request(
            "PATCH",
            f"pages/{page_id}",
            json={"properties": {"Artifact Files": {"files": files}}},
        )
        return ArtifactInfo(ref, digest, len(content), media_type)

    def _remote(self, ref: str) -> tuple[dict, str]:
        page_id, name = self._owner(ref)
        page = self.client.request("GET", f"pages/{page_id}").json()
        base = notion_filename(name)
        candidates = {name, base}
        suffixes = {suffix for suffix, _ in WIRE_TYPES.values()} | set(LEGACY_SUFFIXES)
        candidates.update(retype(base, suffix) for suffix in suffixes)
        for item in page["properties"]["Artifact Files"].get("files", []):
            if item.get("name") in candidates:
                return item, page_id
        raise NotFoundError(ref)

    def open(self, ref: str):
        item, _ = self._remote(ref)
        file_data = item.get("file")
        if not file_data:
            raise MemError("attached Notion file has no download URL yet")
        content = self.client.download(file_data["url"])
        name = self._split(ref)[1].lower()
        # Only a wrapper is unpacked: an artifact that is itself a .zip is its own
        # payload, and pre-#108 text attachments were stored raw under .txt/.json.
        if str(item.get("name", "")).endswith(PACKED[0]) and not name.endswith(PACKED[0]):
            content = unpack(content)
        return io.BytesIO(content)

    def stat(self, ref: str) -> ArtifactInfo:
        item, _ = self._remote(ref)
        content = self.open(ref).read()
        media_type = item.get("content_type", "application/octet-stream")
        name = self._split(ref)[1].lower()
        if media_type == PACKED[1] and not name.endswith(PACKED[0]):
            # The wire type of a packed artifact says nothing about its payload.
            media_type = mimetypes.guess_type(name)[0] or "text/plain"
        if name.endswith(".md"):
            media_type = "text/markdown"
        elif name.endswith(".jsonl"):
            media_type = "application/jsonl"
        return ArtifactInfo(ref, revision(content), len(content), media_type)

    def delete(self, ref: str, if_revision: str | None = None) -> None:
        if if_revision is not None:
            current = self.stat(ref)
            if current.revision != if_revision:
                raise RevisionMismatchError(if_revision, current.revision)
        item, page_id = self._remote(ref)
        page = self.client.request("GET", f"pages/{page_id}").json()
        files = page["properties"]["Artifact Files"].get("files", [])
        remote_name = item.get("name")
        self.client.request(
            "PATCH",
            f"pages/{page_id}",
            json={
                "properties": {
                    "Artifact Files": {
                        "files": [x for x in files if x.get("name") != remote_name]
                    }
                }
            },
        )
