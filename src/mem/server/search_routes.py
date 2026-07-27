"""List/search/relations REST routes (spec §9): thin async adapters over
``MemService``. Mounted under the auth-gated router in ``app.py``, so every
route here inherits ``require_auth`` even without an explicit dependency;
``create_relation`` still takes ``scope`` explicitly to pass along to
``service.link`` for idempotency scoping. Reuses ``entities.py``'s
``_require_if_match`` for the same quoted-ETag-as-revision discipline.
"""
from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel

from mem.errors import NotFoundError
from mem.index_db import get_entity
from mem.search import SearchFilters
from mem.server.auth import require_auth
from mem.server.entities import _require_if_match
from mem.traversal import traverse

router = APIRouter()


class RelationCreate(BaseModel):
    source: str
    target: str
    type: str = "relates-to"
    remove: bool = False


@router.get("/entities")
async def list_entities(request: Request, category: str | None = None,
                        project: str | None = None, all_projects: bool = False,
                        tag: list[str] = Query(default=[]), status: str | None = None,
                        since: str | None = None, limit: int = 50):
    return request.app.state.service.list(category=category, project=project,
                                          all_projects=all_projects, tags=tag,
                                          status=status, since=since, limit=limit)


@router.get("/search")
async def search_entities(request: Request, q: str,
                          category: list[str] = Query(default=[]),
                          tag: list[str] = Query(default=[]), project: str | None = None,
                          all_projects: bool = False, status: str | None = None,
                          linked_to: str | None = None, rel: str | None = None,
                          since: str | None = None, limit: int = 20):
    filters = SearchFilters(categories=category, tags=tag, project=project,
                            all_projects=all_projects, status=status,
                            linked_to=linked_to, rel=rel, since=since)
    return request.app.state.service.search(q, filters=filters, limit=limit)


@router.post("/relations")
async def create_relation(payload: RelationCreate, request: Request, response: Response,
                          scope: str = Depends(require_auth)):
    result = request.app.state.service.link(
        payload.source, payload.target, reltype=payload.type, remove=payload.remove,
        if_revision=_require_if_match(request), scope=scope,
        idempotency_key=request.headers.get("idempotency-key"))
    response.headers["ETag"] = f'"{result.revision}"'
    return result


@router.get("/entities/{id_or_slug}/relations")
async def read_relations(id_or_slug: str, request: Request, direction: str = "both",
                         rel: str | None = None, depth: int = 1):
    conn = request.app.state.service.index
    row = get_entity(conn, id_or_slug)
    if row is None:
        raise NotFoundError(f"entity '{id_or_slug}' not found")
    return traverse(conn, row.id, direction, [rel] if rel else None, depth)
