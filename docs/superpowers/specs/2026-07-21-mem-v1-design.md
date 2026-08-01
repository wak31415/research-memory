# mem v1 — Design

Date: 2026-07-21
Status: draft for review

## 1. Summary

mem is a portable semantic memory layer for research work. It stores memory as
markdown files in a folder the user owns (plain directory or Obsidian vault),
maintains a derived SQLite index for hybrid full-text + vector search, keeps
durable operational state in a separate SQLite database, and
exposes a small stable verb set (`save`, `search`, `list`, `read`, `edit`,
`link`, `forget`) identically through a CLI, an HTTP API, and MCP tools.
A plugin system lets the community connect external tools (Zotero, paper
ingestion, later Notion/W&B) from their own repositories with a one-command
install.

v1 deliberately inverts one assumption of the original draft spec: **files are
canonical for research content; SQLite search state is derived.** Durable
operational state is explicitly separate from content. This removes the
hardest subsystem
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
                                  ├─> SQLite (search index, derived/rebuildable)
                                  └─> SQLite (operations, durable)
```

One long-lived process, `mem serve`, owns everything: the vault, both SQLite
databases, the periodic rescanner, the job worker, and all loaded plugins.
Clients are thin:

- **CLI** (`mem …`): HTTP client. `MEM_URL` / `MEM_TOKEN` env vars select the
  server; default `http://127.0.0.1:6363`. Every command supports `--json`.
- **MCP**: FastMCP mounted on the same FastAPI app at `/mcp` (streamable
  HTTP). Core tools mirror the memory verbs and expose the generic action
  discovery/invocation surface.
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
    index.db           # derived search index (gitignored)
    ops.db             # durable operations/events/jobs (gitignored)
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
  - {type: informs, target: 01J9F42D1P}            # immutable target id
artifacts:
  - id: fulltext
    role: fulltext
    path: _fulltext/attention-is-all-you-need.md
    media_type: text/markdown
    blocks: _fulltext/attention-is-all-you-need.blocks.jsonl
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
- Typed frontmatter relations always store immutable target ids. CLI/API
  inputs may use a slug, but the service resolves it to an id before writing.
  Body wikilinks remain human-oriented, untyped references and may use slugs.
- **mem never runs git.** The durable op log is the always-on audit trail; users
  who keep the vault in git commit at their own cadence. No supersession
  machinery in v1: correcting memory means editing or deleting a file.
- Only files with valid mem frontmatter (an `id`) are managed. Other
  markdown files are left untouched; `mem sync` reports them as unmanaged.
  Folders starting with `_` or `.` are never scanned for entities.
- One vault per server instance.

### Artifacts and evidence locators

An entity may declare zero or more artifacts: full text, a converted notebook,
an exported table, a transcript, or another file whose contents belong to the
entity but should not inflate its human-scale body. The manifest in entity
frontmatter is canonical; artifact files may be produced by plugins or humans.

Artifact rules:

- `id` is stable within the entity. `path` is vault-relative and must remain
  inside the vault.
- **Revisions are derived, not declared.** The service computes the SHA-256
  of artifact bytes (and of block sidecars) at scan/ingest time and stores
  them in the index; frontmatter holds only the declaration above. mem
  never rewrites entity files for its own bookkeeping. Locators quote the
  revisions current at read time; verifying a held locator compares its
  revisions against the index.
- Text artifacts may declare a JSONL `blocks` sidecar in the core
  `mem.blocks.v1` format. Each record contains `id`, `text`, optional
  `parent_id`, `section_path`, `page`, `bbox`, and source character offsets.
  Block ids are stable within a sidecar revision; a complete locator is
  `(entity_id, artifact_id, artifact_revision, blocks_revision, block_id)`.
- Core validates manifests, reads declared artifacts, ingests `mem.blocks.v1`,
  and returns locators. Core does not parse PDFs or understand Marker output.
  A producer such as `mem-paper` translates its native output into the core
  block format.
- Entity bodies use the same locator shape with reserved artifact id `body`;
  its entity revision supplies both revision fields. Heading-derived body
  blocks therefore have stable ids and are addressable in the same way as
  imported full text. Note the honest limit: any body edit changes the
  entity revision and thus invalidates all body locators — body block ids
  buy addressing and verification, not stability across edits.
- Search results always include their locator. `read` can fetch an artifact, a
  single block, or a bounded number of sibling blocks around it. Callers can
  verify `artifact_revision` before relying on a previously retrieved block.
- Files in `_` or `.` folders are still excluded from entity discovery, but an
  explicitly declared artifact there can be read and indexed. Undeclared files
  remain untouched.
- Producers write artifact content and block sidecars atomically before
  updating the entity manifest, so readers never observe a manifest pointing
  at a partially written artifact.

## 5. Categories, tags, projects

Three distinct concepts:

- **Category** — exactly one per entity; structural. Determines folder,
  schema, and behavior via traits. **Declared-only**: saving to an unknown
  category is an error with a did-you-mean suggestion. `mem category add`
  declares new ones; `mem init` seeds the presets.
- **Tags** — zero or more; topical, cross-cutting (`stability`, `rope`).
  Free vocabulary.
- **Project** — dedicated frontmatter field and filter flag; "everything in
  project X" is a first-class query. One vault serves many projects; a
  per-repo context file supplies the default project (see §13).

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

### The backlog pattern (recipe, not a preset)

Execution tasks — due dates, recurrence, reminders — stay in task
managers; the original cut stands (a stale todo is a lie). What belongs in
research memory is the **backlog of ideas and candidate directions**,
which ages gracefully (a stale idea is still an idea). The blessed
pattern needs zero core code:

- Declare it: `mem category add backlog` (no traits). One entity per
  project (`backlog-<project>`); the body is a checkbox list under a few
  headings. Obsidian Tasks/Kanban decorations (`📅`, `[due:: …]`,
  `^blockids`) are opaque body text — round-tripped verbatim, indexed for
  search.
- Capture: type in Obsidian (the rescan absorbs it), or blind-append from
  anywhere — `mem save --id backlog-castle --append -m "- [ ] try cosine
  warmup"` (append needs no revision, by design).
- Check off with a unique-match patch:
  `mem edit backlog-castle --replace "- [ ] try cosine…" "- [x] try cosine… ✅ 2026-07-21"`.
- Promotion is curation: an item that gains weight becomes a real entity
  (`problem`, `hypothesis`, a user-declared `idea`) and its line becomes a
  wikilink. A guardrailed `backlog.review` subagent action — sweep capture
  surfaces including Notion, dedupe against anchors, propose promotions,
  dry-run diff by default, never delete on the remote side — is deferred
  (issue).

## 6. The verb surface

Identical vocabulary in CLI, HTTP, and MCP. Memory verbs:

```
mem save    --category <cat> [--title T] [--project P] [--tag t]...
            [--link <target>[:<reltype>]]...
            [-m "body" | --file f | stdin]
            [--id <existing> (--if-revision <sha256> | --append)]
            [--idempotency-key <key>]
mem search  "<query>" [--category a,b] [--tag t] [--project P]
            [--status s] [--linked-to <id> [--rel <type>]]
            [--since 2w] [--limit n]
mem list    [<category>] [same filters as search]      # bare: recent, all
mem read    <id|slug> [--with-links [--direction in|out|both]
            [--rel <type>] [--depth n]] [--artifact <artifact-id>]
            [--block <block-id> [--context n]] [--json]
mem edit    <id> --replace <old_string> <new_string>
            --if-revision <sha256>                     # unique-match patch
mem link    <a> <b> --type <rel> [--remove]
            --if-revision <source-sha256>
mem forget  <id> --if-revision <sha256>                 # delete; op-logged
```

Admin verbs: `mem init`, `mem serve`, `mem sync [--rebuild]`,
`mem reindex --embeddings`, `mem category add|list`,
`mem plugin install|list|update|remove`, `mem jobs list|retry`,
`mem events list`, `mem action list|describe|invoke`, `mem status`.

`save` is an upsert: bare creates; `--id` updates (replace body, or `--append`).
It always returns the id, slug, and revision so callers can link to it or make
a conditional update immediately. Every mutating command accepts an
`--idempotency-key`; retries with the same key and request body return the
recorded response, while reuse with a different body is an error.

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

Every successful read returns a strong revision: SHA-256 over the canonical,
LF-normalized entity bytes, rendered as an HTTP `ETag` and as `revision` in
JSON/CLI/MCP responses. **Every write that can lose content requires the
current revision** — patch, full replacement, link changes, and deletion
(`If-Match` in HTTP, `--if-revision` elsewhere); mismatch returns HTTP 412
and does not write. This is the service-side form of the read-before-edit
rule agents already follow, so a well-behaved caller pays nothing extra.
The named revision may be the full digest or, git-style, a leading prefix of
at least 12 characters — exactly the width human-facing output prints, so a
displayed revision round-trips. A prefix is never ambiguous (there is one
current revision to compare against), a shorter value is refused with 412
naming the minimum, and any non-prefix still fails; the compare-and-swap
token handed to storage remains the full current revision.
Two deliberate exemptions: **create** (nothing to precondition; the
idempotency key guards duplicate creation) and **append** (cannot clobber
existing content by construction, keeping blind quick-capture — e.g.
appending to a backlog — a single call). A patch against stale content
additionally fails naturally when `old_string` no longer matches. Explicit
v1.1 slots remain: whitespace-tolerant fallback matching, `dry_run` diff
preview, and atomic batched patches.

### Idempotent mutations

All mutation transports accept an idempotency key. The service scopes it to
the authenticated/local caller and operation name, stores a canonical request
hash plus the completed response in `ops.db`, and enforces:

- first use executes the operation;
- an identical retry returns the original status and response without emitting
  another operation or event;
- reuse with a different request hash fails with HTTP 409-equivalent semantics;
- an interrupted in-progress request is completed or reconciled before retry.

This applies to entity writes, relation changes, plugin action invocation, and
job submission. Idempotency is independent of revision checking: the former
makes retries safe; the latter prevents stale writes.

## 7. SQLite state

### Derived search index

`index.db` never holds truth: `rm .mem/index.db && mem sync --rebuild` fully
reconstructs it from entity files and their declared artifacts. Tables:

- `entities` — parsed-file cache: id, category, slug, path, title, project,
  status, frontmatter JSON, content hash, mtime.
- `relations` — edges from frontmatter + body wikilinks: source, target,
  type, resolved flag; indexed in both source and target directions.
- `artifacts` — declared artifact id, role, path, media type, artifact and
  block-sidecar revisions.
- `blocks` — entity_id, artifact_id, artifact_revision, blocks_revision,
  stable block_id, ordinal, text, structural/page locator, context header.
- `blocks_fts` — FTS5 external-content table over blocks.
- `vectors` — sqlite-vec table: block key, embedding, `model`, `dims`
  (embedding model version stamped per row; migration = lazy re-embed).

Relations use SQLite recursive CTEs for incoming/outgoing/both traversal with
relation-type filters, cycle suppression, and a configured maximum depth
(default 5). Results include edge direction, depth, and path. No in-memory
graph copy or graph database is involved.

### Durable operational database

`ops.db` is not derived and is never removed by `sync --rebuild`. Pre-1.0
it carries a `schema_version` gate: on mismatch the service wipes and
recreates it, loudly, with release notes saying so — its contents (logs,
queue, idempotency records) are cheap to lose before 1.0. Ordered forward
migrations and a backup/restore procedure begin at 1.0 (issue #5). Tables:

- `entity_heads` — last observed revision and path for reconciliation.
- `oplog` — operation intent and outcome: ts, actor, op, entity id,
  before/after revision, request detail, state.
- `events` — append-only emitted events and handler outcomes.
- `jobs` — work queue: type, payload, status, attempts, run_after, lane.
- `idempotency` — caller scope, operation, key, request hash, state, response.
- `search_log` — every query: params, legs, fused ranking, results.

Both databases use WAL mode. The service's single-writer lock covers revision
validation, file replacement, operational records, and index updates.

### Write path and reconciliation

A service write first validates revision and idempotency, then commits a
`pending` operation intent to `ops.db`, atomically replaces the markdown file,
and finally marks the operation applied, appends its event, records the
idempotent response, and updates `index.db`. A crash at any boundary is healed
by reconciliation: pending operations include their expected before/after
revisions, so startup can determine whether to complete, retry, or mark them
failed without duplicating a write or event.

The periodic full rescan (plus on-demand `mem sync`) compares files and
declared artifacts against `entity_heads` and the derived index. This is the
same path that absorbs human edits and reindexes divergent content. Before it
advances an entity head for an external edit, it records the observed
before/after revisions as an external-change operation. A live file watcher
remains a deferred responsiveness optimization, not a correctness requirement.

## 8. Search

Ingest pipeline: split the entity body by headings into ~500–800 token blocks
and ingest declared `mem.blocks.v1` sidecars; prepend a deterministic context
header (title, category, artifact role, section path — contextual retrieval
without hot-path LLM cost); index into FTS5; embed into sqlite-vec.

Query pipeline:

1. BM25 leg: FTS5 top-50.
2. Vector leg: sqlite-vec top-50 (skipped if no embedder configured; system
   degrades to keyword search).
3. Fuse by reciprocal rank fusion (rank-based; BM25 and cosine scores are
   not comparable).
4. Mild exponential recency-decay multiplier for `dated` categories.
5. Metadata filters (category, tag, project, status, linked-to) via joins.
6. Return entities/blocks with snippets, scores, and complete evidence
   locators `(entity_id, artifact_id, artifact_revision, blocks_revision,
   block_id)`.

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
POST   /entities                 save; replace requires If-Match (append exempt)
GET    /entities/{id}            read; returns ETag/revision
PATCH  /entities/{id}            edit {old_string, new_string}; requires If-Match
DELETE /entities/{id}            forget; requires If-Match
GET    /entities                 list + filters
GET    /search                   hybrid search
POST   /relations                link / unlink; requires If-Match (source)
GET    /entities/{id}/relations  directional/type/depth traversal
GET    /entities/{id}/artifacts/{artifact_id}
GET    /entities/{id}/artifacts/{artifact_id}/blocks/{block_id}?context=N
GET    /categories               declared categories + traits
GET    /actions                  discover plugin action schemas
POST   /actions/{name}           invoke plugin action
GET    /health, /status
POST   /plugins/... /jobs/... /events/...   admin
```

Mutations accept `Idempotency-Key`; conditional entity writes use `If-Match`.
Bearer auth applies on non-localhost binds. MCP tools (`save`, `search`,
`list`, `read`, `edit`, `link`, `forget`, `action_list`, `action_describe`,
`action_invoke`) call the same internal service layer.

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

A `jobs` table with retry-with-backoff, processed by one global
worker — which also naturally serializes heavy marker ingestion. Handlers
enqueue via context (`ctx.jobs.enqueue("paper.ingest", {...})`);
`mem jobs retry` re-runs a failed job. Submission uses the core idempotency
contract. A handler that knows a retry cannot help — an upstream 4xx, a
misconfiguration — raises `mem.errors.PermanentJobError` (`from` the original
error, so the diagnostic is kept) and the queue fails the job on that attempt
instead of backing off.

Ordering is FIFO **within a lane**, round robin **across** lanes: the worker
takes the smallest lane ordered after the one it served last, wrapping around
when there is none, and skips lanes with nothing due. A job's lane is
`enqueue(lane=...)` when given, else the payload's `project`, else the job
type — so two agents working different projects take turns instead of one
agent's bulk batch (or bulk `mem jobs retry --failed`, which resurrects low ids
straight to the head of an id-ordered queue) starving the other for hours. One
lane behaves exactly like the old global FIFO. Per-lane *concurrency* remains
deferred: one worker still runs one job at a time.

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
- actions (transport-neutral Pydantic input/output contracts)
- event handlers
- job types

Runtime `PluginContext`: `entities` (save/read/list/search — all writes
become markdown through the service), `artifacts`, `relations`, `events`,
`jobs`, `blobs`
(attachment dir under `.mem/blobs/<plugin>/` — also where a plugin keeps
its own persistence, e.g. mem-zotero's sync cursor), `secrets`
(config/env), `logger`. A dedicated per-plugin KV store is deferred until
a plugin actually outgrows a file in its blob dir (issue).

Hard rules: no raw SQLite access for canonical state; frontmatter fields
namespaced under the plugin name; custom tables only as `plugin_<name>_*`
derived caches.

### Plugin actions

An action is an `ActionSpec`: globally unique dotted `name`, optional CLI path,
description, Pydantic input model, Pydantic output model, execution mode
(`inline` or `job`), and handler. Pydantic generates the JSON Schema used for
discovery, validation, OpenAPI, CLI arguments, and MCP descriptions. Duplicate
names/CLI paths or invalid schemas fail service startup.

Every action is available without installing plugin code in the thin client:

- CLI: `mem action describe <name>` and `mem action invoke <name>` are always
  available. The thin CLI resolves a declared convenience path such as
  `mem paper ingest` from the server's action registry; no client-side plugin
  code is required.
- HTTP: `GET /actions` and `POST /actions/{name}`.
- MCP: `action_list`, `action_describe`, and
  `action_invoke(name, input, idempotency_key)`.

All adapters invoke the same registered handler and return the declared output
shape. `job` actions return the core job handle immediately. Action invocation
uses the same idempotency contract as core mutations. The registry uses Python
entry-point discovery plus Pydantic directly; a hook framework is unnecessary
until plugins need ordered multi-handler hook composition.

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

## 12. v1 plugins (separate workspace packages — they prove the contract)

The official plugins live under `plugins/` in the main repository. Each keeps
its own distribution metadata, entry points, dependency boundary, and tests;
the monorepo location does not make plugin dependencies part of core.

### mem-paper

- The `paper.ingest` plugin action, exposed as
  `mem paper ingest <pdf-path | arxiv-id/url | doi>`, is **the single entry
  point for getting a paper into the system** — Zotero filing and
  summarization happen via the event chain below, not separate commands.
- The job: fetch PDF → **Marker** (github.com/datalab-to/marker — wrapped,
  not reimplemented) → full text + figures + structured blocks → translate
  Marker blocks to `mem.blocks.v1` → create/update the paper entity and
  artifact manifest → index → emit `paper.ingested`.
- Full converted text is a derived document in a visible, configurable
  folder (default `_fulltext/<slug>.md` — underscore keeps it out of
  entity scanning but linkable/openable in Obsidian). The paper entity
  stays human-scale (metadata, summary, your notes) and **links to the
  full-text file**; the full text and versioned JSONL block sidecar are declared
  as artifacts, so search hits inside the paper surface the paper with a block
  and page locator. The source PDF and conversion inputs are hashed; a changed
  conversion produces a new artifact revision rather than silently reusing
  old locators.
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
max_traversal_depth = 5

[plugin.zotero]
library_id = "1234567"
api_key_env = "ZOTERO_API_KEY"
default_collection = "mem"

[plugin.paper]
summary_agent = "claude -p"    # command handed the paper id; empty disables
```

Secrets (API keys) via environment or a separate untracked secrets file.

### Project context files

The memory serves multiple projects from one vault; `project` is the
partition. A small context file in each working repository pins the
default — found by walking up from the current directory (first match of
`.mem.yaml` or `.config/mem.yaml`):

```yaml
project: castle
url: http://127.0.0.1:6363   # optional server override
token_env: MEM_TOKEN         # optional
```

- `mem save` defaults `--project` to the context project.
- `mem search` / `mem list` default to entities in the context project
  **or with no project set** — papers and other cross-project memory stay
  visible. `--all-projects` widens; explicit `--project` overrides.
- Precedence: explicit flags > `MEM_URL`/`MEM_TOKEN` env > context file >
  built-ins. `mem status` prints the resolved project and server.

Projects stay free-form strings; the context file turns typos into a
set-once concern instead of a per-command one.

## 14. Scope ledger

In v1:

- Files-canonical vault, six preset categories with traits, declared-only
  categories, tags, projects.
- Hybrid search (FTS5 + sqlite-vec + RRF + recency), local + API embedders.
- Declared artifacts with versioned `mem.blocks.v1` evidence locators and
  context reads; format-specific conversion remains in plugins.
- Verb surface across CLI / HTTP / MCP + Claude Code skill.
- Editing through the service: str_replace patch (unique-match) +
  append + conditional full replace; strong revisions/ETags and idempotent
  mutations.
- Immutable-id typed relations with directional, bounded recursive traversal.
- Separate `index.db` (rebuildable) and `ops.db` (durable;
  schema-version gate pre-1.0, migrations at 1.0): op log, search log,
  events, idempotency records, and lane-fair jobs.
- Plugin system: entry points, transport-neutral Pydantic action registry,
  context, install flow, and testing harness.
- First-party mem-zotero, mem-paper, and mem-notion workspace packages under
  `plugins/`, with dependencies kept out of core.

Deferred (deliberately):

- W&B plugin, cron/scheduling, CRDTs, graph databases, GUI.
- Bidirectional sync engines of any kind.
- Cross-encoder rerank, LLM chunk contexts, consolidation job (v1.1 slots).
- Editing extras: whitespace-tolerant fallback matching, dry_run diff
  preview, atomic batched patches — v1.1 slots.
- Queue reliability engineering: per-handler delivery tracking,
  dead-lettering, named lanes (feature issue).
- Live file watcher over the periodic rescan (feature issue).
- Additional embedder providers beyond local + openai (feature issue).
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
  The backlog recipe in §5 covers ideas/backlog with existing verbs; the
  `backlog.review` subagent action + Notion capture-surface transport are
  a feature issue.

## 15. Technology

Python 3.12+, uv. Typer (CLI), FastAPI + FastMCP (HTTP/MCP), Pydantic
(schemas), plain `sqlite3` with thin helpers — no ORM: FTS5/sqlite-vec
require raw SQL anyway. Index schema changes use `mem sync --rebuild`.
`ops.db` uses a `schema_version` gate pre-1.0 (wipe-and-recreate on
mismatch, release-noted); ordered SQL migrations in a `schema_migrations`
table begin at 1.0, and the implementation does not add Alembic without
also adopting SQLAlchemy. sentence-transformers sits behind the
`mem[embed]` extra.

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
  before/after file replacement and each operational/index commit boundary.
- Edit-matching tests: unique match applies; zero/multiple matches reject
  with canonical error strings; CRLF input normalized.
- Revision tests: stable ETags, stale `If-Match` rejection; patch, replace,
  link, and delete demand a revision; append and create do not.
- Idempotency tests: identical retries replay the stored response, mismatched
  request hashes reject, and crash recovery never duplicates writes/events.
- Relation tests: slug inputs normalize to ids; incoming/outgoing traversal,
  type filters, cycles, and depth limits are deterministic.
- Artifact tests: path containment, hash validation, `mem.blocks.v1` parsing,
  stable locators, context windows, rebuilds, and stale artifact revisions.
- API tests over httpx; MCP tool smoke tests.
- Plugin contract tests via `mem.testing.PluginHarness`, including identical
  action discovery, validation, invocation, and output across CLI/HTTP/MCP.
- `ops.db` schema-version gate tests (wipe on mismatch, pre-1.0); index
  rebuilds must neither mutate nor erase operational rows.

## 18. Design principles (carried from the original spec, amended)

- mem owns identity, semantics, provenance, relationships, lifecycle —
  **expressed as files the user can read, edit, and git**.
- Markdown plus declared artifacts are canonical research content;
  `index.db` is derived and `ops.db` is durable operational truth.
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
