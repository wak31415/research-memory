"""Canonical content and artifact provider contracts, with built-in file providers."""
import hashlib
import io
import json
import mimetypes
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from importlib.metadata import entry_points
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Protocol, runtime_checkable

from mem.errors import MemError, NotFoundError, RevisionMismatchError
from mem.frontmatter import parse_document, render_document
from mem.vault import Vault

STORAGE_ENTRY_POINT = "mem.storage_backends"
ARTIFACT_ENTRY_POINT = "mem.artifact_stores"


def _revision(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_ref(ref: str) -> PurePosixPath:
    path = PurePosixPath(ref)
    if path.is_absolute() or not path.parts or ".." in path.parts:
        raise ValueError(f"unsafe storage reference: {ref}")
    return path


@dataclass(frozen=True)
class StoredContent:
    ref: str
    revision: str
    content: str | None = None
    deleted: bool = False


@dataclass(frozen=True)
class ScanBatch:
    """One backend scan page.

    Incremental providers set ``complete_snapshot=False`` and represent removals
    with ``StoredContent(..., deleted=True)``. Core advances ``cursor`` only after
    every item has reconciled successfully.
    """
    items: Sequence[StoredContent]
    cursor: str | None = None
    complete_snapshot: bool = False


@dataclass(frozen=True)
class ArtifactInfo:
    ref: str
    revision: str
    size: int
    media_type: str


@dataclass(frozen=True)
class InlineAsset:
    """Backend-owned presentation asset referenced by canonical document content."""
    markdown_url: str
    revision: str


@runtime_checkable
class StorageBackend(Protocol):
    def schema(self) -> Mapping[str, object]: ...
    def scan(self, cursor: str | None = None) -> Iterable[StoredContent] | ScanBatch: ...
    def read(self, ref: str) -> StoredContent: ...
    def create(self, ref: str, content: str) -> StoredContent: ...
    def update(self, ref: str, fields: Mapping[str, object],
               if_revision: str) -> StoredContent: ...
    def replace(self, ref: str, content: str, if_revision: str) -> StoredContent: ...
    def delete(self, ref: str, if_revision: str) -> None: ...
    def put_inline_asset(self, ref: str, name: str, content: bytes,
                         media_type: str) -> InlineAsset: ...


@runtime_checkable
class ArtifactStore(Protocol):
    def put(self, ref: str, content: bytes, media_type: str) -> ArtifactInfo: ...
    def open(self, ref: str) -> BinaryIO: ...
    def stat(self, ref: str) -> ArtifactInfo: ...
    def delete(self, ref: str, if_revision: str | None = None) -> None: ...


class LocalArtifactStore:
    def __init__(self, vault: Vault):
        self.vault = vault
        self.root = vault.blobs_dir() / "artifacts"

    def _path(self, ref: str) -> Path:
        return self.root.joinpath(*_safe_ref(ref).parts)

    def _meta(self, ref: str) -> Path:
        path = self._path(ref)
        return path.with_name(f".{path.name}.meta.json")

    def put(self, ref: str, content: bytes,
            media_type: str = "application/octet-stream") -> ArtifactInfo:
        path = self._path(ref)
        self.vault.atomic_write_bytes(path, content)
        info = ArtifactInfo(ref, _revision(content), len(content), media_type)
        self.vault.atomic_write(self._meta(ref), json.dumps(info.__dict__, sort_keys=True))
        return info

    def open(self, ref: str) -> BinaryIO:
        try:
            return io.BytesIO(self._path(ref).read_bytes())
        except FileNotFoundError as exc:
            raise NotFoundError(ref) from exc

    def stat(self, ref: str) -> ArtifactInfo:
        path = self._path(ref)
        try:
            data = path.read_bytes()
        except FileNotFoundError as exc:
            raise NotFoundError(ref) from exc
        media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        try:
            media_type = json.loads(self._meta(ref).read_text())["media_type"]
        except (FileNotFoundError, KeyError, json.JSONDecodeError):
            pass
        return ArtifactInfo(ref, _revision(data), len(data), media_type)

    def delete(self, ref: str, if_revision: str | None = None) -> None:
        info = self.stat(ref)
        if if_revision is not None and info.revision != if_revision:
            raise RevisionMismatchError(if_revision, info.revision)
        self._path(ref).unlink()
        self._meta(ref).unlink(missing_ok=True)


class FileStorageBackend:
    """Adapter over :class:`Vault`; its references are vault-relative paths."""

    def __init__(self, vault: Vault):
        self.vault = vault
        self.artifacts = LocalArtifactStore(vault)

    def _path(self, ref: str) -> Path:
        return self.vault.root.joinpath(*_safe_ref(ref).parts)

    def schema(self) -> Mapping[str, object]:
        return {"categories": [spec.name for spec in self.vault.registry.all()]}

    def scan(self, cursor: str | None = None) -> Iterable[StoredContent]:
        del cursor
        for path in self.vault.entity_paths():
            ref = path.relative_to(self.vault.root).as_posix()
            yield StoredContent(ref, _revision(path.read_bytes()))

    def read(self, ref: str) -> StoredContent:
        try:
            content = self._path(ref).read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            raise NotFoundError(ref) from exc
        return StoredContent(ref, _revision(content.encode()), content)

    def create(self, ref: str, content: str) -> StoredContent:
        if self._path(ref).exists():
            raise MemError(f"content already exists: {ref}")
        self.vault.atomic_write(self._path(ref), content)
        return self.read(ref)

    def _check(self, ref: str, expected: str) -> StoredContent:
        current = self.read(ref)
        if current.revision != expected:
            raise RevisionMismatchError(expected, current.revision)
        return current

    def update(self, ref: str, fields: Mapping[str, object],
               if_revision: str) -> StoredContent:
        current = self._check(ref, if_revision)
        doc = parse_document(current.content or "")
        doc.frontmatter.update(fields)
        return self.replace(ref, render_document(doc), current.revision)

    def replace(self, ref: str, content: str, if_revision: str) -> StoredContent:
        self._check(ref, if_revision)
        self.vault.atomic_write(self._path(ref), content)
        return self.read(ref)

    def delete(self, ref: str, if_revision: str) -> None:
        self._check(ref, if_revision)
        self.vault.delete(self._path(ref))

    def put_inline_asset(self, ref: str, name: str, content: bytes,
                         media_type: str) -> InlineAsset:
        del media_type
        entity = self._path(ref)
        safe_name = _safe_ref(name)
        if len(safe_name.parts) != 1:
            raise ValueError("inline asset name must be a filename")
        relative = PurePosixPath("_assets", entity.stem, safe_name.name)
        self.vault.atomic_write_bytes(entity.parent.joinpath(*relative.parts), content)
        return InlineAsset(relative.as_posix(), _revision(content))


def load_provider(name: str, group: str):
    for provider in entry_points(group=group):
        if provider.name == name:
            return provider.load()
    raise LookupError(f"no provider named '{name}' in entry point group '{group}'")


def open_storage_backend(vault: Vault) -> StorageBackend:
    name = vault.config.storage.backend
    return open_storage_backend_named(vault, name)


def open_storage_backend_named(vault: Vault, name: str) -> StorageBackend:
    if name == "file":
        provider = FileStorageBackend
    elif name == "obsidian":
        from mem.obsidian import ObsidianStorageBackend

        provider = ObsidianStorageBackend
    else:
        provider = load_provider(name, STORAGE_ENTRY_POINT)
    return provider(vault)


def open_artifact_store(vault: Vault) -> ArtifactStore:
    name = vault.config.artifacts.backend
    provider = LocalArtifactStore if name == "local" else load_provider(name, ARTIFACT_ENTRY_POINT)
    return provider(vault)
