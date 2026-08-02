"""Entities REST routes (spec §9): a thin async adapter over ``MemService``.
Conditional writes take ``If-Match`` (quotes stripped) as ``if_revision``; every
GET/POST/PATCH reply carries a quoted ``ETag: "<revision>"``. Service errors
propagate to the app-level handlers. Handlers stay ``async def`` so DB access
stays serialized on the event loop.
"""
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from mem.server.auth import require_auth

router = APIRouter()


class EntityCreate(BaseModel):
    # Only fields in ``model_fields_set`` are forwarded to save, so omitted metadata
    # keeps its _UNSET (keep-on-replace) default while an explicit null clears it.
    category: str | None = None
    title: str | None = None
    body: str = ""
    project: str | None = None
    projects: list[str] | None = None
    project_key: str | None = None
    tags: list[str] = []
    links: list[tuple[str, str]] = []
    status: str | None = None
    outcome: str | None = None
    estimated_gpu_hours: float | None = None
    estimated_impact: str | None = None
    id: str | None = None
    append: bool = False
    fields: dict[str, Any] | None = None  # namespaced frontmatter tables -> save(set_fields=)


class EntityEdit(BaseModel):
    old_string: str
    new_string: str


def _require_if_match(request: Request) -> str:
    raw = request.headers.get("if-match")
    if raw is None:
        raise HTTPException(status_code=428,
                            detail="If-Match header is required for this operation")
    return raw.strip().strip('"')  # ETag quotes stripped before use as a revision


@router.post("/entities")
async def create_entity(payload: EntityCreate, request: Request, response: Response,
                        scope: str = Depends(require_auth)):
    kwargs = payload.model_dump(include=payload.model_fields_set)  # sent fields only
    if "fields" in kwargs:  # HTTP body field `fields` -> service kwarg `set_fields`
        kwargs["set_fields"] = kwargs.pop("fields")
    if payload.id is not None and not payload.append:  # replace: If-Match required
        kwargs["if_revision"] = _require_if_match(request)
    result = request.app.state.service.save(
        **kwargs, scope=scope, idempotency_key=request.headers.get("idempotency-key"))
    response.status_code = 201 if result.created else 200
    response.headers["ETag"] = f'"{result.revision}"'
    return result


@router.get("/entities/{id_or_slug}")
async def read_entity(id_or_slug: str, request: Request, response: Response,
                      with_links: bool = False, direction: str = "both",
                      rel: str | None = None, depth: int = 1):
    result = request.app.state.service.read(id_or_slug, with_links=with_links,
                                            direction=direction, rel=rel, depth=depth)
    response.headers["ETag"] = f'"{result.revision}"'
    return result


@router.patch("/entities/{id_or_slug}")
async def edit_entity(id_or_slug: str, payload: EntityEdit, request: Request,
                      response: Response, scope: str = Depends(require_auth)):
    result = request.app.state.service.edit(
        id_or_slug, payload.old_string, payload.new_string,
        if_revision=_require_if_match(request), scope=scope,
        idempotency_key=request.headers.get("idempotency-key"))
    response.headers["ETag"] = f'"{result.revision}"'
    return result


@router.delete("/entities/{id_or_slug}")
async def forget_entity(id_or_slug: str, request: Request,
                        scope: str = Depends(require_auth)) -> dict:
    return request.app.state.service.forget(
        id_or_slug, if_revision=_require_if_match(request), scope=scope,
        idempotency_key=request.headers.get("idempotency-key"))
