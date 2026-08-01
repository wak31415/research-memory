"""Artifact/block/category REST routes (spec §9): thin async adapters over
``MemService`` and the vault's category registry. Mounted under the
auth-gated router in ``app.py``, so every route here inherits
``require_auth``. Block reads reshape ``BlockRead`` into the locator-first
wire contract: a ``block`` sub-object (id/text/position), the full
``Locator``, and ordinal-neighbor ``context`` siblings.
"""
import base64

from fastapi import APIRouter, Request
from pydantic import BaseModel

from mem.entity import ArtifactDecl
from mem.server.entities import _require_if_match

router = APIRouter()


class ArtifactLink(BaseModel):
    id: str
    role: str
    path: str | None = None
    uri: str | None = None
    kind: str = "file"
    media_type: str = "application/octet-stream"
    revision: str | None = None


class InlineImage(BaseModel):
    name: str
    content_base64: str
    alt: str = ""
    media_type: str = "image/png"


@router.post("/entities/{id_or_slug}/artifacts")
async def link_artifact(id_or_slug: str, payload: ArtifactLink, request: Request):
    return request.app.state.service.link_artifact(
        id_or_slug, artifact=ArtifactDecl(**payload.model_dump()),
        if_revision=_require_if_match(request))


@router.post("/entities/{id_or_slug}/images")
async def include_image(id_or_slug: str, payload: InlineImage, request: Request):
    return request.app.state.service.include_image(
        id_or_slug, name=payload.name, content=base64.b64decode(payload.content_base64),
        alt=payload.alt, media_type=payload.media_type,
        if_revision=_require_if_match(request))


@router.get("/entities/{id_or_slug}/artifacts/{artifact_id}")
async def read_artifact(id_or_slug: str, artifact_id: str, request: Request):
    return request.app.state.service.read_artifact(id_or_slug, artifact_id)


@router.get("/entities/{id_or_slug}/artifacts/{artifact_id}/blocks/{block_id}")
async def read_block(id_or_slug: str, artifact_id: str, block_id: str, request: Request,
                     context: int = 0):
    result = request.app.state.service.read_block(id_or_slug, artifact_id, block_id,
                                                  context=context)
    return {
        "block": {"block_id": result.block_id, "text": result.text,
                 "section_path": result.section_path, "page": result.page,
                 "ordinal": result.ordinal},
        "locator": result.locator,
        "context": result.context,
    }


@router.get("/categories")
async def list_categories(request: Request):
    return request.app.state.service.vault.registry.all()
