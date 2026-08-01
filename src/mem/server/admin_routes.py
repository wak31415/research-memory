"""Admin routes (spec Task 40): full resync/rebuild, mounted under the auth-gated
router. ``/admin/reindex`` = ``sync(rebuild=True)``; ``embeddings`` is spec parity only."""
from typing import Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel

router = APIRouter()

JobStatus = Literal["queued", "running", "failed", "done"]  # 422 on anything else

class SyncBody(BaseModel):
    rebuild: bool = False

class ReindexBody(BaseModel):
    embeddings: bool = False

class RepairBody(BaseModel):
    confirmed: bool = False

class RetryFailedBody(BaseModel):
    type: str | None = None

async def _sync_response(request: Request, *, rebuild: bool) -> dict:
    report, external = await request.app.state.sync_runner.sync(rebuild=rebuild)
    return {"sync": report, "reconcile": external}

@router.post("/admin/sync")
async def admin_sync(body: SyncBody, request: Request) -> dict:
    return await _sync_response(request, rebuild=body.rebuild)

@router.post("/admin/reindex")
async def admin_reindex(body: ReindexBody, request: Request) -> dict:
    return await _sync_response(request, rebuild=True)

@router.get("/admin/schema/diff")
async def schema_diff(request: Request) -> dict:
    return request.app.state.service.schema_diff()

@router.post("/admin/schema/apply")
async def schema_apply(request: Request) -> dict:
    return request.app.state.service.schema_apply()

@router.post("/admin/schema/import")
async def schema_import(request: Request) -> dict:
    return request.app.state.service.schema_import()

@router.post("/admin/schema/repair")
async def schema_repair(body: RepairBody, request: Request) -> dict:
    return request.app.state.service.schema_repair(confirmed=body.confirmed)

@router.get("/admin/events")
async def admin_events(request: Request, limit: int = 50) -> list[dict]:
    return request.app.state.service.events.recent(limit=limit)

@router.get("/admin/jobs")
async def admin_jobs(request: Request, limit: int = 50, status: JobStatus | None = None,
                     job_type: str | None = Query(None, alias="type")) -> list[dict]:
    return request.app.state.service.jobs.list(limit=limit, status=status, job_type=job_type)

@router.get("/admin/jobs/{job_id}")
async def admin_job(job_id: int, request: Request) -> dict:
    return request.app.state.service.jobs.get(job_id)

@router.post("/admin/jobs/retry-failed")
async def admin_jobs_retry_failed(body: RetryFailedBody, request: Request) -> dict:
    # bulk recovery: the listing is taken server-side so the set requeued is the
    # set reported, then each id goes through the same retry as the per-id route
    jobs = request.app.state.service.jobs
    ids = jobs.failed_ids(job_type=body.type)
    for job_id in ids:
        jobs.retry(job_id)
    return {"count": len(ids), "ids": ids}

@router.post("/admin/jobs/{job_id}/retry")
async def admin_job_retry(job_id: int, request: Request, force: bool = False) -> dict:
    # force also requeues a 'running' job (dead worker). The status is read back rather
    # than assumed, so a refused retry reports what the job actually is.
    jobs = request.app.state.service.jobs
    jobs.retry(job_id, force=force)
    return {"id": job_id, "status": jobs.get(job_id)["status"]}
