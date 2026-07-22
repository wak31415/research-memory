# mem v1 — Design

Date: 2026-07-21
Status: draft for review

## 1. Summary

mem is a portable semantic memory layer for research work. It stores memory as
markdown files in a folder the user owns (plain directory or Obsidian vault),
maintains a derived SQLite index for hybrid full-text + vector search, and
exposes a small stable verb set (`save`, `search`, `list`, `read`, `edit`,
`link`, `forget`) identically through a CLI, an HTTP API, and MCP tools.
A plugin system lets the community connect external tools (Zotero, paper
ingestion, later Notion/W&B) from their own repositories with a one-command
install.

v1 deliberately inverts one assumption of the original draft spec: **files are
canonical, SQLite is derived.** This removes the hardest subsystem
(bidirectional sync with conflict detection and convergence guarantees) and
replaces it with "parse files, rebuild index."

## 2. Goals and non-goals

Goals (v1):

- Persistent, human-auditable research memory that both humans and AI agents
  read and write through the same interfaces.
- Hybrid semantic + keyword search over all stored artifacts.
- Community plugins: authored in external repos, installed with one command.
- Runs as a service on a remote machine or localhost with identical behavior;
  network access is localhost-only by default.
- LLM-native editing without giving agents file access to the vault.

Non-goals (v1) — see §14 for the full deferred list: Notion backend,
bidirectional sync engines, cron/scheduling, CRDTs, graph databases,
sandboxed plugins, GUI.

## 3. Architecture

```
 laptop A ── CLI ──┐
 laptop B ── MCP ──┼── HTTP ──> mem serve ──> vault (markdown, canonical)
 agents  ── skill ─┘              │
                                  └─> SQLite (index + ops, derived/rebuildable)
```

One long-lived process, `mem serve`, owns everything: the vault, the SQLite
index, the periodic rescanner, the job worker, and all loaded plugins. Clients are
thin:

- **CLI** (`mem …`): HTTP client. `MEM_URL` / `MEM_TOKEN` env vars select the
  server; default `http://127.0.0.1:6363`. Every command supports `--json`.
- **MCP**: FastMCP mounted on the same FastAPI app at `/mcp` (streamable
  HTTP). Tools mirror the CLI verbs exactly.
- **Skill**: a Claude Code skill in the main repo documenting CLI usage
  patterns for agents (search before starting work, save after decisions,
  link discipline).

"Local mode" is simply the server on localhost — one codepath.

### Network and auth

- Binds `127.0.0.1` by default. Binding any other interface requires an
  explicit `--host` flag **and** a configured bearer token; the server refuses
  to start non-localhost without one.
- Recommended cross-machine access: Tailscale or SSH tunnel, documented.
- All non-localhost requests require `Authorization: Bearer <token>`.

## 4. Canonical storage: the vault

An entity is one markdown file. The vault is a plain directory (or a subfolder
of an Obsidian vault — same thing; a config toggle selects `[[wikilink]]` vs
relative-link style). One folder per category:

```
vault/
  problems/nan-loss-at-high-lr.md
  hypotheses/grad-noise-causes-divergence.md
  experiments/2026-07-21-castle-17.md
  bugs/dataloader-crash-on-empty-batch.md
  papers/attention-is-all-you-need.md
  datasets/nerf-synthetic.md
  .mem/
    config.toml        # vault-local configuration
    mem.db             # derived index (gitignored)
    blobs/             # plugin attachments
```

### Entity file format

```markdown
---
id: 01J9F3ZK7Q                # immutable ULID = identity
category: paper               # exactly one; declared categories only
title: Attention Is All You Need
project: castle               # facet, optional
tags: [transformers]          # facets, zero or more
created: 2026-07-21T16:40:00Z
updated: 2026-07-21T16:40:00Z
status: open                  # only for categories with the status trait
provenance:
  writer: plugin:zotero       # user | agent:<name> | plugin:<name>
  source: zotero:ABCD1234     # stable external ref where applicable
relations:
  - {type: informs, target: 2026-07-clip-grads}   # slug or id
zotero:                       # plugin-namespaced fields, preserved verbatim
  key: ABCD1234
---
Free-form markdown body. [[wikilinks]] in the body become untyped
`references` relations in the index.
```

Rules:

- `id` (ULID) is identity; the filename/slug is a mutable human handle
  (kebab-cased title; short id suffix on collision). Renames keep identity.
- Unknown frontmatter fields round-trip unmodified — always.
- **mem never runs git.** The op log is the always-on audit trail; users
  who keep the vault in git commit at their own cadence. No supersession
  machinery in v1: correcting memory means editing or deleting a file.
- Only files with valid mem frontmatter (an `id`) are managed. Other
  markdown files are left untouched; `mem sync` reports them as unmanaged.
  Folders starting with `_` or `.` are never scanned for entities.
- One vault per server instance.

## 5. Categories, tags, projects

Three distinct concepts:

- **Category** — exactly one per entity; structural. Determines folder,
  schema, and behavior via traits. **Declared-only**: saving to an unknown
  category is an error with a did-you-mean suggestion. `mem category add`
  declares new ones; `mem init` seeds the presets.
- **Tags** — zero or more; topical, cross-cutting (`stability`, `rope`).
  Free vocabulary.
- **Project** — dedicated frontmatter field and filter flag; "everything in
  project X" is a first-class query.

### Preset categories (v1 ships exactly these six)

| Category     | Traits                                     | Schema highlights                          |
|--------------|--------------------------------------------|--------------------------------------------|
| `problem`    | status: open/resolved                      | the research obstacle                       |
| `bug`        | status: open/fixed                         | defect; repro steps                         |
| `hypothesis` | status: untested/testing/supported/refuted | typically `addresses → problem`             |
| `experiment` | dated                                      | `tests → hypothesis`, outcome, run URLs     |
| `paper`      | external identity                          | arxiv/DOI/zotero refs                       |
| `dataset`    | external identity                          | location, format                            |

### Traits

Categories declare composable traits rather than belonging to exclusive
top-level kinds. Traits drive system behavior:

- `dated` — filename prefixed with date; recency-weighted in retrieval.
- `status: [values]` — adds a validated `status` field and `--status` filters.
- `external` — entity carries stable external identifiers; plugins resolve
  against them (dedupe on import).

Users and plugins declare categories with the same trait vocabulary, e.g.
`mem category add decision` or a plugin registering `sweep`. Core owns
`paper` and `dataset`; the Zotero plugin *decorates* `paper` with namespaced
fields rather than owning the type.

Relation types are free-form strings; config lists a suggested set
(`addresses`, `tests`, `resolves`, `based-on`, `references`, `relates-to`)
for completion. `--link target` defaults to `relates-to`; `target:reltype`
makes it typed.

## 6. The verb surface

Identical vocabulary in CLI, HTTP, and MCP. Memory verbs:

```
mem save    --category <cat> [--title T] [--project P] [--tag t]...
            [--link <target>[:<reltype>]]...
            [-m "body" | --file f | stdin]
            [--id <existing> [--append]]
mem search  "<query>" [--category a,b] [--tag t] [--project P]
            [--status s] [--linked-to <id> [--rel <type>]]
            [--since 2w] [--limit n]
mem list    [<category>] [same filters as search]      # bare: recent, all
mem read    <id|slug> [--with-links] [--json]
mem edit    <id> --replace <old_string> <new_string>   # unique-match patch
mem link    <a> <b> --type <rel> [--remove]
mem forget  <id>                                       # delete; op-logged
```

Admin verbs: `mem init`, `mem serve`, `mem sync [--rebuild]`,
`mem reindex --embeddings`, `mem category add|list`,
`mem plugin install|list|update|remove`, `mem jobs list|retry`,
`mem events list`, `mem status`.

`save` is an upsert: bare creates; `--id` updates (replace body, or `--append`).
It always returns the id/slug so callers can link to it immediately.

### Editing model

Agents never touch vault files; all edits go through the service. Three
operations, in order of preference:

1. **Patch** (primary): `mem edit X --replace <old_string> <new_string>`
   applies a str_replace-style edit to the body — the content-anchored
   format frontier models are trained on (see
   docs/research/2026-07-21-llm-agent-file-editing.md). Semantics:
   - Matching is exact on LF-normalized text; **`old_string` must occur
     exactly once**. Zero or multiple matches → the edit is not applied.
   - Errors reuse Anthropic's canonical wording (including the colliding
     line numbers on multiple matches) so agents' trained-in
     self-correction fires.
2. **Append**: `mem save --id X --append` adds to the body.
3. **Replace**: `mem read X` then `mem save --id X` rewrites the whole body
   (the fallback weaker models use anyway).

Semantics are last-writer-wins; a patch against stale content fails
naturally because `old_string` no longer matches — content anchoring gives
compare-and-swap behavior implicitly. The op log records every write.
Explicit v1.1 slots if needed: whitespace-tolerant
fallback matching, `dry_run` diff preview, atomic batched patches,
ETag/If-Match concurrency.

## 7. Derived index: SQLite

SQLite never holds truth about content: `rm .mem/mem.db && mem sync --rebuild`
fully reconstructs everything derived. Tables:

- `entities` — parsed-file cache: id, category, slug, path, title, project,
  status, frontmatter JSON, content hash, mtime.
- `relations` — edges from frontmatter + body wikilinks: source, target,
  type, resolved flag.
- `chunks` — entity_id, ordinal, text, context header.
- `chunks_fts` — FTS5 external-content table over chunks.
- `vectors` — sqlite-vec table: chunk_id, embedding, `model`, `dims`
  (embedding model version stamped per row; migration = lazy re-embed).
- Operational:
  - `oplog` — every write: ts, actor, op, entity id, detail.
  - `events` — append-only log of emitted events and handler outcomes.
  - `jobs` — plain FIFO queue: type, payload, status, attempts, run_after.
  - `search_log` — every query: params, legs, fused ranking, results.

  Pre-1.0, these tables carry no migration tooling either: a schema change
  may wipe them (release notes say so). Real migrations arrive when a
  deployed instance's history is worth preserving (tracked as an issue).

WAL mode; single-writer lock inside the service.

### Write path and reconciliation

Service write = markdown file written first, then index + oplog + event in one
SQLite transaction. A crash between the two is healed by reconciliation: a
periodic full rescan (plus on-demand `mem sync`) compares mtime + content
hash and reindexes divergent files — the same path that absorbs human edits.
One repair mechanism, exercised constantly. A live file watcher is a
deferred responsiveness optimization (issue), not a correctness
requirement: the rescan alone is already correct, just laggier.

## 8. Search

Ingest pipeline: split body by headings into ~500–800 token chunks; prepend a
deterministic context header (title, category, section path — contextual
retrieval without hot-path LLM cost); index into FTS5; embed into sqlite-vec.

Query pipeline:

1. BM25 leg: FTS5 top-50.
2. Vector leg: sqlite-vec top-50 (skipped if no embedder configured; system
   degrades to keyword search).
3. Fuse by reciprocal rank fusion (rank-based; BM25 and cosine scores are
   not comparable).
4. Mild exponential recency-decay multiplier for `dated` categories.
5. Metadata filters (category, tag, project, status, linked-to) via joins.
6. Return entities/chunks with snippets, ids, scores.

Every search is recorded in `search_log` (observability + future usage
signals for consolidation).

Deferred as feature issues — no pre-built interfaces (the extension point
ships in the same PR as the feature needing it): cross-encoder reranking,
LLM-generated chunk contexts, background consolidation.

### Embedder interface

`embed(texts) -> vectors`, `model_id`, `dims`. Selected in config:

- `local:<model>` — sentence-transformers via the `mem[embed]` optional
  extra (base install stays light); default `local:bge-small-en-v1.5`.
- `openai:<model>` — thin httpx provider with a configurable base URL,
  which also covers OpenAI-compatible endpoints; key via config/env.

Further named providers (voyage, gemini, …) are added on demand — each is
a small PR against the interface (tracked as an issue). Plugins may also
register embedders. Switching models = re-embed
(`mem reindex --embeddings`), never re-architect; FTS5 keeps working
throughout.

## 9. HTTP API

```
POST   /entities                 save (create/upsert; replace or append)
GET    /entities/{id}            read
PATCH  /entities/{id}            edit {old_string, new_string} unique-match
DELETE /entities/{id}            forget
GET    /entities                 list + filters
GET    /search                   hybrid search
POST   /relations                link / unlink
GET    /categories               declared categories + traits
GET    /health, /status
POST   /plugins/... /jobs/... /events/...   admin
```

Bearer auth on non-localhost binds. MCP tools (`save`, `search`, `list`,
`read`, `edit`, `link`, `forget`) call the same internal service layer.

## 10. Service internals

One process: FastAPI app (HTTP + MCP), periodic rescanner, a single
asyncio job worker.

### Events

Events are facts: `entity.saved`, `entity.deleted`, `paper.ingested`,
`zotero.item.added`. Plugins register handlers; the service calls them
directly when an event is emitted and logs success or failure to the
`events` table. Handlers should be idempotent (re-emission after a crash
is possible). Per-handler delivery tracking, dead-lettering, and
`mem events retry` are deferred until real failures are observed (issue).

### Jobs

A plain FIFO `jobs` table with retry-with-backoff, processed by one global
worker — which also naturally serializes heavy marker ingestion. Handlers
enqueue via context (`ctx.jobs.enqueue("paper.ingest", {...})`);
`mem jobs retry` re-runs a failed job. Named lanes, per-lane concurrency,
and idempotency keys are deferred until a second job type needs isolation
(issue).

No cron/scheduling in v1.

## 11. Plugin system

A plugin is a normal Python package exposing a `mem.plugins` entry point:

```toml
[project.entry-points."mem.plugins"]
zotero = "mem_zotero:plugin"
```

`register(registry)` may contribute:

- categories (with Pydantic frontmatter schemas, namespaced fields)
- relation types
- embedders
- CLI subcommands (a Typer app mounted as `mem <name> …`)
- event handlers
- job types

Runtime `PluginContext`: `entities` (save/read/list/search — all writes
become markdown through the service), `relations`, `events`, `jobs`, `blobs`
(attachment dir under `.mem/blobs/<plugin>/` — also where a plugin keeps
its own persistence, e.g. mem-zotero's sync cursor), `secrets`
(config/env), `logger`. A dedicated per-plugin KV store is deferred until
a plugin actually outgrows a file in its blob dir (issue).

Hard rules: no raw SQLite access for canonical state; frontmatter fields
namespaced under the plugin name; custom tables only as `plugin_<name>_*`
derived caches.

### Install flow

```
mem plugin install <github-url | pypi-name>
  → uv pip install (git+https://… or PyPI) into the server environment
  → pin recorded in .mem/plugins.toml
  → service restart (no hot-reload machinery)
mem plugin list | update | remove
```

Trust model is pip's: installing a plugin runs its code. Stated plainly in
docs; sandboxing/out-of-process plugins are an explicit v2 direction.

### Community enablement

- `mem.testing.PluginHarness`: spins an in-process service against a tmp
  vault — needed anyway by mem-zotero's and mem-paper's own test suites,
  and by extension any third-party author.
- A `mem-plugin-template` repo is deferred: it gets extracted from
  mem-zotero/mem-paper once the "write a plugin" motion has been done
  twice for real (issue).

## 12. v1 plugins (separate repos — they are the proof of the contract)

### mem-paper

- `mem paper ingest <pdf-path | arxiv-id/url | doi>` is **the single entry
  point for getting a paper into the system** — Zotero filing and
  summarization happen via the event chain below, not separate commands.
- The job: fetch PDF → **marker** (github.com/datalab-to/marker — wrapped,
  not reimplemented) → full text + figures → create/update the paper
  entity → chunk + index → emit `paper.ingested`.
- Full converted text is a derived document in a visible, configurable
  folder (default `_fulltext/<slug>.md` — underscore keeps it out of
  entity scanning but linkable/openable in Obsidian). The paper entity
  stays human-scale (metadata, summary, your notes) and **links to the
  full-text file**; the full text is chunked and indexed under the paper
  entity, so search hits inside the paper surface the paper.
- **Summaries are written by a subagent, not by plugin code.** On
  `paper.ingested`, the plugin runs a configurable agent command (e.g.
  headless Claude Code with the mem skill), handing it the paper id. The
  subagent reads the indexed full text through mem and writes the
  summary, links, and any claims back through `mem save`/`mem edit`, with
  provenance `agent:<name>`. Empty config disables it. No LLM API calls
  inside the plugin.
- marker (torch etc.) arrives as this plugin's dependency; core stays light.

### mem-zotero

- Primary purpose: **adding papers to the Zotero library** (mem → Zotero).
  A handler on `paper.ingested` creates-or-finds the item (dedupe by
  DOI/arXiv id), attaches the PDF, and files it into a collection —
  default from config, overridable per ingest (`mem paper ingest
  --collection X`, forwarded through the job payload); missing collections
  are created. The Zotero item key is written back into the paper entity's
  `zotero:` namespaced fields. Emits `zotero.item.added`.
- Connects via the Zotero web API (api.zotero.org + API key) so it works
  when the service runs on a headless remote box; the local Zotero HTTP
  API is a possible later addition.
- Importing an existing Zotero library into mem (Zotero → mem, items +
  annotations) is deferred (issue).

The chain `mem paper ingest` → `paper.ingested` → {Zotero filing, summary
subagent} is the composition story: three independent pieces, zero
orchestration code.

### Explicitly not a plugin: W&B

Experiment links are core entities: an `experiment` with a run URL, linked to
problems/hypotheses. Bulk metric import is a fine community plugin later.

## 13. Configuration

`vault/.mem/config.toml`:

```toml
[vault]
link_style = "wikilink"        # or "markdown"

[server]
host = "127.0.0.1"
port = 6363                    # "mem" on a keypad
token = ""                     # required for non-localhost binds

[search]
embedder = "local:bge-small-en-v1.5"

[categories.problem]
status = ["open", "resolved"]
# ... presets seeded by `mem init`; users edit/add freely

[relations]
suggested = ["addresses", "tests", "resolves", "based-on", "references", "relates-to"]

[plugin.zotero]
library_id = "1234567"
api_key_env = "ZOTERO_API_KEY"
default_collection = "mem"

[plugin.paper]
summary_agent = "claude -p"    # command handed the paper id; empty disables
```

Secrets (API keys) via environment or a separate untracked secrets file.

## 14. Scope ledger

In v1:

- Files-canonical vault, six preset categories with traits, declared-only
  categories, tags, projects.
- Hybrid search (FTS5 + sqlite-vec + RRF + recency), local + API embedders.
- Verb surface across CLI / HTTP / MCP + Claude Code skill.
- Editing through the service: str_replace patch (unique-match) +
  append + full replace.
- Op log, search log, events (direct dispatch, outcomes logged) + FIFO
  jobs (single worker, retry with backoff).
- Plugin system: entry points, registry, context, install flow, testing
  harness.
- mem-zotero and mem-paper plugins in separate repos.

Deferred (deliberately):

- Notion backend (API-based storage backend; interface stays pluggable).
- W&B plugin, cron/scheduling, CRDTs, graph databases, GUI.
- Bidirectional sync engines of any kind.
- Cross-encoder rerank, LLM chunk contexts, consolidation job (v1.1 slots).
- Editing extras: whitespace-tolerant fallback matching, dry_run diff
  preview, atomic batched patches, ETag/If-Match — v1.1 slots.
- Queue reliability engineering: per-handler delivery tracking,
  dead-lettering, named lanes, idempotency keys (feature issue).
- Live file watcher over the periodic rescan (feature issue).
- Additional embedder providers beyond local + openai (feature issue).
- Versioned migrations for operational tables (feature issue).
- `mem-plugin-template` repo, extracted from the two plugins (feature
  issue).
- Zotero → mem library import (items + annotations) — v1 only writes
  mem → Zotero (feature issue).
- `pinned` trait and per-plugin KV state — added with the features that
  need them (feature issue).
- Bi-temporal supersession (op log — plus git, if the user versions the
  vault — covers history at this scale).
- Any git automation: mem never commits; versioning the vault is the
  user's choice and cadence.
- Plugin sandboxing / out-of-process plugins (v2 direction).
- Tasks as a preset category (task managers exist; stale todos pollute).

## 15. Technology

Python 3.12+, uv. Typer (CLI), FastAPI + FastMCP (HTTP/MCP), Pydantic
(schemas), plain `sqlite3` with thin helpers — no ORM: FTS5/sqlite-vec
require raw SQL anyway and the whole database is rebuildable pre-1.0, so
schema changes are `mem sync --rebuild` (operational tables may be wiped;
release notes say so). sentence-transformers behind the `mem[embed]` extra.

The CLI binary is `mem`; the PyPI distribution name is chosen at first
publish from whatever is available nearest to `mem` — this does not affect
the design.

Deployment: documented launchd/systemd unit examples for `mem serve`;
no service-manager integration in v1. `mem forget` hard-deletes the file
(recoverable via git where the user versions the vault).

## 16. Development workflow

The repo's CLAUDE.md establishes (and the implementation plan is sliced to
respect):

- **Every PR must be humanly readable: at most 200 lines of code changed.**
  Work is decomposed into reviewable increments; a feature that cannot fit
  becomes a stack of PRs. Generated files and lockfiles are excluded from
  the count.
- Tests accompany the code they cover within the same PR.

## 17. Testing

- pytest with tmp-vault fixtures.
- Golden round-trip tests: frontmatter (including unknown fields) survives
  parse → write cycles byte-for-byte where unchanged.
- Fixture corpus with asserted hybrid-search hits (keyword-only and
  semantic).
- Reconciliation tests: external file edits, renames, deletions, crash
  between file write and index commit.
- Edit-matching tests: unique match applies; zero/multiple matches reject
  with canonical error strings; CRLF input normalized.
- API tests over httpx; MCP tool smoke tests.
- Plugin contract tests via `mem.testing.PluginHarness` (also exercised by
  the template repo's CI).

## 18. Design principles (carried from the original spec, amended)

- mem owns identity, semantics, provenance, relationships, lifecycle —
  **expressed as files the user can read, edit, and git**.
- SQLite is an index, never a second source of truth.
- Plugins translate external systems; they never own core categories.
- Humans and AI agents use the same verbs against the same memory.
- Domain systems (Zotero, W&B) stay authoritative for their native objects.

## Appendix: research-informed decisions

From a July 2026 survey of agent-memory systems (Mem0, Zep/Graphiti, Letta,
Cognee, Hindsight, sqlite-memory, ByteRover, Claude Code's file memory, et
al.):

- **Files-canonical + SQLite index** is where self-hosted systems converged
  (sqlite-memory, memweave, ByteRover): human-auditable, git-versioned,
  survives embedding-model changes. The DB-canonical school's #1 complaint
  is opaque, uneditable memory.
- **Hybrid BM25 + dense with RRF, then rerank** is the universal retrieval
  stack among systems that benchmark well; fully demonstrated on
  FTS5 + sqlite-vec. Anthropic measured hybrid → 49% retrieval-failure
  reduction, +rerank → 67% — hence the reserved rerank slot.
- **Recency weighting** addresses the documented staleness-inversion failure
  mode of pure cosine ranking.
- **Provenance columns on every memory** (writer, source, embedding model
  version) cover multi-agent attribution, poisoning forensics, and embedding
  migration simultaneously.
- **Declared-only categories** and no untyped catch-all: memory pollution
  from auto-harvesting is the field's most-cited failure mode; a controlled
  taxonomy is the cheapest guardrail.
- **Observability logs** (every search, every write) are repeatedly cited as
  the difference between debuggable and hopeless memory systems.
- **Curation over harvesting**: no hot-path LLM extraction; research content
  arrives structured via plugins, and humans/agents deliberately promote
  findings. Background consolidation is a v1.1 job, off the hot path
  (Letta sleep-time pattern).
