# mem v1 — WP-E CLI Implementation Plan (PRs 39–42)

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:subagent-driven-development.
> Task numbers continue from WP-D (ended at PR 38).

**Goal:** The `mem` CLI (spec §6 verbs + §13 context files): a thin httpx
client over the WP-D HTTP API, with `MEM_URL`/`MEM_TOKEN`/context-file
resolution, `--json` everywhere, and the local-only admin commands
(`init`, `serve`).

**Architecture:** `mem.cli.main` (Typer app, console script `mem`).
`mem.cli.client` resolves settings (flags > env > context file > builtins)
and yields an `httpx.Client`; tests inject `httpx.ASGITransport(create_app(
service))` via a module-level override, so every CLI test exercises the real
HTTP layer in-process end-to-end. Server-side: two small admin routes
(`POST /admin/sync`, `POST /admin/reindex`) land with the CLI task that
needs them.

**Tech Stack:** typer>=0.12 (new dep), httpx (present), uvicorn (present).
CLI tests via `typer.testing.CliRunner`.

## Global Constraints

- **≤200 total changed lines per PR** (insertions+deletions vs base,
  `git diff --shortstat <base> -- ':!uv.lock' ':!*.md'`). Tests same PR; TDD.
- Settings precedence exactly (spec §13): explicit flags > `MEM_URL`/
  `MEM_TOKEN` env > context file > built-ins (`http://127.0.0.1:6363`, no
  token). Context file: first `.mem.yaml` or `.config/mem.yaml` found
  walking up from cwd; keys `project`, `url`, `token_env` (all optional).
- `mem save` defaults `--project` to the context project; `mem search`/
  `mem list` default to context-project-or-no-project (the server's default
  project semantics do this — CLI just passes `--project` from context when
  set); `--all-projects` widens; explicit `--project` overrides.
- Every command supports `--json` (machine output: raw response JSON).
  Human output: concise plain text (no new formatting deps).
- Errors: HTTP error responses print `error: <detail>` to stderr and exit 1;
  connection failures print a hint naming the resolved URL and exit 2.
- Exit code 0 on success. No business logic in the CLI — parse flags →
  HTTP → print.
- All server route handlers remain `async def` (concurrency invariant).
- Conventional commits; never switch branches, never push.

---

### Task 39: CLI core — client, settings, root app

**Branch:** `pr-39-cli-core` (base: `pr-38-wpd-fixes`) — model: opus

**Files:** Create `src/mem/cli/__init__.py`, `src/mem/cli/client.py`,
`src/mem/cli/main.py`, `tests/test_cli_core.py`. Modify `pyproject.toml`
(add `typer>=0.12`; add `[project.scripts] mem = "mem.cli.main:app"`).

**Interfaces:**

```python
# mem/cli/client.py
class Settings(BaseModel):
    url: str = "http://127.0.0.1:6363"; token: str = ""; project: str | None = None
def find_context_file(start: Path) -> Path | None      # walk-up, .mem.yaml then .config/mem.yaml per dir
def load_context(path: Path) -> dict                   # ruamel safe-ish load of the 3 keys
def resolve_settings(url_flag: str | None = None, token_flag: str | None = None,
                     cwd: Path | None = None, env: Mapping[str, str] | None = None) -> Settings
# precedence: flags > MEM_URL/MEM_TOKEN env > context file (url; token via
# os.environ[token_env]) > builtins. project comes ONLY from context.
TRANSPORT_OVERRIDE: httpx.BaseTransport | None = None  # tests set this
def api_client(settings: Settings) -> httpx.Client
# base_url=settings.url; Authorization: Bearer when token; uses
# TRANSPORT_OVERRIDE when set (tests: ASGITransport(app))
class CliError(Exception): exit_code: int
def request(client, method, path, *, json_body=None, params=None, headers=None) -> httpx.Response
# raises CliError(1, f"error: {detail}") on 4xx/5xx (detail from JSON body);
# CliError(2, f"cannot reach mem server at {url}: ...") on transport errors

# mem/cli/main.py
app = typer.Typer(...)   # console-script target; global --url/--token/--json
# via a callback storing a CliState (settings, json flag) on typer Context
def out(ctx, data, human: Callable[[dict|list], str]) -> None
# --json: print json.dumps(data); else print human(data)
```

- [ ] Tests: precedence matrix (flag beats env beats context beats builtin —
  parametrized); context walk-up from a nested dir; token_env indirection;
  no context file → builtins; api_client sets bearer header;
  request() maps a 412 JSON detail to CliError(1) with the detail text and
  ConnectError to CliError(2) naming the URL; `mem --help` exits 0 and
  lists the app (CliRunner).
- [ ] RED → implement → GREEN → commit `feat: CLI core with settings resolution and test transport`.

---

### Task 40: init, serve, status, sync, reindex (+admin routes)

**Branch:** `pr-40-cli-admin` (base: `pr-39-cli-core`) — model: sonnet

**Files:** Create `src/mem/cli/admin.py`, `src/mem/server/admin_routes.py`,
`tests/test_cli_admin.py`. Modify `src/mem/cli/main.py` (register),
`src/mem/server/app.py` (include admin router).

**Server side (async def, auth like everything else):**

```
POST /admin/sync    body {"rebuild": false} -> {"sync": SyncReport, "reconcile": ReconcileReport}
POST /admin/reindex body {"embeddings": true} -> same shape (reindex = sync(rebuild=True); the
                    embeddings flag exists for spec parity — v1 semantics: full rebuild re-embeds)
```

**CLI:**

```
mem init [PATH=.]         # LOCAL: Vault.init(path); prints vault root; --json
mem serve [--host H] [--port P] [--vault PATH=.]
                          # LOCAL: validate_bind(host, token from vault config);
                          # uvicorn.run(create_app(MemService(vault)), host, port)
                          # (no test that actually binds; test validate_bind wiring via monkeypatched uvicorn.run)
mem status                # GET /status; human: key: value lines
mem sync [--rebuild]      # POST /admin/sync; human: added/updated/removed/unmanaged/errors counts
mem reindex [--embeddings] # POST /admin/reindex
```

- [ ] Tests (CliRunner + ASGI transport over tmp-vault service): init creates
  vault (config exists) and is idempotent; status human + --json; sync
  reports an externally added file; sync --rebuild works; reindex returns
  report; serve invokes uvicorn.run with resolved host/port (monkeypatched)
  and refuses non-localhost without token (exit 1, error text).
- [ ] RED → implement → GREEN → commit `feat: init, serve, status, and sync commands`.

---

### Task 41: save, search, list, read

**Branch:** `pr-41-cli-verbs` (base: `pr-40-cli-admin`) — model: opus

**Files:** Create `src/mem/cli/verbs.py`, `tests/test_cli_verbs.py`.
Modify `src/mem/cli/main.py` (register).

**CLI (spec §6 exactly):**

```
mem save --category CAT [--title T] [--project P] [--tag t]*
         [--link TARGET[:RELTYPE]]* [-m BODY | --file F | stdin]
         [--id ID (--if-revision SHA | --append)] [--status S]
         [--idempotency-key K]
  # body source precedence: -m > --file > stdin-if-piped > omitted
  # (omitted on --id keeps body server-side; omitted on create = empty)
  # --project defaults from context; --link parses target:reltype (default relates-to)
  # POST /entities (+If-Match header when --if-revision)
  # human out: "<id> <slug> rev <revision[:12]>"
mem search QUERY [--category a,b] [--tag t]* [--project P] [--all-projects]
         [--status S] [--linked-to ID [--rel TYPE]] [--since 2w] [--limit N]
  # GET /search; human: one line per hit: score, category/slug, title, snippet
mem list [CATEGORY] [--project P] [--all-projects] [--tag t]* [--status S]
         [--since X] [--limit N]     # GET /entities; human: updated, category/slug, title
mem read ID_OR_SLUG [--with-links [--direction d] [--rel t] [--depth n]]
         [--artifact AID [--block BID [--context N]]]
  # GET /entities/{id} (or artifact/block routes); human: frontmatter summary + body
```

- [ ] Tests (end-to-end through HTTP): save create prints id/slug/rev and
  file exists; save -m vs --file vs stdin; --link slug:tests lands typed
  relation; --id + --if-revision replace; --append blind; stale revision →
  exit 1 with revision-mismatch detail; save uses context project (context
  file in tmp cwd); search finds seeded corpus w/ snippet + --json locators;
  list category filter; read --json contains body + revision; read
  --with-links shows edge; read --artifact/--block routes.
- [ ] RED → implement → GREEN → commit `feat: save, search, list, and read commands`.

---

### Task 42: edit, link, forget, category

**Branch:** `pr-42-cli-edit` (base: `pr-41-cli-verbs`) — model: sonnet

**Files:** Create `src/mem/cli/edit_cmds.py`, `tests/test_cli_edit.py`.
Modify `src/mem/cli/main.py` (register).

**CLI (spec §6):**

```
mem edit ID --replace OLD NEW --if-revision SHA [--idempotency-key K]
  # PATCH /entities/{id}; canonical match errors pass through verbatim to stderr
mem link A B [--type REL] [--remove] --if-revision SHA
  # POST /relations (If-Match = source revision)
mem forget ID --if-revision SHA        # DELETE /entities/{id}
mem category list                      # GET /categories; human table
mem category add NAME [--status v1,v2] [--dated] [--external] [--folder F] [--vault PATH=.]
  # LOCAL-ONLY (documented): appends a [categories.NAME] table to
  # <vault>/.mem/config.toml (tomllib-safe append; error if exists);
  # prints restart hint. Server reload is the user's restart.
```

- [ ] Tests: edit happy (file changed via server) + zero-match exit 1 with
  the exact canonical string on stderr; link typed + remove; forget then
  read → error exit 1; category list shows presets; category add appends
  a parseable table (tomllib re-parse), duplicate → error; add with traits
  round-trips through CategoryRegistry.from_config.
- [ ] RED → implement → GREEN → commit `feat: edit, link, forget, and category commands`.

---

## Self-review notes (applied)

- §6 verb surface complete for CLI except plugin/action/jobs/events admin
  (WP-F, needs the runtimes). §13 precedence + context project pinned in
  Task 39; `mem status` prints resolved server/project (Task 40 human
  output includes the settings line).
- reindex --embeddings v1 semantics = full rebuild (re-embeds everything);
  documented in the command help text. Lazy re-embed already exists in sync.
- category add is local-only in v1 (config is vault-local; documented);
  category list is remote-capable via /categories.
