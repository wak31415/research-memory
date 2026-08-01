# mem v1 — WP-F MCP, Events/Jobs, Plugins Implementation Plan (PRs 44–50)

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:subagent-driven-development.
> Task numbers continue from WP-E (ended at PR 43). MCP lands FIRST.

**Goal:** MCP transport (core verb tools on the same app), the events + jobs
runtimes, the plugin system (entry points, registry, transport-neutral
actions), and `mem.testing.PluginHarness` — everything a community plugin
(mem-zotero next) needs.

**Architecture:** FastMCP tools call the SAME `MemService` the HTTP routes
use (spec §9). Events are direct handler calls logged to ops.db. Jobs are a
FIFO table drained by one asyncio worker owned by the served app's
lifespan. Plugins register via `mem.plugins` entry points into a
`PluginRegistry` consulted at service/app construction. Actions are
Pydantic-typed, exposed identically over HTTP/CLI/MCP.

**Tech Stack:** fastmcp>=2.0 (new dep, Task 44). Everything else present.

## Global Constraints

- **≤200 total changed lines per PR** (vs base, excl. uv.lock/*.md). Tests
  same PR; TDD.
- MCP tools return FULL revisions (never truncated); mirror the
  body-omission contract (omitted body on update = keep; explicit "" =
  clear); canonical edit-error strings pass through verbatim; link reltype
  defaults `relates-to`. Tool names exactly: `save, search, list, read,
  edit, link, forget` (+ `action_list, action_describe, action_invoke`
  in Task 48).
- The `/mcp` mount gets the SAME auth posture as the rest of the app
  (loopback exempt; bearer otherwise) — ASGI-level guard, since mounted
  apps bypass router dependencies.
- Handlers should be idempotent (re-emission after a crash is possible);
  handler failures are logged to the events table, never crash the write
  path. Spec §7 ordering: op applied → event appended → index updated.
- Jobs: plain FIFO, retry-with-backoff (attempts, run_after), one global
  asyncio worker; submission honors the idempotency contract.
- Plugins: normal Python packages, `mem.plugins` entry points,
  `register(registry)`; frontmatter fields namespaced under the plugin
  name; no raw SQLite for canonical state; duplicate action names/CLI
  paths fail startup.
- All HTTP handlers async def (concurrency invariant).
- Conventional commits; never switch branches, never push.

---

### Task 44: MCP mount + core verb tools

**Branch:** `pr-44-mcp` (base: `pr-43-wpe-fixes`) — model: opus

**Files:** Create `src/mem/server/mcp.py`, `tests/test_mcp.py`. Modify
`pyproject.toml` (add `fastmcp>=2.0`), `src/mem/server/app.py` (mount +
lifespan + ASGI auth guard for /mcp).

**Interfaces:**

```python
# mem/server/mcp.py
def build_mcp(service: MemService) -> FastMCP
# Tools (names exact; docstrings = tool descriptions for agents):
#   save(category?, title?, body?, project?, tags?, links?, status?, id?,
#        if_revision?, append?=False, idempotency_key?) -> SaveResult dict
#     (body param default None = omitted → not forwarded; links as
#      [[target, reltype], ...])
#   search(query, categories?, tags?, project?, all_projects?=False,
#          status?, linked_to?, rel?, since?, limit?=20) -> list[SearchResult dict]
#   list(category?, project?, all_projects?=False, tags?, status?, since?,
#        limit?=50) -> list[dict]
#   read(id_or_slug, with_links?=False, direction?="both", rel?, depth?=1)
#        -> ReadResult dict (full revision)
#   edit(id_or_slug, old_string, new_string, if_revision, idempotency_key?)
#        -> SaveResult dict (EditMatchError message must reach the caller verbatim
#        as the MCP error text)
#   link(source, target, reltype?="relates-to", remove?=False, if_revision,
#        idempotency_key?) -> SaveResult dict
#   forget(id_or_slug, if_revision, idempotency_key?) -> dict
# Service MemError subclasses → fastmcp ToolError with str(exc) verbatim.
# create_app(service) mounts: mcp_app = build_mcp(service).http_app(path="/");
# app.mount("/mcp", mcp_app) with combined lifespan (FastAPI(lifespan=...)),
# and an ASGI middleware applying the require_auth logic to /mcp requests.
```

**Testing:** `fastmcp.Client(mcp_instance)` in-process (async tests —
`pytest-asyncio` NOT present; use `anyio`-style asyncio.run wrappers or add
pytest-asyncio as a DEV dependency only — implementer's choice, document
it). Smoke: list_tools shows the 7; save→read round-trip returns full
64-char revision; edit zero-match error text contains the canonical string
verbatim; search over seeded corpus returns locator fields; link+forget
lifecycle; body-omission (save id w/o body keeps body). Mount test: HTTP
GET/POST against /mcp path via TestClient confirms the mount responds (any
non-404) and that non-loopback without token → 401/403.

- [ ] RED → implement → GREEN → commit `feat: MCP transport with core verb tools`.

---

### Task 45: events runtime

**Branch:** `pr-45-events` (base: `pr-44-mcp`) — model: sonnet

**Files:** Create `src/mem/events.py`, `tests/test_events.py`. Modify
`src/mem/service.py` (emit in write path), `src/mem/cli/admin.py` or new
small `events list` CLI, `src/mem/server/admin_routes.py` (GET /events).

**Interfaces:**

```python
class EventBus:
    def __init__(self, ops_conn)
    def register(self, name: str, handler: Callable[[dict], None], handler_name: str | None = None) -> None
    def emit(self, name: str, payload: dict) -> None
    # For each registered handler (in registration order): call it;
    # log_event(ops, name, payload, handler=handler_name, outcome="ok"|"error: ...").
    # Handler exceptions are caught + logged, never raised.
    # No handlers → still one log_event row (handler=None, outcome=None).
# MemService gains self.events = EventBus(self.ops); write path emits:
# entity.saved {id, slug, category, revision, created(bool), actor} after
# mark applied/head (before index per §7 ordering); entity.deleted {id, slug, actor} in forget.
# mem events list [--limit] CLI + GET /admin/events?limit= route.
```

- [ ] Tests: emit calls handlers in order + logs outcomes; failing handler
  logged as error, second handler still runs, write path unaffected (save
  succeeds); entity.saved emitted on create/replace/append/edit with right
  payload; entity.deleted on forget; events list CLI + route return rows.
- [ ] RED → implement → GREEN → commit `feat: event bus with logged handler outcomes`.

---

### Task 46: jobs runtime

**Branch:** `pr-46-jobs` (base: `pr-45-events`) — model: opus

**Files:** Create `src/mem/jobs.py`, `tests/test_jobs.py`. Modify
`src/mem/service.py` (JobQueue attr + handler registry), admin routes
(GET /admin/jobs, POST /admin/jobs/{id}/retry), CLI (`mem jobs list|retry`).

**Interfaces:**

```python
class JobQueue:
    def __init__(self, ops_conn)
    def register(self, job_type: str, handler: Callable[[dict], None]) -> None
    def enqueue(self, job_type: str, payload: dict, idempotency_key: str | None = None, scope: str = "local") -> int
    # idempotency via run_idempotent (op=f"job.{job_type}") returning {"job_id": id}
    def run_once(self) -> bool
    # claim oldest queued job with run_after<=now: status running → handler →
    # done | (failed after MAX_ATTEMPTS=3) | requeued with backoff
    # run_after = now + 2**attempts * 30s; returns True if a job ran
    def retry(self, job_id: int) -> None   # failed → queued, attempts reset
    async def worker(self, stop: asyncio.Event, poll: float = 1.0) -> None
    # loop: run_once in a thread (sync handlers) until stop set; started by
    # serve's lifespan (app factory gains optional start_worker=False for tests)
```

- [ ] Tests (sync run_once — no sleeps): enqueue+run_once executes handler;
  failure requeues with backoff (run_after future, attempts+1); third
  failure → failed; retry resets; FIFO order; unknown type → failed with
  message; idempotent enqueue replays same job_id (one row); jobs list
  CLI/route; worker starts+stops cleanly (asyncio.Event, short poll).
- [ ] RED → implement → GREEN → commit `feat: FIFO job queue with retrying worker`.

---

### Task 47: plugin registry (entry points)

**Branch:** `pr-47-plugin-registry` (base: `pr-46-jobs`) — model: opus

**Files:** Create `src/mem/plugins/__init__.py`, `src/mem/plugins/registry.py`,
`tests/test_plugin_registry.py`. Modify `src/mem/service.py` (load plugins
at construction unless `plugins=False`).

**Interfaces:**

```python
class PluginRegistry:
    def __init__(self)
    # contribution surfaces (spec §11):
    def add_category(self, spec: CategorySpec) -> None
    def add_relation_types(self, *names: str) -> None
    def add_embedder(self, prefix: str, factory) -> None       # delegates mem.embed.register_embedder
    def on_event(self, name: str, handler, handler_name=None) -> None
    def add_job_type(self, job_type: str, handler) -> None
    def add_action(self, spec) -> None                          # ActionSpec arrives Task 48; store now
def load_plugins(registry: PluginRegistry, group: str = "mem.plugins") -> list[str]
# importlib.metadata entry points; each ep.load() -> plugin object with
# .register(registry); returns loaded names; a plugin that raises →
# MemError naming the plugin (fail startup loudly per spec).
class PluginContext:  # spec §11 runtime context, handed to handlers/jobs
    entities  # facade: save/read/list/search bound to MemService
    relations # link/unlink
    events    # emit
    jobs      # enqueue
    blobs: Path   # .mem/blobs/<plugin>/ (created lazily)
    secrets   # config.plugin.<name> dict + env access helper
    logger
# MemService.__init__(..., plugins: bool = True): build registry, load
# entry points, apply contributions (categories into vault.registry,
# handlers into events bus, job types into queue), build a PluginContext
# per plugin name.
```

- [ ] Tests (no real pip installs — fake entry points via
  importlib.metadata monkeypatching or a directly-registered plugin
  object): register() contributions land (category usable in save;
  event handler fires on entity.saved; job type runnable; embedder prefix
  resolves); failing plugin → MemError naming it; PluginContext.blobs
  path created under .mem/blobs/<name>; secrets reads [plugin.X] config;
  plugins=False skips loading.
- [ ] RED → implement → GREEN → commit `feat: plugin registry with entry-point loading`.

---

### Task 48: actions (transport-neutral)

**Branch:** `pr-48-actions` (base: `pr-47-plugin-registry`) — model: opus

**Files:** Create `src/mem/actions.py`, `tests/test_actions.py`. Modify
server (GET /actions, POST /actions/{name}), mcp.py (action_list/
action_describe/action_invoke), CLI (`mem action list|describe|invoke`).

**Interfaces (spec §11):**

```python
class ActionSpec(BaseModel):
    name: str                      # dotted, globally unique
    description: str = ""
    cli_path: str | None = None    # e.g. "paper ingest" (client resolves later; v1 CLI: action invoke)
    input_model: type[BaseModel]
    output_model: type[BaseModel] | None = None
    mode: Literal["inline", "job"] = "inline"
    handler: Callable                     # (input: BaseModel, ctx) -> output
class ActionRegistry:
    def add(self, spec) -> None           # duplicate name/cli_path → MemError (startup failure)
    def describe(self, name) -> dict      # name, description, mode, input/output JSON Schemas
    def all(self) -> list[dict]
    def invoke(self, name, payload: dict, *, idempotency_key=None, scope="local") -> dict
    # validate payload via input_model; inline → handler now, dump output;
    # job → enqueue(f"action.{name}", payload) return {"job_id": ...};
    # idempotency via run_idempotent(op=f"action.{name}")
# HTTP: GET /actions (list), POST /actions/{name} (Idempotency-Key honored)
# MCP: action_list() / action_describe(name) / action_invoke(name, input, idempotency_key?)
# CLI: mem action list | describe NAME | invoke NAME --input JSON (or stdin JSON)
```

- [ ] Tests: registry add/duplicate startup failure; describe exposes real
  JSON Schemas; inline invoke validates (bad payload → error naming field)
  and returns declared output across ALL THREE transports (same fixture
  action asserted via HTTP, CLI, MCP — the §17 contract-parity test);
  job-mode action returns job handle and the job runs via run_once;
  idempotent invoke replays.
- [ ] RED → implement → GREEN → commit `feat: transport-neutral plugin actions`.

---

### Task 49: PluginHarness

**Branch:** `pr-49-harness` (base: `pr-48-actions`) — model: opus

**Files:** Create `src/mem/testing.py`, `tests/test_harness.py`.

**Interfaces (spec §11):**

```python
class PluginHarness:
    def __init__(self, plugin, tmp_path: Path, config_toml: str | None = None,
                 embedder: Embedder | None = None)
    # spins an in-process service against a tmp vault: Vault.init, optional
    # config overlay ([plugin.X] tables), MemService(plugins=False) + manual
    # registry application of THIS plugin's register(); exposes:
    service: MemService
    registry: PluginRegistry
    ctx: PluginContext            # the plugin's runtime context
    def emit(self, name, payload) # drive events
    def run_jobs(self)            # drain queue synchronously (run_once loop)
    def invoke(self, action_name, payload: dict) -> dict
    def http(self) -> TestClient  # over create_app(service)
    def close(self)
# Context-manager support (__enter__/__exit__ → close).
```

- [ ] Tests: a fixture plugin (defined in the test) registering a category,
  an event handler, a job type, and an inline+job action — harness drives:
  category save works; emit → handler outcome logged; run_jobs executes;
  invoke returns output; http() serves /actions; close releases (second
  harness on same tmp_path works).
- [ ] RED → implement → GREEN → commit `feat: in-process plugin test harness`.

---

### Task 50: plugin install flow

**Branch:** `pr-50-plugin-install` (base: `pr-49-harness`) — model: sonnet

**Files:** Create `src/mem/plugins/install.py`, `tests/test_plugin_install.py`.
Modify CLI (`mem plugin install|list|update|remove`).

**Behavior (spec §11):** `install <github-url|pypi-name>` → run
`uv pip install <git+https://…|name>` (subprocess, into the CURRENT env);
record pin in `<vault>/.mem/plugins.toml` (name → source, version via
importlib.metadata after install); `list` reads the file + loaded entry
points; `remove` → `uv pip uninstall` + drop pin; `update` → reinstall.
Print the restart hint (no hot reload). Tests monkeypatch subprocess.run
(no network): correct commands composed; pins round-trip; remove drops;
list merges pins + entry points; failure surfaces stderr via CliError.

- [ ] RED → implement → GREEN → commit `feat: plugin install flow with pinning`.

---

## Self-review notes (applied)

- Spec §9 MCP tools (T44+T48), §10 events/jobs (T45/46), §11 registry/
  context/actions/install/harness (T47–50). The Claude Code skill +
  deployment docs are a docs-only PR after WP-G. Named lanes,
  dead-lettering, hot reload: deferred per spec §14.
- §7 "appends its event" ordering lands in T45 (event after applied,
  before index).
- mem-zotero (WP-G) consumes: PluginHarness, events (paper.ingested),
  actions, PluginContext.secrets/blobs — all present by T49.
