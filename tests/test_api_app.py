"""Tests for the app factory: /health, /status, error->status mapping, and auth."""
import asyncio

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from mem.errors import (EditMatchError, IdempotencyConflictError, MemError,
                        NotFoundError, RevisionMismatchError, UnknownCategoryError)
from mem.server.app import create_app
from mem.server.auth import require_auth, validate_bind
from mem.service import MemService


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


def test_require_auth_non_loopback_no_token_configured_403(app, service):
    assert service.vault.config.server.token == ""
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(require_auth(_request(app, "1.2.3.4")))
    assert exc_info.value.status_code == 403
