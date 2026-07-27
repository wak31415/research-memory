"""FastAPI app factory: a thin HTTP adapter over a ``MemService``. Maps the
``mem.errors`` hierarchy onto HTTP status codes and mounts the auth
dependency on every route but ``/health``. Entity/search/artifact routers
are mounted under the auth-gated router built here.
"""
import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from mem.errors import (EditMatchError, IdempotencyConflictError, MemError,
                        NotFoundError, RevisionMismatchError, StorageConflictError,
                        UnknownCategoryError)
from mem.server.admin_routes import router as admin_router
from mem.server.artifacts_routes import router as artifacts_router
from mem.server.auth import require_auth
from mem.server.entities import router as entities_router
from mem.server.mcp import build_mcp
from mem.server.search_routes import router as search_router
from mem.service import MemService

logger = logging.getLogger(__name__)

# Every MemError subclass the API translates explicitly; MemError itself is
# the catch-all for any other member of the hierarchy (400 -- bad request).
_ERROR_STATUS: dict[type[MemError], int] = {
    NotFoundError: 404,
    RevisionMismatchError: 412,   # stale If-Match / --if-revision
    StorageConflictError: 412,
    EditMatchError: 422,          # patch didn't match the current body
    IdempotencyConflictError: 409,
    UnknownCategoryError: 400,
    MemError: 400,
}


def _handler(status_code: int):
    async def handle(request: Request, exc: MemError) -> JSONResponse:
        return JSONResponse(status_code=status_code, content={"detail": str(exc)})
    return handle


class _McpAuth:
    """ASGI guard: the mounted MCP app bypasses router deps, so re-apply ``require_auth``
    (from the request scope, which carries the service) to every ``/mcp`` request."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith("/mcp"):
            try:
                await require_auth(Request(scope))
            except HTTPException as exc:
                await JSONResponse({"detail": exc.detail},
                                   status_code=exc.status_code)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def create_app(service: MemService, start_worker: bool = False) -> FastAPI:
    # Concurrency invariant: keep every route `async def` -- unlocked DB reads are safe
    # only on the single event-loop thread (see db.connect); a sync/threadpool route
    # must add a read lock or per-thread connections first.
    mcp_app = build_mcp(service).http_app(path="/")  # ASGI app; its lifespan drives MCP

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with mcp_app.lifespan(app):  # nest so the /mcp mount still serves
            worker_svc, task, stop = None, None, asyncio.Event()
            sync_task = None
            interval = service.vault.config.storage.sync_interval_seconds
            if interval > 0:
                async def periodic_sync() -> None:
                    while not stop.is_set():
                        try:
                            await asyncio.wait_for(stop.wait(), timeout=interval)
                        except TimeoutError:
                            try:
                                # Deliberately stay on the service's owning loop thread.
                                # SQLite connections and the service's single-flight lock
                                # cannot safely be moved through asyncio.to_thread. External
                                # backends are synchronous, so their request latency pauses
                                # this server loop; deployments needing nonblocking remote
                                # sync should run `mem sync` from a separate service process.
                                service.sync()
                            except Exception:
                                logger.exception("periodic storage sync failed")
                sync_task = asyncio.create_task(periodic_sync())
            if start_worker:
                # A WORKER-LOCAL MemService over the same vault: its OWN index+ops conns,
                # so a job handler's ctx.entities.*/events/jobs run entirely off-loop on the
                # worker thread against these conns -- never the main service's loop-owned
                # ones (db.connect forbids cross-thread conn use). plugins=True re-registers
                # the same handlers/job types/actions (entry points are idempotent); the
                # shared embedder avoids loading the model twice.
                worker_svc = MemService(service.vault.root, embedder=service.embedder)
                task = asyncio.create_task(worker_svc.jobs.worker(stop))
            try:
                yield
            finally:
                stop.set()
                if sync_task is not None:
                    await sync_task
                if task is not None:
                    await task
                    worker_svc.close()

    app = FastAPI(lifespan=lifespan)                  # combine so the /mcp mount serves
    app.state.service = service
    for error_cls, status_code in _ERROR_STATUS.items():
        app.add_exception_handler(error_cls, _handler(status_code))

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok"}

    api = APIRouter(dependencies=[Depends(require_auth)])

    @api.get("/status")
    async def get_status() -> dict:
        return service.status()

    @api.get("/actions")
    async def list_actions() -> list[dict]:
        return service.actions.all()

    @api.post("/actions/{name}")
    async def invoke_action(name: str, request: Request, body: dict | None = None,
                            scope: str = Depends(require_auth)) -> dict:
        return service.actions.invoke(name, body or {}, scope=scope,
                                      idempotency_key=request.headers.get("idempotency-key"))

    api.include_router(entities_router)   # entity routes inherit the auth gate
    api.include_router(search_router)     # list/search/relations routes, same auth gate
    api.include_router(artifacts_router)  # artifact/block/category routes, same auth gate
    api.include_router(admin_router)      # /admin/sync, /admin/reindex, same auth gate
    app.include_router(api)
    app.mount("/mcp", mcp_app)            # MCP transport, gated by the ASGI guard below
    app.add_middleware(_McpAuth)
    return app
