"""Typed entity layer over frontmatter Documents with lossless round-trip: known
keys become typed fields, unknown top-level keys stay untouched as ``Entity.extra``.
"""
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, field_validator
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq

from mem.frontmatter import Document, new_document

KNOWN_FIELDS: frozenset[str] = frozenset(
    {"id", "category", "title", "project", "tags", "created",
     "updated", "status", "provenance", "relations", "artifacts"})
_LOADER = YAML()

def format_ts(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

def parse_ts(value: str | datetime) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value.tzinfo is None:
        raise ValueError("timestamp must be timezone-aware")
    return value.astimezone(UTC)

class Relation(BaseModel):
    type: str
    target: str

class ArtifactDecl(BaseModel):
    id: str
    role: str
    path: str
    media_type: str = "text/markdown"
    blocks: str | None = None

class Provenance(BaseModel):
    writer: str = "user"
    source: str | None = None

class Entity(BaseModel):
    id: str
    category: str
    title: str
    project: str | None = None
    tags: list[str] = []
    created: datetime
    updated: datetime
    status: str | None = None
    provenance: Provenance = Provenance()
    relations: list[Relation] = []
    artifacts: list[ArtifactDecl] = []
    extra: dict[str, Any] = {}
    body: str = ""

    @field_validator("created", "updated", mode="before")
    @classmethod
    def _tz(cls, v: str | datetime) -> datetime:
        return parse_ts(v)

def _plain(v: Any) -> Any:  # deep-convert ruamel nodes to plain dict/list/scalars
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    return v

def entity_from_document(doc: Document) -> Entity:
    known, extra = {}, {}
    for key, value in doc.frontmatter.items():
        (known if key in KNOWN_FIELDS else extra)[key] = _plain(value)
    return Entity(**known, extra=extra, body=doc.body)

def _flow(node: CommentedSeq | CommentedMap) -> Any:
    node.fa.set_flow_style()
    return node

def _desired(e: Entity) -> dict[str, Any]:
    d: dict[str, Any] = {"id": e.id, "category": e.category, "title": e.title}
    if e.project is not None:
        d["project"] = e.project
    if e.tags:
        d["tags"] = list(e.tags)
    d["created"], d["updated"] = e.created, e.updated
    if e.status is not None:
        d["status"] = e.status
    if e.provenance != Provenance():
        d["provenance"] = e.provenance.model_dump(exclude_none=True)
    if e.relations:
        d["relations"] = [r.model_dump() for r in e.relations]
    if e.artifacts:
        d["artifacts"] = [a.model_dump(exclude_none=True) for a in e.artifacts]
    return d

def _node(key: str, value: Any) -> Any:
    if key in ("created", "updated"):
        return _LOADER.load(format_ts(value))  # TimeStamp: unquoted, re-parses
    if key == "tags":
        return _flow(CommentedSeq(value))
    if key == "relations":
        return [_flow(CommentedMap(m)) for m in value]
    return value

def apply_entity_to_document(entity: Entity, doc: Document | None) -> Document:
    desired = _desired(entity)
    if doc is None:
        return new_document({k: _node(k, v) for k, v in desired.items()}, entity.body)
    fm = doc.frontmatter
    for key, value in desired.items():
        if key not in fm or _plain(fm[key]) != value:
            fm[key] = _node(key, value)
    for key in KNOWN_FIELDS - desired.keys() - {"provenance"}:  # provenance is never empty
        fm.pop(key, None)
    doc.body = entity.body
    return doc
