"""Admin routes (spec Task 40): full resync/rebuild, mounted under the auth-gated
router. ``/admin/reindex`` = ``sync(rebuild=True)``; ``embeddings`` is spec parity only."""
from fastapi import APIRouter, Request
from pydantic import BaseModel

router = APIRouter()

class SyncBody(BaseModel):
    rebuild: bool = False

class ReindexBody(BaseModel):
    embeddings: bool = False

def _sync_response(request: Request, *, rebuild: bool) -> dict:
    report, external = request.app.state.service.sync(rebuild=rebuild)
    return {"sync": report, "reconcile": external}

@router.post("/admin/sync")
async def admin_sync(body: SyncBody, request: Request) -> dict:
    return _sync_response(request, rebuild=body.rebuild)

@router.post("/admin/reindex")
async def admin_reindex(body: ReindexBody, request: Request) -> dict:
    return _sync_response(request, rebuild=True)

@router.get("/admin/events")
async def admin_events(request: Request, limit: int = 50) -> list[dict]:
    return request.app.state.service.events.recent(limit=limit)
