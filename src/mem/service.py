"""MemService: single-writer entry to a vault. Task 23 is ``save``'s create leg:
validate -> record pending op -> atomic write -> mark applied + set head -> index,
all under one lock so vault/ops.db/index.db never interleave across writers."""
import logging
import re
import threading
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel

from mem.categories import CategorySpec
from mem.embed import Embedder, get_embedder
from mem.entity import Entity, Provenance, Relation, apply_entity_to_document
from mem.errors import MemError, NotFoundError
from mem.frontmatter import render_document
from mem.ids import new_id
from mem.index_db import all_entities, get_entity, open_index
from mem.ops_db import mark_op, open_ops, record_op, set_head
from mem.revision import compute_revision
from mem.slugs import unique_slug
from mem.sync import index_entity
from mem.vault import Vault

logger = logging.getLogger(__name__)
_DATE_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}-")


class SaveResult(BaseModel):
    id: str
    slug: str
    revision: str
    path: str
    created: bool


class MemService:
    def __init__(self, vault_root: Path, embedder: Embedder | None | str = "auto"):
        self.vault = Vault(vault_root)
        self.vault.mem_dir().mkdir(parents=True, exist_ok=True)
        self.index = open_index(self.vault.mem_dir() / "index.db")
        self.ops = open_ops(self.vault.mem_dir() / "ops.db")
        self._lock = threading.Lock()
        self.dated_categories = {s.name for s in self.vault.registry.all() if s.dated}
        if embedder == "auto":
            try:
                embedder = get_embedder(self.vault.config.search.embedder)
            except MemError as exc:
                logger.warning("embedder unavailable; search will be keyword-only: %s", exc)
                embedder = None
        self.embedder = embedder

    def close(self) -> None:
        self.index.close()
        self.ops.close()

    def save(self, *, category: str | None = None, title: str | None = None,
             body: str = "", project: str | None = None, tags: Sequence[str] = (),
             links: Sequence[tuple[str, str]] = (), status: str | None = None,
             actor: str = "user") -> SaveResult:
        with self._lock:
            return self._create(category, title, body, project, tags, links, status, actor)

    def _create(self, category, title, body, project, tags, links, status, actor) -> SaveResult:
        spec = self.vault.registry.get(category)  # UnknownCategoryError (did-you-mean)
        if not title:
            raise MemError("title is required to create")
        self._check_status(spec, status)
        relations = self._resolve_links(links)  # NotFoundError before any write
        entity_id, now = new_id(), datetime.now(UTC)
        slug = unique_slug(title, entity_id, self._taken_slugs(spec))
        path = self.vault.path_for(spec, slug, now)
        rel = path.relative_to(self.vault.root).as_posix()
        entity = Entity(id=entity_id, category=category, title=title, project=project,
                        tags=list(tags), created=now, updated=now, status=status,
                        provenance=Provenance(writer=actor), relations=relations, body=body)
        doc = apply_entity_to_document(entity, None)
        text = render_document(doc)
        revision = compute_revision(text)
        op_id = record_op(self.ops, actor=actor, op="entity.create",
                          entity_id=entity_id, after_revision=revision)
        try:
            self.vault.atomic_write(path, text)
            mark_op(self.ops, op_id, "applied")
            set_head(self.ops, entity_id, rel, revision)
            index_entity(self.vault, self.index, path, text, doc, entity, self.embedder)
        except Exception:
            self.index.rollback()
            mark_op(self.ops, op_id, "failed")
            raise
        return SaveResult(id=entity_id, slug=slug, revision=revision, path=rel, created=True)

    def _check_status(self, spec: CategorySpec, status: str | None) -> None:
        if status is not None and spec.status is None:
            raise MemError(f"category '{spec.name}' does not support a status")
        if status is not None and status not in spec.status:
            raise MemError(f"invalid status '{status}' for category '{spec.name}'; "
                           f"allowed: {', '.join(spec.status)}")

    def _resolve_links(self, links: Sequence[tuple[str, str]]) -> list[Relation]:
        relations = []
        for target_ref, reltype in links:
            row = get_entity(self.index, target_ref)  # id then slug
            if row is None:
                raise NotFoundError(f"link target '{target_ref}' not found")
            relations.append(Relation(type=reltype, target=row.id))
        return relations

    def _taken_slugs(self, spec: CategorySpec) -> set[str]:
        taken = {e.slug for e in all_entities(self.index)}  # every index slug, cross-category
        for p in (self.vault.root / spec.folder).glob("*.md"):
            taken.add(_DATE_PREFIX.sub("", p.stem, 1) if spec.dated else p.stem)
        return taken
