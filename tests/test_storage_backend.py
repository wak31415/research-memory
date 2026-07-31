from pathlib import Path

import pytest

from mem.errors import NotFoundError, RevisionMismatchError
from mem.obsidian import ObsidianStorageBackend
from mem.storage import FileStorageBackend, load_provider, open_storage_backend_named


def test_file_backend_contract(vault):
    backend = FileStorageBackend(vault)
    text = "---\nid: 01A\ncategory: paper\ntitle: Test\n---\nbody\n"

    created = backend.create("papers/test.md", text)
    assert created.revision == backend.read(created.ref).revision
    assert backend.read(created.ref).content == text
    assert [item.ref for item in backend.scan()] == ["papers/test.md"]

    changed = backend.update(created.ref, {"title": "Changed"}, created.revision)
    assert "title: Changed" in backend.read(changed.ref).content
    with pytest.raises(RevisionMismatchError):
        backend.replace(created.ref, text, created.revision)

    backend.delete(created.ref, changed.revision)
    with pytest.raises(NotFoundError):
        backend.read(created.ref)


def test_provider_loader_uses_named_entry_point(monkeypatch):
    class EP:
        name = "demo"

        def load(self):
            return "provider"

    monkeypatch.setattr("mem.storage.entry_points", lambda group: [EP()])
    assert load_provider("demo", "mem.storage_backends") == "provider"
    with pytest.raises(LookupError, match="missing"):
        load_provider("missing", "mem.storage_backends")


def test_obsidian_is_builtin_file_alias_with_presentation_seam(vault):
    calls = []
    backend = ObsidianStorageBackend(
        vault, presentation_reconciler=lambda target: calls.append(target) or {"changed": ["Home.md"]}
    )

    assert isinstance(open_storage_backend_named(vault, "obsidian"), ObsidianStorageBackend)
    assert backend.reconcile_presentation() == {"changed": ["Home.md"]}
    assert calls == [vault]


def test_file_artifact_store_contract(vault):
    store = FileStorageBackend(vault).artifacts
    saved = store.put("entity/fulltext", b"hello", media_type="text/plain")
    assert store.open(saved.ref).read() == b"hello"
    assert store.stat(saved.ref) == saved
    store.delete(saved.ref, saved.revision)
    with pytest.raises(NotFoundError):
        store.open(saved.ref)


def test_artifact_references_cannot_escape_vault(vault):
    store = FileStorageBackend(vault).artifacts
    with pytest.raises(ValueError):
        store.put("../outside", b"bad")
    assert not (Path(vault.root).parent / "outside").exists()
