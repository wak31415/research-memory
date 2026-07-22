"""Artifact/block/category REST routes (spec §9): thin async adapters over
``MemService`` and the vault's category registry. Mounted under the
auth-gated router in ``app.py``, so every route here inherits
``require_auth``. Block reads reshape ``BlockRead`` into the locator-first
wire contract: a ``block`` sub-object (id/text/position), the full
``Locator``, and ordinal-neighbor ``context`` siblings.
"""
from fastapi import APIRouter, Request

router = APIRouter()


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
