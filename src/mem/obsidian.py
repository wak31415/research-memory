"""Obsidian presentation over the canonical file-backed vault."""
from collections.abc import Callable, Mapping
from typing import Any

from mem.storage import FileStorageBackend
from mem.errors import MemError
from mem.obsidian_dashboards import desired_dashboards, merge_dashboard
from mem.obsidian_views import BASE_MARKER, desired_bases


def reconcile_workspace(vault) -> Mapping[str, object]:
    """Preflight ownership, then update all derived presentation resources."""
    bases = desired_bases()
    dashboards = desired_dashboards(vault)
    rendered: dict[str, str] = {}
    for rel, desired in bases.items():
        path = vault.root / rel
        if path.exists() and not path.read_text(encoding="utf-8").startswith(BASE_MARKER):
            raise MemError(f"{path}: refusing to replace a non-managed base")
        rendered[rel] = desired
    for rel, managed in dashboards.items():
        rendered[rel] = merge_dashboard(vault.root / rel, managed)

    changed, unchanged = [], []
    for rel in sorted(rendered):
        path, desired = vault.root / rel, rendered[rel]
        current = path.read_text(encoding="utf-8") if path.exists() else None
        if current == desired:
            unchanged.append(rel)
            continue
        vault.atomic_write(path, desired)
        changed.append(rel)
    return {"changed": changed, "unchanged": unchanged}


class ObsidianStorageBackend(FileStorageBackend):
    """File storage with an optional derived-presentation reconciliation hook."""

    def __init__(
        self,
        vault,
        *,
        presentation_reconciler: Callable[[Any], Mapping[str, object]] | None = None,
    ):
        super().__init__(vault)
        self._presentation_reconciler = presentation_reconciler or reconcile_workspace

    def reconcile_presentation(self) -> Mapping[str, object]:
        if self._presentation_reconciler is None:
            return {"changed": []}
        return self._presentation_reconciler(self.vault)
