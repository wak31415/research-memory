"""MemService: single-writer entry to a vault. Task 23 is ``save``'s create leg:
validate -> record pending op -> atomic write -> mark applied + set head -> index,
all under one lock so vault/ops.db/index.db never interleave across writers."""
import logging
import re
import threading
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from mem.categories import CategorySpec
from mem.editing import apply_patch
from mem.embed import Embedder, get_embedder
from mem.entity import (Entity, Provenance, Relation, apply_entity_to_document,
                        entity_from_document)
from mem.errors import MemError, NotFoundError, RevisionMismatchError
from mem.frontmatter import parse_document, render_document
from mem.idempotency import run_idempotent
from mem.ids import new_id
from mem.index_db import all_entities, get_entity, open_index
from mem.ops_db import mark_op, open_ops, record_op, set_head
from mem.reconcile import absorb_external, heal_pending
from mem.revision import compute_revision
from mem.slugs import unique_slug
from mem.sync import SyncReport, index_entity, sync_vault
from mem.vault import Vault

logger = logging.getLogger(__name__)
_DATE_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}-")
_UNSET: Any = object()  # "caller did not pass this field" -- distinct from None/()


def _kept(value: Any, empty: Any) -> Any:  # omitted (_UNSET) arg -> its create default
    return empty if value is _UNSET else value


def _jsonable(value: Any) -> Any:  # _UNSET arg -> a stable sentinel in the request hash
    return "\x00unset" if value is _UNSET else value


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
        heal_pending(self.vault, self.index, self.ops)  # finish any crash-interrupted write

    def close(self) -> None:
        self.index.close()
        self.ops.close()

    def sync(self, rebuild: bool = False) -> tuple[SyncReport, list[str]]:
        """Rescan the vault, then record human edits as external-change ops."""
        with self._lock:
            report = sync_vault(self.vault, self.index, rebuild=rebuild, embedder=self.embedder)
            return report, absorb_external(self.vault, self.index, self.ops, report)

    def save(self, *, category: str | None = None, title: str | None = _UNSET,
             body: str = "", project: str | None = _UNSET, tags: Sequence[str] = _UNSET,
             links: Sequence[tuple[str, str]] = (), status: str | None = _UNSET,
             actor: str = "user", id: str | None = None,
             if_revision: str | None = None, append: bool = False,
             idempotency_key: str | None = None, scope: str = "local") -> SaveResult:
        def _run() -> SaveResult:
            if append or id is not None:
                return self._write_existing(id, category, title, body, project, tags,
                                            status, if_revision, append, actor)
            return self._create(category, _kept(title, None), body, _kept(project, None),
                                _kept(tags, ()), links, _kept(status, None), actor)
        request = {"category": category, "title": _jsonable(title), "body": body,
                   "project": _jsonable(project), "tags": _jsonable(tags),
                   "links": [list(x) for x in links], "status": _jsonable(status),
                   "actor": actor, "id": id, "if_revision": if_revision, "append": append}
        with self._lock:
            result, _ = run_idempotent(self.ops, scope, "save", idempotency_key,
                                       request, _run, SaveResult)
            return result

    def _write_existing(self, id, category, title, body, project, tags, status,
                        if_revision, append, actor) -> SaveResult:
        """Upsert an existing entity: conditional replace or blind append. The file is
        truth -- mutate the entity parsed from disk in place (unknown frontmatter and
        comments survive; provenance is never reset)."""
        if id is None:
            raise MemError("--id is required to append")
        row = get_entity(self.index, id)  # id then slug
        if row is None:
            raise NotFoundError(f"entity '{id}' not found")
        path = self.vault.root / row.path
        current = path.read_text(encoding="utf-8")
        before = compute_revision(current)  # current file text is the revision authority
        doc = parse_document(current)
        entity = entity_from_document(doc)
        if append:
            if if_revision is not None or category is not None or any(
                    v is not _UNSET for v in (title, project, tags, status)):
                raise MemError("append cannot change metadata or take --if-revision")
            old = entity.body
            entity.body = old.rstrip("\n") + "\n" + body if old else body
            op = "entity.append"
        else:
            if if_revision is None:
                raise MemError("--if-revision is required to replace")
            if before != if_revision:
                raise RevisionMismatchError(if_revision, before)  # nothing written
            if category is not None and category != entity.category:
                raise MemError(f"cannot change category of '{entity.id}'")
            if title is not _UNSET:
                if not title:  # explicit clear of a required field -- refuse before any write
                    raise MemError("title is required")
                entity.title = title
            if project is not _UNSET:
                entity.project = project
            if tags is not _UNSET:
                entity.tags = list(tags)
            if status is not _UNSET:
                self._check_status(self.vault.registry.get(entity.category), status)
                entity.status = status
            entity.body = body
            op = "entity.replace"
        entity.updated = datetime.now(UTC)
        apply_entity_to_document(entity, doc)  # in place: preserves unknown fields byte-exact
        text = render_document(doc)
        after = compute_revision(text)
        op_id = record_op(self.ops, actor=actor, op=op, entity_id=entity.id,
                          before_revision=before, after_revision=after,
                          detail={"path": row.path, "slug": row.slug})
        self._commit(op_id, path, text, doc, entity, row.path, after)
        return SaveResult(id=entity.id, slug=row.slug, revision=after,
                          path=row.path, created=False)

    def edit(self, id_or_slug: str, old_string: str, new_string: str, *,
             if_revision: str | None = None, actor: str = "user",
             idempotency_key: str | None = None, scope: str = "local") -> SaveResult:
        """Apply a str_replace patch to the BODY only (frontmatter untouched),
        reusing the replace leg's op-logged commit. Revision is checked BEFORE
        matching, so a stale revision beats any EditMatchError."""
        def _run() -> SaveResult:
            row = get_entity(self.index, id_or_slug)  # id then slug
            if row is None:
                raise NotFoundError(f"entity '{id_or_slug}' not found")
            if if_revision is None:
                raise MemError("--if-revision is required to edit")
            path = self.vault.root / row.path
            current = path.read_text(encoding="utf-8")
            before = compute_revision(current)  # file text is the revision authority
            if before != if_revision:
                raise RevisionMismatchError(if_revision, before)  # before any matching
            doc = parse_document(current)
            entity = entity_from_document(doc)
            entity.body = apply_patch(entity.body, old_string, new_string, path=row.path)
            entity.updated = datetime.now(UTC)
            apply_entity_to_document(entity, doc)  # in place: unknown frontmatter survives
            text = render_document(doc)
            after = compute_revision(text)
            op_id = record_op(self.ops, actor=actor, op="entity.edit", entity_id=entity.id,
                              before_revision=before, after_revision=after,
                              detail={"path": row.path, "slug": row.slug})
            self._commit(op_id, path, text, doc, entity, row.path, after)
            return SaveResult(id=entity.id, slug=row.slug, revision=after,
                              path=row.path, created=False)
        request = {"id_or_slug": id_or_slug, "old_string": old_string,
                   "new_string": new_string, "if_revision": if_revision, "actor": actor}
        with self._lock:
            result, _ = run_idempotent(self.ops, scope, "edit", idempotency_key,
                                       request, _run, SaveResult)
            return result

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
        op_id = record_op(self.ops, actor=actor, op="entity.create", entity_id=entity_id,
                          after_revision=revision, detail={"path": rel, "slug": slug})
        self._commit(op_id, path, text, doc, entity, rel, revision)
        return SaveResult(id=entity_id, slug=slug, revision=revision, path=rel, created=True)

    def _commit(self, op_id, path, text, doc, entity, rel, revision) -> None:
        """A file that never wrote -> op ``failed``; once it lands the op is ``applied``
        and STAYS applied even if the derived index leg raises (sync heals the index)."""
        try:
            self.vault.atomic_write(path, text)
        except Exception:
            mark_op(self.ops, op_id, "failed")  # file never landed
            raise
        mark_op(self.ops, op_id, "applied")
        set_head(self.ops, entity.id, rel, revision)
        try:
            index_entity(self.vault, self.index, path, text, doc, entity, self.embedder)
        except Exception:
            self.index.rollback()  # derived-only failure; op stays applied, sync heals
            raise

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
