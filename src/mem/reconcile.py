"""Reconciliation: ``heal_pending`` finishes crash-interrupted writes at startup;
``absorb_external`` records rescan-found human edits as external-change audit ops."""
import json

from pydantic import BaseModel

from mem.entity import entity_from_document
from mem.errors import NotFoundError
from mem.frontmatter import parse_document
from mem.index_db import all_entities, delete_entity
from mem.ops_db import (delete_head, get_head, mark_op, pending_ops, record_op,
                        set_head, set_op_after_revision)
from mem.storage import FileStorageBackend
from mem.sync import index_entity


class ReconcileReport(BaseModel):
    completed: list[int] = []      # pending op ids whose write had landed
    failed: list[int] = []         # pending op ids whose write never landed
    external: list[str] = []       # paths adopted from disk as an external change
    errors: list[str] = []         # "path: message" for a raced file we could not adopt


def _external(ops_conn, entity_id, before, after, rel) -> None:
    record_op(ops_conn, actor="external", op="entity.external-change", entity_id=entity_id,
              before_revision=before, after_revision=after, detail={"path": rel}, state="applied")


def _adopt(vault, index_conn, ops_conn, backend, rel, stored) -> None:
    """Make head + index agree with canonical backend content."""
    text = stored.content or ""
    doc = parse_document(text)
    entity = entity_from_document(doc)
    set_head(ops_conn, entity.id, rel, stored.revision)
    path = vault.root / rel
    kwargs = {} if isinstance(backend, FileStorageBackend) else {
        "ref": rel, "mtime": 0, "backend_revision": stored.revision}
    index_entity(vault, index_conn, path, text, doc, entity, **kwargs)


def heal_pending(vault, index_conn, ops_conn, backend=None) -> ReconcileReport:
    backend = backend or FileStorageBackend(vault)
    report = ReconcileReport()
    for op in pending_ops(ops_conn):
        rel = json.loads(op["detail"] or "{}").get("path")
        if rel is None and op["entity_id"]:
            head = get_head(ops_conn, op["entity_id"])
            rel = head["path"] if head else None
        try:
            stored = backend.read(rel) if rel else None
        except NotFoundError:
            stored = None
        rev = stored.revision if stored is not None else None
        content_id = None
        if stored is not None:
            try:
                content_id = entity_from_document(
                    parse_document(stored.content or "")).id
            except Exception:
                pass
        landed_create = op["op"] == "entity.create" and content_id == op["entity_id"]
        landed_delete = op["op"] == "entity.forget" and stored is None
        if landed_delete:
            mark_op(ops_conn, op["id"], "applied")
            delete_head(ops_conn, op["entity_id"])
            delete_entity(index_conn, op["entity_id"])
            index_conn.commit()
            report.completed.append(op["id"])
        elif stored is not None and (rev == op["after_revision"] or landed_create):
            set_op_after_revision(ops_conn, op["id"], rev)
            mark_op(ops_conn, op["id"], "applied")  # durable write landed; index heals via sync
            try:
                _adopt(vault, index_conn, ops_conn, backend, rel, stored)
                report.completed.append(op["id"])
            except Exception as exc:  # contained: a bad index leg must not brick startup
                index_conn.rollback()
                report.errors.append(f"{rel}: {exc}")
        elif rev == op["before_revision"] or (rev is None and op["op"] == "entity.create"):
            mark_op(ops_conn, op["id"], "failed")                # write never landed
            report.failed.append(op["id"])
        else:  # neither before nor after: disk changed out from under the op
            mark_op(ops_conn, op["id"], "failed")
            _external(ops_conn, op["entity_id"], op["before_revision"], rev, rel)
            report.failed.append(op["id"])
            report.external.append(rel)
            if stored is None:  # content vanished externally -> drop head + index row
                delete_head(ops_conn, op["entity_id"])
                delete_entity(index_conn, op["entity_id"])
                index_conn.commit()
            else:  # a third revision landed -> adopt disk, contained so startup never fails
                try:
                    _adopt(vault, index_conn, ops_conn, backend, rel, stored)
                except Exception as exc:  # contained: startup never fails on a bad raced file
                    index_conn.rollback()
                    report.errors.append(f"{rel}: {exc}")
    return report


def absorb_external(vault, index_conn, ops_conn, sync_report) -> list[str]:
    external: list[str] = []
    rows = {r.path: r for r in all_entities(index_conn)}
    for rel in sync_report.added + sync_report.updated:
        row = rows.get(rel)
        if row is None or (
                (head := get_head(ops_conn, row.id)) is not None and head["revision"] == row.revision):
            continue  # our own write already advanced the head -- not an external change
        _external(ops_conn, row.id, head["revision"] if head else None, row.revision, rel)
        set_head(ops_conn, row.id, rel, row.revision)
        external.append(rel)
    for entity_id in sync_report.removed:
        head = get_head(ops_conn, entity_id)
        if head is None:
            continue
        _external(ops_conn, entity_id, head["revision"], None, head["path"])
        delete_head(ops_conn, entity_id)
        external.append(head["path"])
    return external
