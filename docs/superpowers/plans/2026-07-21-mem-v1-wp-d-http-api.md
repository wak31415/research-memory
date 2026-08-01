# mem v1 — WP-D HTTP API Implementation Plan (PRs 34–37)

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:subagent-driven-development.
> Task numbers continue from WP-C (ended at PR 33).

**Goal:** The HTTP transport (spec §9): FastAPI app exposing the memory verbs
over REST with ETag/If-Match conditional writes, Idempotency-Key replay, and
localhost-default auth. Thin adapters over `MemService` — no business logic
in routes.

**Architecture:** `create_app(service) -> FastAPI`. Exception handlers map
the service error hierarchy to status codes once, globally. Auth is a
dependency: loopback clients pass; non-loopback requires
`Authorization: Bearer <token>` matching config. `mem serve` (WP-E) refuses
to start on a non-localhost bind without a token (`validate_bind` helper
ships here). Tests use `fastapi.testclient.TestClient` (httpx, in-process).

**Tech Stack:** fastapi>=0.115, uvicorn>=0.30 (deps added in Task 34).
Pydantic request/response models reuse service models wherever possible.

## Global Constraints

- **≤200 total changed lines per PR** (insertions+deletions vs base,
  `git diff --shortstat <base> -- ':!uv.lock' ':!*.md'`). Tests in same PR;
  TDD (RED→GREEN evidence in report).
- Error mapping (exact): `NotFoundError`→404, `RevisionMismatchError`→412,
  `IdempotencyConflictError`→409, `EditMatchError`→422,
  `UnknownCategoryError`→400, other `MemError`→400. Response body always
  `{"detail": str(exc)}` — the service's message text (canonical edit
  errors, did-you-mean) passes through verbatim.
- Every successful entity read/write response carries the revision: header
  `ETag: "<revision>"` (quoted per RFC 9110) AND `revision` in the JSON.
- Conditional writes take `If-Match` (quotes stripped; missing header on an
  operation that requires it → 428 Precondition Required). Create and
  append are exempt (spec §6).
- Mutations accept `Idempotency-Key` header → service `idempotency_key`;
  scope is `"local"` for loopback callers, else the bearer token's sha256
  prefix (12 hex chars) — per-caller scoping as spec §6 requires.
- Auth: requests from loopback client addresses need no token. Non-loopback
  requests require `Authorization: Bearer <token>` where config
  `server.token` is non-empty; wrong/missing → 401. If token is empty and a
  non-loopback request arrives → 403 (server misconfigured; validate_bind
  should have prevented this bind).
- Routes and semantics exactly per spec §9 (listed per task below).
- No business logic in routes: parse transport → call MemService → shape
  response. `mem serve` itself is WP-E.
- Conventional commits; never switch branches, never push.

---

### Task 34: app factory, auth, health/status

**Branch:** `pr-34-app-auth` (base: `pr-33-wpc-fixes`) — model: sonnet

**Files:** Create `src/mem/server/__init__.py`, `src/mem/server/app.py`,
`src/mem/server/auth.py`, `tests/test_api_app.py`. Modify `pyproject.toml`
(add `fastapi>=0.115`, `uvicorn>=0.30`).

**Interfaces:**

```python
# mem/server/app.py
def create_app(service: MemService) -> FastAPI
# app.state.service = service; registers exception handlers (error table
# above); includes routers (entities/search/artifacts arrive in later
# tasks); mounts auth dependency app-wide via router dependencies.
# GET /health -> {"status": "ok"}                     (no auth — probe endpoint)
# GET /status -> service.status()                     (auth like everything else)

# mem/server/auth.py
def validate_bind(host: str, token: str) -> None
# host not in ("127.0.0.1", "localhost", "::1") and not token -> MemError
# ("refusing to bind non-localhost without a token")
async def require_auth(request: Request) -> str   # returns caller scope
# loopback client (request.client.host in 127.0.0.1/::1/testclient) -> "local"
# else: token configured? Authorization: Bearer <t> == token -> scope
#   "tok-" + sha256(t)[:12]; wrong/missing -> 401; token empty -> 403
```

- [ ] Tests: /health 200 no auth; /status returns service.status() fields;
  exception handlers (raise each error class from a tiny test-only route
  added to the app in the test) → exact status codes + detail passthrough;
  validate_bind cases (localhost ok w/o token; 0.0.0.0 w/o token raises;
  with token ok); require_auth: loopback → "local"; non-loopback simulated
  (override `request.client`) with right/wrong/missing bearer and empty
  token → scope/401/403.
- [ ] RED → implement → GREEN → commit `feat: FastAPI app factory with auth and error mapping`.

---

### Task 35: entities routes

**Branch:** `pr-35-entities-api` (base: `pr-34-app-auth`) — model: opus

**Files:** Create `src/mem/server/entities.py`, `tests/test_api_entities.py`.
Modify `src/mem/server/app.py` (include router).

**Routes (exact — spec §9):**

```
POST   /entities        body {category?, title?, body?="", project?, tags?=[],
                              links?=[[target, reltype], ...], status?,
                              id?, append?=false}
  - id absent          -> service.save(create); 201; ETag + SaveResult JSON
  - id set, append     -> save append (no If-Match needed); 200
  - id set, replace    -> REQUIRES If-Match -> if_revision; missing -> 428; 200
  - Idempotency-Key honored on all three; actor fixed "user" for v1 HTTP
GET    /entities/{id_or_slug}   ?with_links=false&direction=both&rel=&depth=1
  -> ReadResult JSON + ETag
PATCH  /entities/{id_or_slug}   body {old_string, new_string}; REQUIRES If-Match
  -> service.edit; 200 + ETag(new revision)
DELETE /entities/{id_or_slug}   REQUIRES If-Match -> service.forget; 200
  -> {"id", "slug", "deleted": true}
```

Notes: If-Match value unquoted before passing (`"abc"` → `abc`); scope from
`require_auth` feeds `scope=` on save/edit/forget; 428 body
`{"detail": "If-Match header is required for this operation"}`.

- [ ] Tests (TestClient over a tmp-vault service): create → 201 + ETag
  matches body revision + file exists; replace with stale If-Match → 412
  and file untouched; replace w/o If-Match → 428; append twice w/o
  If-Match → 200, body concatenated; PATCH happy + zero-match → 422 with
  canonical message + multi-match → 422; DELETE with If-Match → gone (GET
  404); GET with_links returns edges; Idempotency-Key create retry →
  same id, one file; conflict (same key, different body) → 409;
  unknown category create → 400 with did-you-mean.
- [ ] RED → implement → GREEN → commit `feat: entities REST routes with conditional writes`.

---

### Task 36: list, search, relations routes

**Branch:** `pr-36-search-api` (base: `pr-35-entities-api`) — model: sonnet

**Files:** Create `src/mem/server/search_routes.py`,
`tests/test_api_search.py`. Modify `src/mem/server/app.py` (include router).

**Routes (exact):**

```
GET  /entities   ?category=&project=&all_projects=false&tag=(repeatable)
                 &status=&since=&limit=50        -> list[EntityRow-shaped JSON]
GET  /search     ?q=REQUIRED&category=(repeatable)&tag=(repeatable)&project=
                 &all_projects=false&status=&linked_to=&rel=&since=&limit=20
                 -> list[SearchResult JSON] (locators included)
POST /relations  body {source, target, type?="relates-to", remove?=false};
                 REQUIRES If-Match (source revision); Idempotency-Key
                 -> SaveResult of source; 200
GET  /entities/{id_or_slug}/relations  ?direction=both&rel=&depth=1
                 -> list[Edge JSON]
```

- [ ] Tests: list filters (category, project incl. NULL-inclusion default,
  tag repeatable AND, limit); search returns hits with complete locators +
  writes a search_log row; search without q → 422 (FastAPI validation);
  POST /relations link + unlink + stale If-Match 412 + missing 428;
  relations traversal endpoint depth/rel filters; every search-route call
  requires auth on non-loopback (one representative 401 test).
- [ ] RED → implement → GREEN → commit `feat: list, search, and relation routes`.

---

### Task 37: artifacts, blocks, categories routes

**Branch:** `pr-37-artifacts-api` (base: `pr-36-search-api`) — model: sonnet

**Files:** Create `src/mem/server/artifacts_routes.py`,
`tests/test_api_artifacts.py`. Modify `src/mem/server/app.py`.

**Routes (exact):**

```
GET /entities/{id_or_slug}/artifacts/{artifact_id}
    -> {"path", "media_type", "revision", "text"}
GET /entities/{id_or_slug}/artifacts/{artifact_id}/blocks/{block_id}?context=0
    -> {"block": {block_id, text, section_path, page, ordinal},
        "locator": Locator JSON, "context": [sibling blocks]}
GET /categories -> [{"name", "folder", "dated", "status", "external"}, ...]
```

- [ ] Tests: artifact read happy + undeclared 404; block read with context
  neighbors + locator fields complete + unknown block 404; categories lists
  the six presets with trait values; auth enforced (one 401).
- [ ] RED → implement → GREEN → commit `feat: artifact, block, and category routes`.

---

## Self-review notes (applied)

- Spec §9 coverage: all listed routes except `POST /plugins|/jobs|/events`
  admin surfaces (WP-F, they need the runtimes) and MCP (WP-F). `mem serve`
  wiring is WP-E with validate_bind consumed there.
- ETag/If-Match/Idempotency-Key map 1:1 onto MemService's
  revision/if_revision/idempotency_key+scope params (WP-C review confirmed
  the seam).
- forget returns dict (not SaveResult) — asymmetry noted in WP-C review;
  HTTP shapes it as its own response model; no service change.
