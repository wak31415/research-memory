# mem v1 Implementation Roadmap (PR stack + work packages)

> **For agentic workers:** This is the high-level roadmap. Detailed, executable
> task plans live in per-work-package plan files
> (`2026-07-21-mem-v1-wp-<letter>-<name>.md`), written just before each package
> executes. REQUIRED SUB-SKILL for execution:
> superpowers:subagent-driven-development.

**Goal:** Implement mem v1 (spec: `docs/superpowers/specs/2026-07-21-mem-v1-design.md`)
as a stack of ≤200-LOC reviewable PRs: files-canonical vault, hybrid search,
one service exposing identical verbs over CLI/HTTP/MCP, plugin system.

**Architecture:** One long-lived `mem serve` process owns the vault (markdown,
canonical), `index.db` (derived, rebuildable), and `ops.db` (durable). Clients
(CLI, MCP) are thin HTTP callers. Build bottom-up: pure content layer → derived
index/search → durable ops + write path → HTTP → CLI → MCP/events/jobs/plugins.

**Tech Stack:** Python ≥3.12, uv, Typer, FastAPI + FastMCP, Pydantic v2,
plain `sqlite3` (WAL) — no ORM, FTS5 + sqlite-vec, ruamel.yaml (round-trip
frontmatter), python-ulid, httpx, pytest. `sentence-transformers` only behind
the `mem[embed]` extra.

## Global Constraints

These bind every task in every work-package plan; copy them into each plan's
Global Constraints section verbatim.

- **≤200 lines of code changed per PR** (insertions + deletions, `git diff
  --shortstat` against the PR base). Counted: `src/`, `tests/`, tool config.
  Excluded: lockfiles (`uv.lock`), generated files, prose docs (`*.md`).
- Tests accompany the code they cover **in the same PR**.
- Python ≥3.12; package layout `src/mem/`; distribution installs a `mem`
  CLI entry point.
- No ORM; plain `sqlite3` with thin helpers; WAL mode on both databases.
- `index.db` must always be fully reconstructible from vault files
  (`rm index.db && mem sync --rebuild`); `ops.db` is never derived and never
  wiped by rebuild (only by its own pre-1.0 `schema_version` gate).
- Unknown frontmatter fields round-trip unmodified — always (byte-for-byte
  where unchanged).
- Revisions: SHA-256 over canonical LF-normalized entity bytes; every write
  that can lose content requires the current revision (patch, replace, link,
  forget); create and append are exempt.
- `id` is an immutable ULID; filename/slug is a mutable human handle.
- mem never runs git. Folders starting with `_` or `.` are never scanned for
  entities.
- Server binds `127.0.0.1:6363` by default; non-localhost binds require
  `--host` **and** a configured bearer token or the server refuses to start.
- Edit patch: exact match on LF-normalized text; `old_string` must occur
  exactly once; error strings reuse Anthropic's canonical wording (see
  `docs/research/2026-07-21-llm-agent-file-editing.md`).
- Commit style: conventional commits (`feat:`, `fix:`, `test:`, `chore:`).

## PR stack mechanics

- Branch per task: `pr-NN-<slug>` (e.g. `pr-03-frontmatter`). Each branch is
  cut from the previous task's branch (PR-01 from `main`) — a single linear
  stack.
- After a task passes review: push branch, open PR with
  `gh pr create --base <previous-branch>` (PR-01 bases `main`). PR body:
  what/why, test evidence, `Part of the mem v1 stack (see roadmap)`.
- PRs stay open for the human to review/merge; when an early PR merges and
  its branch is deleted, GitHub retargets the next PR automatically.
- LOC check before opening each PR:
  `git diff --shortstat <base-branch> -- ':!uv.lock' ':!*.md'`.
- Sequential execution only (each task builds on the previous branch). No
  parallel implementers.

## Model assignments

- **Sonnet (sonnet):** mechanical/well-specified tasks — scaffolding, ids,
  slugs, config, category registry, CLI wiring, admin routes, docs.
- **Opus (opus):** subtle/integration tasks — frontmatter round-trip, entity
  mapping, write path + reconciliation, edit semantics, hybrid search fusion,
  artifacts/locators, plugin registry/actions, MCP.
- Task reviewers: sonnet for small mechanical diffs, opus for subtle ones.
  Final whole-branch review per package: opus.

## Work packages

### WP-A — Foundations (pure content layer; no service) — PRs 1–8

| PR | Branch | Contents | Model |
|----|--------|----------|-------|
| 1 | `pr-01-scaffolding` | pyproject (uv), src/mem pkg, pytest smoke, .gitignore, CLAUDE.md, README | sonnet |
| 2 | `pr-02-ids-revision` | ULID `new_id()`; `normalize_lf()`, `compute_revision()`; error hierarchy base | sonnet |
| 3 | `pr-03-frontmatter` | `parse_document`/`render_document`, ruamel round-trip, golden byte-for-byte tests | opus |
| 4 | `pr-04-slugs` | `slugify`, `unique_slug` (id-suffix collision), dated filename prefix | sonnet |
| 5 | `pr-05-entity` | Pydantic `Entity` (+Relation/Artifact/Provenance), doc↔entity mapping preserving unknown fields | opus |
| 6 | `pr-06-config` | Config models, `.mem/config.toml` load (tomllib), default template | sonnet |
| 7 | `pr-07-categories` | Traits (`dated`/`status`/`external`), six presets, declared-only + did-you-mean | sonnet |
| 8 | `pr-08-vault` | `Vault`: layout, entity discovery (skip `_`/`.`), atomic write, `init` seeding | opus |

Boundary interfaces WP-A exports (later packages consume these exact names):
`mem.ids.new_id() -> str`;
`mem.revision.normalize_lf(text) -> str`, `compute_revision(text) -> str`;
`mem.frontmatter.parse_document(text) -> Document`, `render_document(doc) -> str`
(`Document(frontmatter: CommentedMap, body: str)`);
`mem.slugs.slugify(title) -> str`, `unique_slug(title, entity_id, taken) -> str`;
`mem.entity.Entity` with `entity_from_document(doc)` / `apply_entity_to_document(entity, doc)`;
`mem.config.Config`, `load_config(vault_root) -> Config`;
`mem.categories.CategoryRegistry` (`get/add/all`, raises `UnknownCategoryError`);
`mem.vault.Vault(root)` (`entity_paths()`, `path_for()`, `atomic_write()`, `init()`).

### WP-B — Derived index & search — PRs 9–17

| PR | Branch | Contents | Model |
|----|--------|----------|-------|
| 9 | `pr-09-db-entities` | sqlite helpers (WAL/pragmas), index schema: `entities` table, upsert/get/delete | sonnet |
| 10 | `pr-10-sync-scan` | vault scan → entities table (hash/mtime change detection), unmanaged report, `--rebuild` | opus |
| 11 | `pr-11-relations` | `relations` table; extract frontmatter relations + body wikilinks; slug→id resolution | sonnet |
| 12 | `pr-12-traversal` | recursive-CTE traversal: direction/type filters, cycle suppression, depth cap (default 5) | opus |
| 13 | `pr-13-blocks` | heading split ~500–800 tokens, deterministic context header, `body` locators, `blocks` table | opus |
| 14 | `pr-14-fts` | `blocks_fts` FTS5 external-content table, BM25 leg, snippets | sonnet |
| 15 | `pr-15-embedder` | `Embedder` protocol (`embed/model_id/dims`), registry, config selection, openai(httpx) + local(lazy) providers, fake for tests | sonnet |
| 16 | `pr-16-vectors-rrf` | sqlite-vec `vectors` table, vector leg, reciprocal rank fusion, recency decay for `dated` | opus |
| 17 | `pr-17-search-filters` | metadata filters (category/tag/project/status/linked-to/since), locators in results, `search_log` hook point | sonnet |

### WP-C — Durable ops & the write path — PRs 18–25

| PR | Branch | Contents | Model |
|----|--------|----------|-------|
| 18 | `pr-18-ops-db` | `ops.db` schema (entity_heads, oplog, events, jobs, idempotency, search_log), pre-1.0 `schema_version` gate | sonnet |
| 19 | `pr-19-write-path` | `MemService.save` (create/replace/append): single-writer lock, revision validation, pending-op → atomic replace → applied + index update | opus |
| 20 | `pr-20-reconcile` | startup pending-op healing; rescan records external-change ops before advancing heads; crash-boundary tests | opus |
| 21 | `pr-21-edit` | str_replace patch (unique match, canonical error strings, CRLF normalize) wired into service | opus |
| 22 | `pr-22-idempotency` | scoped keys, canonical request hash, replay/conflict/in-progress semantics | opus |
| 23 | `pr-23-link-forget` | link/unlink (resolve slugs → ids, `--if-revision` on source), forget (op-logged hard delete) | sonnet |
| 24 | `pr-24-artifacts` | manifest validation, path containment, SHA-256 artifact revisions at scan, artifact reads | opus |
| 25 | `pr-25-blocks-v1` | `mem.blocks.v1` sidecar ingest, complete locators, block/context reads, stale-revision verification | opus |

### WP-D — HTTP API — PRs 26–29

| PR | Branch | Contents | Model |
|----|--------|----------|-------|
| 26 | `pr-26-app-auth` | FastAPI app factory, /health /status, localhost-default bind rule, bearer auth, refuse non-localhost w/o token | sonnet |
| 27 | `pr-27-entities-api` | POST/GET/PATCH/DELETE /entities, ETag/If-Match, Idempotency-Key | opus |
| 28 | `pr-28-search-api` | GET /entities (list+filters), /search, /relations POST + traversal GET | sonnet |
| 29 | `pr-29-artifacts-api` | artifact + block routes, /categories | sonnet |

### WP-E — CLI — PRs 30–33

| PR | Branch | Contents | Model |
|----|--------|----------|-------|
| 30 | `pr-30-cli-core` | Typer root, HTTP client, `MEM_URL`/`MEM_TOKEN`, `--json`, context-file discovery (`.mem.yaml` walk-up, precedence) | opus |
| 31 | `pr-31-cli-admin` | `mem init`, `mem serve`, `mem status`, `mem sync`, `mem reindex` | sonnet |
| 32 | `pr-32-cli-verbs` | `save/search/list/read` | sonnet |
| 33 | `pr-33-cli-edit` | `edit/link/forget`, `category add|list` | sonnet |

### WP-F — MCP, events/jobs, plugins — PRs 34–41

| PR | Branch | Contents | Model |
|----|--------|----------|-------|
| 34 | `pr-34-mcp` | FastMCP mounted at /mcp, core verb tools, smoke tests | opus |
| 35 | `pr-35-events` | emit + handler registration + `events` table logging, `mem events list` | sonnet |
| 36 | `pr-36-jobs` | FIFO worker (asyncio), retry-with-backoff, `mem jobs list|retry` | opus |
| 37 | `pr-37-plugin-registry` | `mem.plugins` entry-point discovery, `register(registry)`: categories/relations/embedders/handlers/job types | opus |
| 38 | `pr-38-actions` | `ActionSpec`, action registry, GET/POST /actions, `mem action list|describe|invoke`, MCP action tools | opus |
| 39 | `pr-39-plugin-install` | `mem plugin install|list|update|remove` (uv pip, `.mem/plugins.toml` pin) | sonnet |
| 40 | `pr-40-harness` | `mem.testing.PluginHarness` + contract tests (identical action behavior across transports) | opus |
| 41 | `pr-41-skill-docs` | Claude Code skill, launchd/systemd examples, deployment docs (docs-only PR) | sonnet |

### WP-G — mem-zotero (separate repo; this session if capacity remains)

Session goal (from the user): **all core-function tests across CLI + MCP pass**,
excluding anything needing explicit user input (API keys). Zotero is running
locally, so mem-zotero tests should run against the live local Zotero where
possible; tests requiring a Zotero web-API key are written but skip-marked
(`ZOTERO_API_KEY` unset → skip). Detailed plan written after WP-F.

### Follow-up (separate repo, separate plan — not this session)

- **WP-H:** `mem-paper` (Marker wrapper, `paper.ingest` action, blocks
  translation, summary subagent hook) — heavy deps (torch), deferred.

## Review protocol (senior-engineer loop)

Per superpowers:subagent-driven-development: fresh implementer per task
(model per table above), task reviewer per task (spec compliance + code
quality, including the LOC cap), fix subagents for Critical/Important
findings, Minor findings recorded in the progress ledger, whole-package
final review (opus) before that package's PRs are opened — then PRs are
pushed/opened for the package, and the next package's detailed plan is
written against the as-built interfaces.
