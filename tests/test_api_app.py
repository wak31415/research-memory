"""Tests for the app factory: /health, /status, error->status mapping, and auth."""
import asyncio
import json
import logging
import threading
import time
import types

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from mem.errors import (EditMatchError, IdempotencyConflictError, MemError,
                        NotFoundError, RevisionMismatchError, UnknownCategoryError)
from mem.server.app import create_app
from mem.server.auth import require_auth, validate_bind
from mem.service import MemService
from mem.sync import SyncReport


@pytest.fixture
def service(tmp_path):
    svc = MemService(tmp_path / "vault", embedder=None)
    yield svc
    svc.close()


@pytest.fixture
def app(service):
    return create_app(service)


@pytest.fixture
def client(app):
    return TestClient(app)


def test_health_ok_without_auth(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_status_returns_service_status_fields(client, service):
    resp = client.get("/status")
    assert resp.status_code == 200
    assert resp.json() == service.status()


@pytest.mark.parametrize("exc,expected_status", [
    (NotFoundError("nf"), 404),
    (RevisionMismatchError("a", "b"), 412),
    (EditMatchError.not_found("x", "y.md"), 422),
    (IdempotencyConflictError("s", "op", "k"), 409),
    (UnknownCategoryError("bad", None, ["paper"]), 400),
    (MemError("plain"), 400),
])
def test_error_classes_map_to_exact_status_with_detail(app, exc, expected_status):
    path = f"/__boom_{expected_status}"

    @app.get(path)
    def boom():
        raise exc

    resp = TestClient(app).get(path)
    assert resp.status_code == expected_status
    assert resp.json()["detail"] == str(exc)


def test_unhandled_exception_returns_class_message_and_request_id(app, caplog):
    @app.get("/__unhandled")
    async def boom():
        raise RuntimeError("kaboom")

    with caplog.at_level(logging.ERROR):
        resp = TestClient(app, raise_server_exceptions=False).get("/__unhandled")
    assert resp.status_code == 500
    body = resp.json()
    assert body["error"] == "RuntimeError: kaboom"
    assert len(body["request_id"]) == 26  # ULID
    # the traceback is logged under the request id, never sent to the client
    assert "Traceback" not in json.dumps(body) and "__unhandled" not in json.dumps(body)
    assert body["request_id"] in caplog.text
    assert "Traceback (most recent call last)" in caplog.text and "kaboom" in caplog.text


def test_memerror_family_keeps_detail_shape_not_the_500_shape(app):
    @app.get("/__notfound")
    async def missing():
        raise NotFoundError("nope")

    resp = TestClient(app, raise_server_exceptions=False).get("/__notfound")
    assert resp.status_code == 404 and resp.json() == {"detail": "nope"}


def test_validate_bind():
    for host in ("127.0.0.1", "localhost", "::1"):
        validate_bind(host, "")  # loopback: no token required, must not raise
    with pytest.raises(MemError):
        validate_bind("0.0.0.0", "")  # non-loopback without a token: refused
    validate_bind("0.0.0.0", "secret")  # non-loopback with a token: ok


def _request(app, client_host, headers=None):
    raw_headers = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    scope = {
        "type": "http", "method": "GET", "path": "/status", "headers": raw_headers,
        "client": (client_host, 1234) if client_host else None, "app": app,
    }
    return Request(scope)


def test_require_auth_loopback_is_local(app):
    for host in ("127.0.0.1", "::1", "testclient"):
        assert asyncio.run(require_auth(_request(app, host))) == "local"


def test_require_auth_non_loopback_right_token_returns_scope(app, service):
    service.vault.config.server.token = "secret"
    scope = asyncio.run(require_auth(_request(app, "1.2.3.4", {"Authorization": "Bearer secret"})))
    assert scope.startswith("tok-") and len(scope) == len("tok-") + 12


def test_require_auth_non_loopback_wrong_or_missing_token_401(app, service):
    service.vault.config.server.token = "secret"
    for headers in ({"Authorization": "Bearer wrong"}, {}):
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(require_auth(_request(app, "1.2.3.4", headers)))
        assert exc_info.value.status_code == 401


def test_worker_local_service_processes_job_calling_ctx_entities_save(tmp_path, monkeypatch):
    """serve(start_worker=True) drives the queue off a WORKER-LOCAL MemService, so a job
    handler's ctx.entities.save runs on the worker thread against that service's own conns
    -- never the main loop-owned ones. The entity lands and shutdown stays clean."""
    saved = {}

    def handler(payload, ctx):  # plugin job handlers receive (payload, ctx)
        saved["ops"] = ctx.jobs.ops  # the conn this handler's writes actually run on
        saved["id"] = ctx.entities.save(category="paper", title=payload["title"]).id

    class _Plugin:
        name = "worker-test"

        @staticmethod
        def register(reg):
            reg.add_job_type("test.save", handler)

    ep = types.SimpleNamespace(name="worker-test", load=lambda: _Plugin)
    monkeypatch.setattr("mem.plugins.registry.entry_points",
                        lambda group=None: [ep] if group == "mem.plugins" else [])

    svc = MemService(tmp_path / "vault", embedder=None)  # plugins=True (default)
    try:
        with TestClient(create_app(svc, start_worker=True)):  # lifespan starts the worker
            job_id = svc.jobs.enqueue("test.save", {"title": "From Worker"})
            row, deadline = None, time.time() + 5
            while time.time() < deadline:
                row = svc.jobs.ops.execute(
                    "SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
                if row["status"] in ("done", "failed"):
                    break
                time.sleep(0.02)
            assert row is not None and row["status"] == "done"  # no cross-thread failure
        # clean shutdown reached here; the worker's write is visible on the main service
        assert saved.get("id")
        assert saved["ops"] is not svc.ops  # worker ran on its OWN conn, not the loop-owned one
        assert svc.read(saved["id"]).title == "From Worker"
    finally:
        svc.close()


def test_periodic_sync_disabled_at_zero_interval(service):
    service.vault.config.storage.sync_interval_seconds = 0
    app = create_app(service)
    called = False

    async def run_periodically(stop, interval):
        nonlocal called
        called = True

    app.state.sync_runner.run_periodically = run_periodically
    with TestClient(app):
        pass
    assert called is False


def test_periodic_sync_lifespan_starts_and_stops_cleanly(service):
    service.vault.config.storage.sync_interval_seconds = 5
    app = create_app(service)
    started, stopped = threading.Event(), threading.Event()

    async def run_periodically(stop, interval):
        assert interval == 5
        started.set()
        await stop.wait()
        stopped.set()

    app.state.sync_runner.run_periodically = run_periodically
    with TestClient(app):
        assert started.wait(timeout=1)
    assert stopped.wait(timeout=1)


def test_admin_sync_uses_nonblocking_sync_runner(service):
    app = create_app(service)
    called = {}

    async def sync(rebuild=False):
        called["rebuild"] = rebuild
        return SyncReport(added=["remote/page"]), ["external-id"]

    app.state.sync_runner.sync = sync
    response = TestClient(app).post("/admin/sync", json={"rebuild": True})
    assert response.status_code == 200
    assert called == {"rebuild": True}
    assert response.json()["sync"]["added"] == ["remote/page"]


def test_slow_admin_sync_does_not_block_event_loop(service):
    app = create_app(service)
    entered, release = threading.Event(), threading.Event()

    class SlowSyncService:
        def __init__(self, root, *, embedder):
            pass

        def sync(self, rebuild=False):
            entered.set()
            assert release.wait(timeout=2)
            return SyncReport(), []

        def close(self):
            pass

    app.state.sync_runner._service_factory = SlowSyncService
    with TestClient(app) as client:
        response = {}

        def request_sync():
            response["sync"] = client.post("/admin/sync", json={})

        thread = threading.Thread(target=request_sync)
        thread.start()
        assert entered.wait(timeout=1)
        assert client.get("/health").json() == {"status": "ok"}
        release.set()
        thread.join(timeout=2)
        assert response["sync"].status_code == 200


def test_require_auth_non_loopback_no_token_configured_403(app, service):
    assert service.vault.config.server.token == ""
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(require_auth(_request(app, "1.2.3.4")))
    assert exc_info.value.status_code == 403
