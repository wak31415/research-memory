"""Reconciliation: ``heal_pending`` finishes crash-interrupted writes at startup;
``absorb_external`` records rescan-found human edits as external-change audit ops."""
import json

from pydantic import BaseModel

from mem.entity import entity_from_document
from mem.frontmatter import parse_document
from mem.index_db import all_entities, delete_entity
from mem.ops_db import (delete_head, get_head, mark_op, pending_ops, record_op,
                        set_head)
from mem.revision import compute_revision
from mem.sync import index_entity


class ReconcileReport(BaseModel):
    completed: list[int] = []      # pending op ids whose write had landed
    failed: list[int] = []         # pending op ids whose write never landed
    external: list[str] = []       # paths adopted from disk as an external change
    errors: list[str] = []         # "path: message" for a raced file we could not adopt


def _external(ops_conn, entity_id, before, after, rel) -> None:
    record_op(ops_conn, actor="external", op="entity.external-change", entity_id=entity_id,
              before_revision=before, after_revision=after, detail={"path": rel}, state="applied")


def _adopt(vault, index_conn, ops_conn, rel, path, text) -> None:
    """Make head + index agree with the file on disk -- the reconciliation truth."""
    doc = parse_document(text)
    entity = entity_from_document(doc)
    set_head(ops_conn, entity.id, rel, compute_revision(text))
    index_entity(vault, index_conn, path, text, doc, entity)


def heal_pending(vault, index_conn, ops_conn) -> ReconcileReport:
    report = ReconcileReport()
    for op in pending_ops(ops_conn):
        rel = json.loads(op["detail"] or "{}").get("path")
        if rel is None and op["entity_id"]:
            head = get_head(ops_conn, op["entity_id"])
            rel = head["path"] if head else None
        path = (vault.root / rel) if rel else None
        text = path.read_text(encoding="utf-8") if path and path.exists() else None
        rev = compute_revision(text) if text is not None else None
        if rev is not None and rev == op["after_revision"]:      # write landed
            mark_op(ops_conn, op["id"], "applied")  # durable write landed; index heals via sync
            try:
                _adopt(vault, index_conn, ops_conn, rel, path, text)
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
            if text is None:  # file vanished externally -> drop head + index row
                delete_head(ops_conn, op["entity_id"])
                delete_entity(index_conn, op["entity_id"])
                index_conn.commit()
            else:  # a third revision landed -> adopt disk, contained so startup never fails
                try:
                    _adopt(vault, index_conn, ops_conn, rel, path, text)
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
