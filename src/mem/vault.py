"""Filesystem wrapper for a mem vault: layout, entity discovery, atomic writes,
and idempotent ``init`` -- the layer every later module (index, service) uses.

Discovery prunes directories named ``_*``/``.*`` before descent (``_fulltext``,
``.mem``, ``.obsidian``, per-category ``_drafts`` never surface). Writes are
crash-safe: temp file in the same dir, flush+fsync, ``os.replace``, temp always
unlinked (no survivor on success or exception).
"""
import os
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

from mem.categories import CategoryRegistry, CategorySpec
from mem.config import DEFAULT_CONFIG_TOML, Config, load_config
from mem.errors import NotFoundError
from mem.frontmatter import Document, parse_document
from mem.slugs import dated_filename

_GITIGNORE = "index.db*\nops.db*\n"


class Vault:
    def __init__(self, root: Path, config: Config | None = None):
        self.root = root
        self.config = config if config is not None else load_config(root)
        self.registry = CategoryRegistry.from_config(self.config)

    def mem_dir(self) -> Path:
        return self.root / ".mem"

    def blobs_dir(self) -> Path:
        return self.mem_dir() / "blobs"

    def entity_paths(self) -> Iterator[Path]:
        """Yield every ``*.md`` under root, sorted, pruning ``_*``/``.*`` dirs."""
        found: list[Path] = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = [d for d in dirnames if not d.startswith(("_", "."))]
            found.extend(
                Path(dirpath) / name
                for name in filenames
                if name.endswith(".md") and not name.startswith(".")
            )
        yield from sorted(found)

    def path_for(self, spec: CategorySpec, slug: str, created: datetime) -> Path:
        stem = dated_filename(slug, created.date()) if spec.dated else slug
        return self.root / spec.folder / f"{stem}.md"

    def read_document(self, path: Path) -> Document:
        return parse_document(path.read_text(encoding="utf-8"))

    def atomic_write(self, path: Path, text: str) -> None:
        # newline="" made writes byte-faithful, so utf-8 bytes are the identical payload
        self.atomic_write_bytes(path, text.encode("utf-8"))

    def atomic_write_bytes(self, path: Path, data: bytes) -> None:
        """Crash-safe bytes write for artifacts: temp in the same dir, flush+fsync,
        ``os.replace``, temp always unlinked (same discipline as ``atomic_write``)."""
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".tmp-{path.name}")
        try:
            with open(tmp, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)

    def delete(self, path: Path) -> None:
        try:
            path.unlink()
        except FileNotFoundError as exc:
            raise NotFoundError(str(path)) from exc

    @staticmethod
    def init(root: Path) -> "Vault":
        mem = root / ".mem"
        (mem / "blobs").mkdir(parents=True, exist_ok=True)
        config_path = mem / "config.toml"
        if not config_path.exists():  # never overwrite an edited config
            config_path.write_text(DEFAULT_CONFIG_TOML, encoding="utf-8", newline="\n")
        (mem / ".gitignore").write_text(_GITIGNORE, encoding="utf-8", newline="\n")
        vault = Vault(root)
        for spec in vault.registry.all():
            (root / spec.folder).mkdir(parents=True, exist_ok=True)
        return vault
