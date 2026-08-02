"""Localhost-default bind rule and bearer-token auth for the HTTP API.

Binding stays localhost-only unless a token is configured (``validate_bind``,
checked at server start). Every route past that point is gated by
``require_auth``: loopback callers (including TestClient) are trusted as
"local"; everyone else needs a matching ``Authorization: Bearer <token>``.
"""
import hashlib
import hmac

from fastapi import HTTPException, Request

from mem.errors import MemError

_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "testclient"}


def validate_bind(host: str, token: str) -> None:
    """Refuse a non-localhost bind that has no bearer token configured."""
    if host not in ("127.0.0.1", "localhost", "::1") and not token:
        raise MemError("refusing to bind non-localhost without a token")


async def require_auth(request: Request) -> str:
    """Caller's scope: loopback (incl. TestClient's "testclient" host) is
    "local"; remote callers need the configured bearer token -- match ->
    "tok-" + sha256(token)[:12], wrong/missing -> 401, unconfigured -> 403.
    """
    client_host = request.client.host if request.client else None
    if client_host in _LOOPBACK_HOSTS:
        return "local"
    token = request.app.state.service.vault.config.server.token
    if not token:
        raise HTTPException(status_code=403, detail="server has no token configured")
    scheme, _, presented = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(presented.encode(), token.encode()):
        raise HTTPException(status_code=401, detail="missing or invalid bearer token")
    return "tok-" + hashlib.sha256(token.encode()).hexdigest()[:12]
