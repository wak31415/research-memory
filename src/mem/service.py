"""MemService: single-writer entry to a vault. Task 23 is ``save``'s create leg:
validate -> record pending op -> atomic write -> mark applied + set head -> index,
all under one lock so vault/ops.db/index.db never interleave across writers."""
import hashlib
import json
import logging
import re
import threading
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from mem.actions import ActionRegistry
from mem.artifacts import validate_artifact_path
from mem.backend_migration import cleanup as cleanup_backend
from mem.backend_migration import migrate as migrate_backend
from mem.blocks_v1 import verify_locator
from mem.categories import CategorySpec
from mem.config import DEFAULT_CONFIG_TOML, load_config
from mem.editing import apply_patch
from mem.embed import Embedder, get_embedder
from mem.entity import (KNOWN_FIELDS, ArtifactDecl, Entity, Provenance, Relation,
                        apply_entity_to_document, entity_from_document, format_ts)
from mem.errors import MemError, NotFoundError, RevisionMismatchError
from mem.events import EventBus
from mem.frontmatter import parse_document, render_document
from mem.idempotency import run_idempotent
from mem.ids import new_id
from mem.jobs import JobQueue
from mem.index_db import (
    EntityRow, _from_row, all_entities, delete_entity, get_entity,
    mark_full_sync_complete, open_index, requires_full_sync,
)
from mem.ops_db import (delete_head, log_search, mark_op, open_ops, pending_ops,
                        record_op, set_head, set_op_after_revision)
from mem.plugins.registry import PluginContext, PluginRegistry, load_plugins
from mem.reconcile import absorb_external, heal_pending
from mem.revision import compute_revision
from mem.search import Locator, SearchFilters, SearchResult, _filter_clause, search as run_search
from mem.slugs import unique_slug
from mem.storage import (FileStorageBackend, InlineAsset, open_artifact_store,
                         open_storage_backend, open_storage_backend_named)
from mem.sync import SyncReport, _json_safe, index_entity, sync_backend
from mem.traversal import Edge, traverse
from mem.vault import Vault

logger = logging.getLogger(__name__)
_DATE_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}-")
_UNSET: Any = object()  # "caller did not pass this field" -- distinct from None/()


def _kept(value: Any, empty: Any) -> Any:  # omitted (_UNSET) arg -> its create default
    return empty if value is _UNSET else value


def _jsonable(value: Any) -> Any:  # _UNSET arg -> a stable sentinel in the request hash
    return "\x00unset" if value is _UNSET else value


def _project_values(project: Any, projects: Any) -> Any:
    """Normalize the deprecated singular alias without losing omitted-vs-clear."""
    if project is not _UNSET and projects is not _UNSET:
        raise MemError("pass either project or projects, not both")
    if project is not _UNSET:
        return [] if project is None else [project]
    if projects is _UNSET:
        return _UNSET
    if projects is None:
        return []
    if isinstance(projects, str):
        raise MemError("projects must be a sequence of project keys")
    return list(projects)


_FIELD_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]*$")  # namespaced key: the category-add token rule


def _validate_set_fields(fields: Mapping[str, Any]) -> None:
    """Reject bad namespaced keys BEFORE any write: slug-shaped, not colliding with a
    known field or ``body``, and (unless None -> delete) JSON-serializable."""
    for key, value in fields.items():
        if not _FIELD_SLUG.match(key):
            raise MemError(f"invalid namespaced field '{key}': slug chars only ([a-z0-9-])")
        if key in KNOWN_FIELDS or key == "body":
            raise MemError(f"namespaced field '{key}' collides with a reserved field")
        if value is not None:
            try:
                json.dumps(value)
            except (TypeError, ValueError) as exc:
                raise MemError(f"namespaced field '{key}' value is not JSON-serializable") from exc


def _apply_set_fields(doc, fields: Mapping[str, Any]) -> None:
    """Set/delete ONLY the named namespaced keys on the parsed doc (a None value deletes
    the table); every other frontmatter key and comment is left byte-untouched."""
    for key, value in fields.items():
        if value is None:
            doc.frontmatter.pop(key, None)
        else:
            doc.frontmatter[key] = value


class SaveResult(BaseModel):
    id: str
    slug: str
    revision: str
    path: str
    created: bool


class ForgetResult(BaseModel):
    id: str
    slug: str
    deleted: bool


class ArtifactContent(BaseModel):
    path: str
    media_type: str
    revision: str
    text: str


class BlockSibling(BaseModel):
    block_id: str
    ordinal: int
    text: str


class BlockRead(BaseModel):
    block_id: str
    text: str
    section_path: str | None
    page: int | None
    ordinal: int
    locator: Locator
    context: list[BlockSibling] = []


class ReadResult(BaseModel):
    id: str
    slug: str
    category: str
    title: str
    revision: str
    project: str | None
    projects: list[str]
    project_key: str | None
    tags: list[str]
    status: str | None
    outcome: str | None
    estimated_gpu_hours: float | None
    estimated_impact: str | None
    created: str
    updated: str
    body: str
    frontmatter: dict
    links: list[Edge] | None = None


class MemService:
    def __init__(self, vault_root: Path, embedder: Embedder | None | str = "auto",
                 plugins: bool = True):
        self.vault = Vault(vault_root)
        self.vault.mem_dir().mkdir(parents=True, exist_ok=True)
        self.storage = open_storage_backend(self.vault)
        self.artifact_store = open_artifact_store(self.vault)
        self.index = open_index(self.vault.mem_dir() / "index.db")
        self.ops = open_ops(self.vault.mem_dir() / "ops.db")
        self.events = EventBus(self.ops)
        self.jobs = JobQueue(self.ops)  # enqueue side uses the service conn; worker gets its own
        self._lock = threading.Lock()
        self._lock_owner: int | None = None  # thread holding _lock -> reentrancy guard
        # Apply plugin contributions before dated_categories/embedder/save read them:
        # categories -> vault.registry, handlers -> events, job types -> queue.
        self.plugin_registry = PluginRegistry(self.vault.registry, self.events, self.jobs)
        self.plugins = load_plugins(self.plugin_registry) if plugins else []
        self.plugin_contexts = {name: PluginContext(name, self) for name in self.plugins}
        self.actions = ActionRegistry(self.jobs, PluginContext("core", self))
        self._apply_contributions()  # events/jobs/actions get their owning plugin's ctx
        self.dated_categories = {s.name for s in self.vault.registry.all() if s.dated}
        if embedder == "auto":
            try:
                embedder = get_embedder(self.vault.config.search.embedder)
            except Exception as exc:
                # Any load failure (missing package, unknown prefix, unreachable
                # or misnamed model repo) degrades to keyword-only search rather
                # than taking down every MemService, and with it ``mem serve``.
                logger.warning("embedder unavailable; search will be keyword-only: %s", exc)
                embedder = None
        self.embedder = embedder
        heal_pending(
            self.vault, self.index, self.ops, self.storage)  # finish crash-interrupted writes

    def _apply_contributions(self) -> None:
        """Wire buffered plugin contributions with their owning PluginContext. Event
        and job handlers are wrapped so plugin code sees ``(payload, ctx)`` while the
        EventBus/JobQueue payload-only contract is unchanged; actions register into the
        ActionRegistry. Direct service-level registrations keep payload-only signatures."""
        reg = self.plugin_registry
        for pname, name, handler, hname in reg.event_handlers:
            ctx = self.plugin_contexts[pname]
            self.events.register(name, lambda p, h=handler, c=ctx: h(p, c), hname)
        for pname, jtype, handler in reg.job_types:
            ctx = self.plugin_contexts[pname]
            self.jobs.register(jtype, lambda p, h=handler, c=ctx: h(p, c))
        for pname, spec in reg.actions:
            self.actions.add(spec, self.plugin_contexts[pname])

    @contextmanager
    def _write_lock(self):
        """The single-writer lock, guarded against re-entry. ``_lock`` is NOT reentrant,
        so a write-path event handler that writes synchronously (its ``emit`` runs while
        THIS thread already holds the lock) would deadlock; detect the owning thread and
        refuse with a clear error instead. Containment routes the raised error to the
        events log and the outer write still lands -- handlers must enqueue a job."""
        if self._lock_owner == threading.get_ident():
            raise MemError("write-path event handlers must not write synchronously; "
                           "enqueue a job instead")
        with self._lock:
            self._lock_owner = threading.get_ident()
            try:
                yield
            finally:
                self._lock_owner = None

    def close(self) -> None:
        self.index.close()
        self.ops.close()

    def sync(self, rebuild: bool = False) -> tuple[SyncReport, list[str]]:
        """Rescan the vault, then record human edits as external-change ops."""
        with self._write_lock():
            cursor_path = self.vault.mem_dir() / "cursors" / (
                f"{self.vault.config.storage.backend}.cursor")
            cursor = None
            full_sync = rebuild or requires_full_sync(self.index)
            if full_sync:
                cursor_path.unlink(missing_ok=True)
            else:
                try:
                    cursor = cursor_path.read_text(encoding="utf-8")
                except FileNotFoundError:
                    pass
            report = sync_backend(
                self.vault, self.storage, self.index, rebuild=rebuild,
                embedder=self.embedder, cursor=cursor,
                artifact_store=self.artifact_store)
            if report.next_cursor is not None and not report.errors:
                self.vault.atomic_write(cursor_path, report.next_cursor)
            if not report.errors:
                mark_full_sync_complete(self.index)
            return report, absorb_external(self.vault, self.index, self.ops, report)

    def save(self, *, category: str | None = None, title: str | None = _UNSET,
             body: str = _UNSET, project: str | None = _UNSET, tags: Sequence[str] = _UNSET,
             projects: Sequence[str] | None = _UNSET, project_key: str | None = _UNSET,
             links: Sequence[tuple[str, str]] = (), status: str | None = _UNSET,
             outcome: str | None = _UNSET, estimated_gpu_hours: float | None = _UNSET,
             estimated_impact: str | None = _UNSET,
             actor: str = "user", id: str | None = None,
             if_revision: str | None = None, append: bool = False,
             set_fields: Mapping[str, Any] | None = None,
             idempotency_key: str | None = None, scope: str = "local") -> SaveResult:
        if set_fields is not None:  # slug/collision/serializable checks BEFORE any write
            _validate_set_fields(set_fields)
        project_values = _project_values(project, projects)
        def _run() -> SaveResult:
            if append or id is not None:
                if links:  # links are frontmatter relations set at create time only
                    raise MemError("links are only accepted on create; use the link verb")
                return self._write_existing(
                    id, category, title, body, project_values, project_key, tags, status,
                    outcome, estimated_gpu_hours, estimated_impact, if_revision, append,
                    set_fields, actor)
            return self._create(
                category, _kept(title, None), _kept(body, ""),
                _kept(project_values, ()), _kept(project_key, None), _kept(tags, ()), links,
                status, _kept(outcome, None), _kept(estimated_gpu_hours, None),
                _kept(estimated_impact, None), set_fields, actor)
        request = {"category": category, "title": _jsonable(title), "body": _jsonable(body),
                   "project": _jsonable(project), "projects": _jsonable(projects),
                   "project_key": _jsonable(project_key), "tags": _jsonable(tags),
                   "links": [list(x) for x in links], "status": _jsonable(status),
                   "outcome": _jsonable(outcome),
                   "estimated_gpu_hours": _jsonable(estimated_gpu_hours),
                   "estimated_impact": _jsonable(estimated_impact),
                   "actor": actor, "id": id, "if_revision": if_revision, "append": append,
                   "set_fields": set_fields}
        with self._write_lock():
            result, _ = run_idempotent(self.ops, scope, "save", idempotency_key,
                                       request, _run, SaveResult)
            return result

    def _write_existing(self, id, category, title, body, projects, project_key, tags,
                        status, outcome, estimated_gpu_hours, estimated_impact,
                        if_revision, append, set_fields, actor) -> SaveResult:
        """Upsert an existing entity: conditional replace or blind append. The file is
        truth -- mutate the entity parsed from disk in place (unknown frontmatter and
        comments survive; provenance is never reset)."""
        if id is None:
            raise MemError("--id is required to append")
        row = get_entity(self.index, id)  # id then slug
        if row is None:
            raise NotFoundError(f"entity '{id}' not found")
        path = self.vault.root / row.path
        stored = self.storage.read(row.path)
        current, before = stored.content or "", stored.revision
        doc = parse_document(current)
        entity = entity_from_document(doc)
        if append:
            if (if_revision is not None or category is not None or set_fields is not None
                    or any(v is not _UNSET for v in (
                        title, projects, project_key, tags, status, outcome,
                        estimated_gpu_hours, estimated_impact))):
                raise MemError("append cannot change metadata or take --if-revision")
            if body is _UNSET:  # append has nothing to append without a body
                raise MemError("append requires a body")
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
            try:
                if projects is not _UNSET:
                    entity.projects = list(projects)
                if project_key is not _UNSET and project_key != entity.project_key:
                    raise MemError("project_key is immutable")
                if tags is not _UNSET:
                    entity.tags = list(tags)
                if status is not _UNSET:
                    self._check_status(self.vault.registry.get(entity.category), status)
                    entity.status = status
                if outcome is not _UNSET:
                    entity.outcome = outcome
                if estimated_gpu_hours is not _UNSET:
                    entity.estimated_gpu_hours = estimated_gpu_hours
                if estimated_impact is not _UNSET:
                    entity.estimated_impact = estimated_impact
            except ValidationError as exc:
                raise MemError(str(exc)) from exc
            if body is not _UNSET:  # omitted -> keep current body; explicit "" clears it
                entity.body = body
            op = "entity.replace"
        entity.updated = datetime.now(UTC)
        apply_entity_to_document(entity, doc)  # in place: preserves unknown fields byte-exact
        if set_fields:  # namespaced writes: only the named keys touched (replace requires if_rev)
            _apply_set_fields(doc, set_fields)
        text = render_document(doc)
        after = compute_revision(text)
        op_id = record_op(self.ops, actor=actor, op=op, entity_id=entity.id,
                          before_revision=before, after_revision=after,
                          detail={"path": row.path, "slug": row.slug})
        stored = self._commit(
            op_id, path, text, doc, entity, row.path, after, row.slug, actor,
            expected_revision=before)
        return SaveResult(id=entity.id, slug=row.slug, revision=stored.revision,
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
            stored = self.storage.read(row.path)
            current, before = stored.content or "", stored.revision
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
            stored = self._commit(
                op_id, path, text, doc, entity, row.path, after, row.slug, actor,
                expected_revision=before)
            return SaveResult(id=entity.id, slug=row.slug, revision=stored.revision,
                              path=row.path, created=False)
        request = {"id_or_slug": id_or_slug, "old_string": old_string,
                   "new_string": new_string, "if_revision": if_revision, "actor": actor}
        with self._write_lock():
            result, _ = run_idempotent(self.ops, scope, "edit", idempotency_key,
                                       request, _run, SaveResult)
            return result

    def link(self, source: str, target: str, *, reltype: str = "relates-to",
             remove: bool = False, if_revision: str, actor: str = "user",
             idempotency_key: str | None = None, scope: str = "local") -> SaveResult:
        """Add or remove a typed relation on the SOURCE entity's frontmatter (target
        stored as an immutable id). A duplicate add is a content no-op -- nothing is
        written; removing an absent relation raises NotFoundError."""
        def _run() -> SaveResult:
            row = get_entity(self.index, source)  # id then slug
            if row is None:
                raise NotFoundError(f"entity '{source}' not found")
            target_row = get_entity(self.index, target)  # id then slug
            if target_row is None:
                raise NotFoundError(f"link target '{target}' not found")
            path = self.vault.root / row.path
            stored = self.storage.read(row.path)
            current, before = stored.content or "", stored.revision
            if before != if_revision:
                raise RevisionMismatchError(if_revision, before)  # nothing written
            doc = parse_document(current)
            entity = entity_from_document(doc)
            rel = Relation(type=reltype, target=target_row.id)
            present = rel in entity.relations
            if remove:
                if not present:
                    raise NotFoundError(
                        f"relation '{reltype}' -> '{target_row.id}' not found on '{source}'")
                entity.relations = [r for r in entity.relations if r != rel]
                op = "entity.unlink"
            else:
                if present:  # idempotent by content -- no-op success, nothing written
                    return SaveResult(id=entity.id, slug=row.slug, revision=before,
                                      path=row.path, created=False)
                entity.relations = [*entity.relations, rel]
                op = "entity.link"
            entity.updated = datetime.now(UTC)
            apply_entity_to_document(entity, doc)  # in place: unknown frontmatter survives
            text = render_document(doc)
            after = compute_revision(text)
            op_id = record_op(self.ops, actor=actor, op=op, entity_id=entity.id,
                              before_revision=before, after_revision=after,
                              detail={"path": row.path, "slug": row.slug,
                                      "target": target_row.id, "reltype": reltype})
            stored = self._commit(
                op_id, path, text, doc, entity, row.path, after, row.slug, actor,
                expected_revision=before)
            return SaveResult(id=entity.id, slug=row.slug, revision=stored.revision,
                              path=row.path, created=False)
        request = {"source": source, "target": target, "reltype": reltype, "remove": remove,
                   "if_revision": if_revision, "actor": actor}
        with self._write_lock():
            result, _ = run_idempotent(self.ops, scope, "link", idempotency_key,
                                       request, _run, SaveResult)
            return result

    def forget(self, id_or_slug: str, *, if_revision: str, actor: str = "user",
              idempotency_key: str | None = None, scope: str = "local") -> dict:
        """Revision-guarded hard delete: op pending -> file unlink -> applied +
        delete_head + index delete_entity (which cleans FTS/vectors/blocks/relations,
        demoting incoming relations to unresolved)."""
        def _run() -> ForgetResult:
            row = get_entity(self.index, id_or_slug)  # id then slug
            if row is None:
                raise NotFoundError(f"entity '{id_or_slug}' not found")
            before = self.storage.read(row.path).revision
            if before != if_revision:
                raise RevisionMismatchError(if_revision, before)  # nothing deleted
            op_id = record_op(self.ops, actor=actor, op="entity.forget", entity_id=row.id,
                              before_revision=before, detail={"path": row.path, "slug": row.slug})
            try:
                self.storage.delete(row.path, before)
            except Exception:
                mark_op(self.ops, op_id, "failed")  # file never removed
                raise
            mark_op(self.ops, op_id, "applied")
            delete_head(self.ops, row.id)
            self.events.emit("entity.deleted", {"id": row.id, "slug": row.slug, "actor": actor})
            try:
                delete_entity(self.index, row.id)
                self.index.commit()
            except Exception:
                self.index.rollback()  # durable delete landed; op stays applied, sync heals
                logger.warning("index delete failed for %s; op applied, sync will heal", row.id,
                               exc_info=True)
            return ForgetResult(id=row.id, slug=row.slug, deleted=True)
        request = {"id_or_slug": id_or_slug, "if_revision": if_revision, "actor": actor}
        with self._write_lock():
            result, _ = run_idempotent(self.ops, scope, "forget", idempotency_key,
                                       request, _run, ForgetResult)
            return result.model_dump()

    def read(self, id_or_slug: str, *, with_links: bool = False, direction: str = "both",
             rel: str | None = None, depth: int = 1) -> ReadResult:
        """id-then-slug via the index; revision/frontmatter/body read fresh off the live file (truth)."""
        row = get_entity(self.index, id_or_slug)  # id then slug
        if row is None:
            raise NotFoundError(f"entity '{id_or_slug}' not found")
        stored = self.storage.read(row.path)
        text = stored.content or ""
        doc = parse_document(text)
        entity = entity_from_document(doc)
        links = (traverse(self.index, entity.id, direction, [rel] if rel else None, depth)
                if with_links else None)
        return ReadResult(id=entity.id, slug=row.slug, category=entity.category,
                          title=entity.title, revision=stored.revision,
                          project=entity.project, projects=entity.projects,
                          project_key=entity.project_key, tags=entity.tags,
                          status=entity.status, outcome=entity.outcome,
                          estimated_gpu_hours=entity.estimated_gpu_hours,
                          estimated_impact=entity.estimated_impact,
                          created=format_ts(entity.created), updated=format_ts(entity.updated),
                          body=entity.body, frontmatter=_json_safe(doc.frontmatter), links=links)

    def search(self, query: str, filters: SearchFilters | None = None,
              limit: int = 20) -> list[SearchResult]:
        """Hybrid search wired to this vault's embedder + dated categories; logs every call."""
        return run_search(self.index, query, filters=filters, embedder=self.embedder,
                          limit=limit, dated_categories=frozenset(self.dated_categories),
                          log_fn=lambda d: log_search(self.ops, query, d))

    def status(self) -> dict:
        """Vault root, derived-index counts, embedder model (or None), pending op count."""
        entities = self.index.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
        blocks = self.index.execute("SELECT COUNT(*) FROM blocks").fetchone()[0]
        has_vectors = self.index.execute(
            "SELECT 1 FROM sqlite_master WHERE name='vectors'").fetchone()
        vectors = (self.index.execute("SELECT COUNT(*) FROM vectors").fetchone()[0]
                  if has_vectors else 0)
        return {"vault_root": str(self.vault.root), "entities": entities, "blocks": blocks,
               "vectors": vectors, "embedder": self.embedder.model_id if self.embedder else None,
               "pending_ops": len(pending_ops(self.ops))}

    def portable_schema(self) -> dict:
        return {"categories": {
            spec.name: spec.model_dump() for spec in self.vault.registry.all()
        }, "relations": [shape.model_dump() for shape in self.vault.config.relations.declared]}

    def schema_diff(self) -> dict:
        portable = self.portable_schema()
        method = getattr(self.storage, "schema_diff", None)
        return method(portable) if method else {"portable": portable, "backend": self.storage.schema()}

    def schema_apply(self) -> dict:
        method = getattr(self.storage, "schema_apply", None)
        result = (
            method(self.portable_schema())
            if method else {"applied": [], "destructive": False}
        )
        reconcile = getattr(self.storage, "reconcile_presentation", None)
        if reconcile is not None:
            result["presentation"] = reconcile()
        return result

    def schema_import(self) -> dict:
        method = getattr(self.storage, "schema_import", None)
        if method is None:
            return {"imported": []}
        imported = method(self.portable_schema())
        categories = imported.get("categories", {})
        known = {spec.name for spec in self.vault.registry.all()}
        additions = []
        for name, values in categories.items():
            if name in known:
                continue
            spec = CategorySpec(name=name, **(values or {}))
            self.vault.registry.add(spec)
            additions.append(spec)
        relations = imported.get("relations", [])
        existing = {tuple(shape.model_dump().values())
                    for shape in self.vault.config.relations.declared}
        new_relations = [shape for shape in relations
                         if (shape["type"], shape.get("source", shape.get("from")),
                             shape.get("target", shape.get("to"))) not in existing]
        if additions or new_relations:
            path = self.vault.mem_dir() / "config.toml"
            text = path.read_text(encoding="utf-8")
            for spec in additions:
                text += f"\n[categories.{spec.name}]\nfolder = \"{spec.folder}\"\n"
                if spec.dated:
                    text += "dated = true\n"
                if spec.external:
                    text += "external = true\n"
                if spec.status:
                    text += "status = [" + ", ".join(f'"{s}"' for s in spec.status) + "]\n"
            for shape in new_relations:
                source, target = shape.get("source", shape.get("from")), shape.get(
                    "target", shape.get("to"))
                text += (f'\n[[relations.declared]]\ntype = "{shape["type"]}"\n'
                         f'source = "{source}"\ntarget = "{target}"\n')
            self.vault.atomic_write(path, text)
            self.vault.config = load_config(self.vault.root)
        return {"imported_categories": [spec.name for spec in additions],
                "imported_relations": len(new_relations), "schema": imported}

    def schema_repair(self, *, confirmed: bool) -> dict:
        if not confirmed:
            raise MemError("schema repair requires explicit confirmation")
        method = getattr(self.storage, "schema_repair", None)
        return (method(self.portable_schema(), confirmed=True) if method
                else {"repaired": [], "legacy_retained": True})

    def schema_category_add(self, name: str, *, folder: str | None = None,
                            dated: bool = False, external: bool = False,
                            status: Sequence[str] = ()) -> dict:
        tokens = [name, folder, *status]
        if any(value is not None and not _FIELD_SLUG.fullmatch(value) for value in tokens):
            raise MemError("category names, folders, and statuses must be slug tokens")
        spec = CategorySpec(
            name=name, folder=folder, dated=dated, external=external,
            status=list(status) or None)
        self.vault.registry.add(spec)
        path = self.vault.mem_dir() / "config.toml"
        text = (path.read_text(encoding="utf-8")
                if path.exists() else DEFAULT_CONFIG_TOML)
        addition = f"\n[categories.{name}]\nfolder = \"{spec.folder}\"\n"
        if dated:
            addition += "dated = true\n"
        if external:
            addition += "external = true\n"
        if status:
            addition += "status = [" + ", ".join(f'"{item}"' for item in status) + "]\n"
        self.vault.atomic_write(path, text + addition)
        self.vault.config = load_config(self.vault.root)
        self.dated_categories = {
            item.name for item in self.vault.registry.all() if item.dated}
        return spec.model_dump()

    def schema_relation_add(self, type: str, *, source: str, target: str) -> dict:
        if any(not _FIELD_SLUG.fullmatch(value) for value in (type, source, target)):
            raise MemError("relation type and categories must be slug tokens")
        self.vault.registry.get(source)
        self.vault.registry.get(target)
        item = {"type": type, "source": source, "target": target}
        if item in [shape.model_dump() for shape in self.vault.config.relations.declared]:
            raise MemError("relation shape is already declared")
        path = self.vault.mem_dir() / "config.toml"
        text = (path.read_text(encoding="utf-8")
                if path.exists() else DEFAULT_CONFIG_TOML)
        text += (f'\n[[relations.declared]]\ntype = "{type}"\n'
                 f'source = "{source}"\ntarget = "{target}"\n')
        self.vault.atomic_write(path, text)
        self.vault.config = load_config(self.vault.root)
        return item

    def backend_migrate(self, *, to: str, copy: bool, verify: bool,
                        cutover: bool) -> dict:
        source_name = self.vault.config.storage.backend
        return migrate_backend(
            self.vault, self.storage, open_storage_backend_named(self.vault, to),
            source_name=source_name, target_name=to, copy=copy,
            verify=verify, cutover=cutover)

    def backend_cleanup(self, *, migration: str, source: bool,
                        confirm: str) -> dict:
        record_path = self.vault.mem_dir() / "migrations" / f"{migration}.json"
        try:
            record = json.loads(record_path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise MemError(f"unknown migration '{migration}'") from exc
        backend = open_storage_backend_named(self.vault, record["source"])
        return cleanup_backend(
            self.vault, backend, migration_id=migration,
            confirm=confirm, source_flag=source)

    def read_artifact(self, id_or_slug: str, artifact_id: str) -> ArtifactContent:
        """Fetch a declared artifact through its owning store.

        ``artifact:<ref>`` declarations resolve through the configured
        :class:`ArtifactStore`; vault-relative paths retain the legacy file behavior.
        """
        row = get_entity(self.index, id_or_slug)  # id then slug
        if row is None:
            raise NotFoundError(f"entity '{id_or_slug}' not found")
        art = self.index.execute(
            "SELECT path, media_type, revision FROM artifacts "
            "WHERE entity_id = ? AND artifact_id = ?", (row.id, artifact_id)).fetchone()
        if art is None:
            raise NotFoundError(f"artifact '{artifact_id}' not declared on '{id_or_slug}'")
        location = art["path"]
        if location.startswith("artifact:"):
            ref = location.removeprefix("artifact:")
            info = self.artifact_store.stat(ref)
            with self.artifact_store.open(ref) as stream:
                content = stream.read()
            try:
                text = content.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise MemError(
                    f"artifact '{artifact_id}' is binary; use ArtifactStore.open"
                ) from exc
            return ArtifactContent(
                path=location, media_type=info.media_type,
                revision=info.revision, text=text)
        full = validate_artifact_path(self.vault.root, location)
        if not full.exists():
            raise NotFoundError(f"artifact file missing: {location}")
        return ArtifactContent(path=location, media_type=art["media_type"],
                               revision=art["revision"], text=full.read_text(encoding="utf-8"))

    def attach_artifact(self, id_or_slug: str, *, artifact: ArtifactDecl,
                        content: bytes | None = None, blocks_content: str | None = None,
                        if_revision: str | None = None, actor: str = "user",
                        idempotency_key: str | None = None, scope: str = "local") -> SaveResult:
        """Write an artifact's bytes (and any declared blocks sidecar) atomically BEFORE
        the entity manifest (spec §4 producers rule), then op-log the manifest change with
        replace-by-artifact-id semantics through the shared commit path. index_entity then
        derives the artifact/sidecar revisions and ingests the sidecar blocks. if_revision is
        REQUIRED: the manifest write can lose content, so a blind append is never allowed."""
        if blocks_content is not None and artifact.blocks is None:
            raise MemError("blocks_content requires the artifact to declare a blocks sidecar")
        def _run() -> SaveResult:
            row = get_entity(self.index, id_or_slug)  # id then slug -- NotFoundError
            if row is None:
                raise NotFoundError(f"entity '{id_or_slug}' not found")
            art_path = (validate_artifact_path(self.vault.root, artifact.path)
                        if artifact.path is not None else None)
            blocks_path = (validate_artifact_path(self.vault.root, artifact.blocks)
                           if artifact.blocks is not None else None)
            if if_revision is None:
                raise MemError("--if-revision is required to attach an artifact")
            path = self.vault.root / row.path
            stored = self.storage.read(row.path)
            current, before = stored.content or "", stored.revision
            if before != if_revision:
                raise RevisionMismatchError(if_revision, before)  # nothing written
            if content is not None and art_path is None:
                raise MemError("artifact bytes require a vault-relative path")
            if content is not None:  # bytes land BEFORE the manifest (readers never see a partial)
                self.vault.atomic_write_bytes(art_path, content)
            if blocks_content is not None:
                self.vault.atomic_write_bytes(blocks_path, blocks_content.encode("utf-8"))
            doc = parse_document(current)
            entity = entity_from_document(doc)
            if any(a.id == artifact.id for a in entity.artifacts):  # same id -> replace decl
                entity.artifacts = [artifact if a.id == artifact.id else a for a in entity.artifacts]
            else:  # new id -> append
                entity.artifacts = [*entity.artifacts, artifact]
            entity.updated = datetime.now(UTC)
            apply_entity_to_document(entity, doc)  # artifacts is a KNOWN field
            text = render_document(doc)
            after = compute_revision(text)
            op_id = record_op(self.ops, actor=actor, op="entity.attach-artifact",
                              entity_id=entity.id, before_revision=before, after_revision=after,
                              detail={"path": row.path, "slug": row.slug, "artifact_id": artifact.id})
            stored = self._commit(
                op_id, path, text, doc, entity, row.path, after, row.slug, actor,
                expected_revision=before)
            return SaveResult(id=entity.id, slug=row.slug, revision=stored.revision,
                              path=row.path, created=False)
        request = {"id_or_slug": id_or_slug, "artifact": artifact.model_dump(),
                   "content_sha256": hashlib.sha256(content).hexdigest() if content is not None else None,
                   "blocks_sha256": (hashlib.sha256(blocks_content.encode("utf-8")).hexdigest()
                                     if blocks_content is not None else None),
                   "if_revision": if_revision, "actor": actor}
        with self._write_lock():
            result, _ = run_idempotent(self.ops, scope, "attach-artifact", idempotency_key,
                                       request, _run, SaveResult)
            return result

    def link_artifact(self, id_or_slug: str, *, artifact: ArtifactDecl,
                      if_revision: str | None = None, actor: str = "user",
                      idempotency_key: str | None = None,
                      scope: str = "local") -> SaveResult:
        """Link existing file/directory/URI metadata without copying its contents."""
        return self.attach_artifact(
            id_or_slug, artifact=artifact, if_revision=if_revision, actor=actor,
            idempotency_key=idempotency_key, scope=scope)

    def include_image(self, id_or_slug: str, *, name: str, content: bytes,
                      alt: str = "", media_type: str = "image/png",
                      if_revision: str | None = None, actor: str = "user") -> SaveResult:
        """Store a report image in the canonical backend and append its Markdown."""
        with self._write_lock():
            row = get_entity(self.index, id_or_slug)
            if row is None:
                raise NotFoundError(f"entity '{id_or_slug}' not found")
            current = self.storage.read(row.path)
            if if_revision is None:
                raise MemError("--if-revision is required to include an image")
            if current.revision != if_revision:
                raise RevisionMismatchError(if_revision, current.revision)
            asset = self.storage.put_inline_asset(row.path, name, content, media_type)
            markdown = f"![{alt}]({asset.markdown_url})"
            return self._write_existing(
                row.id, None, _UNSET, markdown, _UNSET, _UNSET, _UNSET, _UNSET,
                _UNSET, _UNSET, _UNSET, None, True, None, actor)

    def put_inline_asset(self, id_or_slug: str, *, name: str, content: bytes,
                         media_type: str = "image/png") -> InlineAsset:
        """Store a presentation asset without changing the canonical document."""
        with self._write_lock():
            row = get_entity(self.index, id_or_slug)
            if row is None:
                raise NotFoundError(f"entity '{id_or_slug}' not found")
            return self.storage.put_inline_asset(row.path, name, content, media_type)

    def read_block(self, id_or_slug: str, artifact_id: str, block_id: str,
                   context: int = 0) -> BlockRead:
        """Read one block's text + complete locator, plus up to ``context`` ordinal-neighbor siblings
        each side within the same artifact. Body ordinals restart per section, so body neighbors
        also require a matching section (sidecar unchanged); NotFoundError on unknown entity/block."""
        row = get_entity(self.index, id_or_slug)  # id then slug
        if row is None:
            raise NotFoundError(f"entity '{id_or_slug}' not found")
        blk = self.index.execute(
            "SELECT ordinal, text, artifact_revision, blocks_revision, section_path, page FROM blocks "
            "WHERE entity_id = ? AND artifact_id = ? AND block_id = ?",
            (row.id, artifact_id, block_id)).fetchone()
        if blk is None:
            raise NotFoundError(f"block '{block_id}' not found on '{id_or_slug}'/{artifact_id}")
        same_section = "AND section_path IS ?" if artifact_id == "body" else ""
        params = [row.id, artifact_id, blk["ordinal"] - context, blk["ordinal"] + context, block_id]
        params += [blk["section_path"]] if artifact_id == "body" else []
        sibs = self.index.execute(
            "SELECT block_id, ordinal, text FROM blocks WHERE entity_id = ? AND artifact_id = ? "
            f"AND ordinal BETWEEN ? AND ? AND block_id != ? {same_section} ORDER BY ordinal",
            params).fetchall()
        return BlockRead(
            block_id=block_id, text=blk["text"], section_path=blk["section_path"],
            page=blk["page"], ordinal=blk["ordinal"],
            context=[BlockSibling(**dict(s)) for s in sibs],
            locator=Locator(entity_id=row.id, artifact_id=artifact_id, block_id=block_id,
                            artifact_revision=blk["artifact_revision"],
                            blocks_revision=blk["blocks_revision"]))

    def verify_locator(self, locator: Locator) -> bool:
        """True iff the located block still exists at the locator's revisions."""
        return verify_locator(self.index, locator)

    def relations(self, id_or_slug: str, direction: str = "both", rel: str | None = None,
                 depth: int = 1) -> list[Edge]:
        """id-then-slug resolution, then bounded traversal from that entity."""
        row = get_entity(self.index, id_or_slug)
        if row is None:
            raise NotFoundError(f"entity '{id_or_slug}' not found")
        return traverse(self.index, row.id, direction, [rel] if rel else None, depth)

    def _create(self, category, title, body, projects, project_key, tags, links, status,
                outcome, estimated_gpu_hours, estimated_impact, set_fields, actor) -> SaveResult:
        spec = self.vault.registry.get(category)  # UnknownCategoryError (did-you-mean)
        if not title:
            raise MemError("title is required to create")
        if project_key is not None and self.index.execute(
                "SELECT 1 FROM entities WHERE project_key = ?", (project_key,)).fetchone():
            raise MemError(f"project_key '{project_key}' already exists")
        status = spec.default_status if status is _UNSET else status
        self._check_status(spec, status)
        relations = self._resolve_links(links)  # NotFoundError before any write
        entity_id, now = new_id(), datetime.now(UTC)
        slug = unique_slug(title, entity_id, self._taken_slugs(spec))
        path = self.vault.path_for(spec, slug, now)
        rel = path.relative_to(self.vault.root).as_posix()
        try:
            entity = Entity(
                id=entity_id, category=category, title=title, projects=list(projects),
                project_key=project_key, tags=list(tags), created=now, updated=now,
                status=status, outcome=outcome, estimated_gpu_hours=estimated_gpu_hours,
                estimated_impact=estimated_impact, provenance=Provenance(writer=actor),
                relations=relations, body=body)
        except ValidationError as exc:
            raise MemError(str(exc)) from exc
        doc = apply_entity_to_document(entity, None)
        if set_fields:  # namespaced writes appended after the known fields
            _apply_set_fields(doc, set_fields)
        text = render_document(doc)
        revision = compute_revision(text)
        op_id = record_op(self.ops, actor=actor, op="entity.create", entity_id=entity_id,
                          after_revision=revision, detail={"path": rel, "slug": slug})
        stored = self._commit(
            op_id, path, text, doc, entity, rel, revision, slug, actor, created=True)
        return SaveResult(
            id=entity_id, slug=slug, revision=stored.revision, path=rel, created=True)

    def _commit(self, op_id, path, text, doc, entity, rel, revision, slug, actor,
               created=False, expected_revision=None):
        """A file that never wrote -> op ``failed`` and the exception propagates (the verb
        failed). Once the file + applied-op + head land, a derived-index-only failure is a
        SUCCESS: roll back the index txn, warn, and return normally so the caller records a
        completed idempotency response (a same-key retry replays; sync heals the index).
        Event emits after op-applied + head (per spec §7 ordering), before the index leg."""
        try:
            if created:
                stored = self.storage.create(rel, text)
            else:
                stored = self.storage.replace(rel, text, expected_revision)
        except Exception:
            mark_op(self.ops, op_id, "failed")  # file never landed -> genuine failure, re-raise
            raise
        revision = stored.revision
        set_op_after_revision(self.ops, op_id, revision)
        mark_op(self.ops, op_id, "applied")
        set_head(self.ops, entity.id, rel, revision)
        self.events.emit("entity.saved", {"id": entity.id, "slug": slug, "category": entity.category,
                                          "revision": revision, "created": created, "actor": actor})
        try:
            canonical_text = stored.content or ""
            canonical_doc = parse_document(canonical_text)
            canonical_entity = entity_from_document(canonical_doc)
            kwargs = {} if isinstance(self.storage, FileStorageBackend) else {
                "ref": rel, "mtime": 0, "backend_revision": revision}
            index_entity(
                self.vault, self.index, path, canonical_text, canonical_doc,
                canonical_entity, self.embedder,
                artifact_store=self.artifact_store, **kwargs)
        except Exception:
            self.index.rollback()  # durable write landed; op stays applied, sync heals
            logger.warning("index leg failed for %s; op applied, sync will heal", entity.id,
                           exc_info=True)
        return stored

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

    # placed last: ``list`` would shadow bare ``list[...]`` annotations below it otherwise
    def list(self, category: str | None = None, project: str | None = None,
            all_projects: bool = False, tags: Sequence[str] = (), status: str | None = None,
            since: str | None = None, limit: int = 50) -> list[EntityRow]:
        """Recent-first entities, filtered like search (project/tag/status/since); bare call lists all."""
        filters = SearchFilters(categories=[category] if category else [], tags=list(tags),
                                project=project, all_projects=all_projects, status=status,
                                since=since)
        where, params = _filter_clause(self.index, filters, datetime.now(UTC))
        sql = "SELECT * FROM entities" + (f" WHERE {where}" if where else "")
        rows = self.index.execute(f"{sql} ORDER BY updated DESC LIMIT ?",
                                  [*params, limit]).fetchall()
        return [_from_row(r) for r in rows]
