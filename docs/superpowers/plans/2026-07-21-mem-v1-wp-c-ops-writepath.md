# mem v1 — WP-C Durable Ops & Write Path Implementation Plan (PRs 22–31)

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:subagent-driven-development.
> Task numbers continue from WP-B (ended at Task/PR 21).

**Goal:** `ops.db` (durable operational truth) and `MemService` — the single
service layer implementing the memory verbs (save/edit/link/forget/read/
list/search/sync) with revision checks, op-logging, crash reconciliation,
idempotency, and artifact/evidence support. CLI/HTTP/MCP (WP-D/E/F) are thin
adapters over `MemService`.

**Architecture:** A service write: validate (category/revision/idempotency)
→ commit `pending` op intent to ops.db → atomically replace the markdown
file → mark applied + entity_heads + idempotent response in ops.db →
index_entity in index.db (single txn, from PR-21). Crash at any boundary
heals at startup from the pending op's before/after revisions. The periodic
rescan records external-change ops before advancing heads. One
`threading.Lock` is the single-writer lock.

**Tech Stack:** stdlib sqlite3/threading/json/hashlib; existing WP-A/B
modules; no new dependencies.

## Global Constraints

- **≤200 total changed lines per PR** (insertions+deletions vs base,
  `git diff --shortstat <base> -- ':!uv.lock' ':!*.md'`). Tests in same PR;
  TDD (RED→GREEN evidence in report).
- `ops.db` is durable: never derived, never touched by index rebuild. Pre-1.0
  `schema_version` gate: on mismatch wipe + recreate LOUDLY (logger.warning
  naming the versions).
- Every write that can lose content requires the current revision (replace,
  patch, link, forget → `RevisionMismatchError` on mismatch, nothing
  written). Create and append are exempt.
- Revisions: `compute_revision` over the rendered entity text (LF-normalized
  SHA-256) — the same value everywhere (file, heads, index, API ETag later).
- The write path NEVER resets provenance to default on an existing entity
  (WP-A entity contract); service-written new entities set
  `provenance.writer = actor`.
- Slug taken-set semantics (fixes the WP-B open item): on create, `taken` =
  all existing filename stems in the target category folder (from disk) ∪
  all slugs in the index (cross-category, since `entities.slug` is UNIQUE).
  For dated categories the taken check uses the full dated stem
  (`YYYY-MM-DD-slug`) against folder stems ∪ the bare slug against index
  slugs. Wait—index slugs for dated categories are date-stripped stems
  (WP-B T11), so the bare-slug check covers both. Simplify: `taken` = index
  slugs ∪ target-folder stems (date-stripped for dated). Collision →
  `unique_slug` id-suffix.
- Blocks/FTS invariant (from WP-B): any code path adding blocks maintains
  blocks_fts insert-only; never FTS-'delete' a never-indexed rowid.
- mem never runs git. Folders starting with `_`/`.` never scanned for
  entities, but declared artifacts there are readable/indexable.
- Edit-patch error strings reuse Anthropic's canonical wording — implementer
  MUST read `docs/research/2026-07-21-llm-agent-file-editing.md` and copy
  the exact strings (tests assert them verbatim).
- Idempotency: scoped to (caller scope, operation, key); identical retry
  replays the stored response without new ops/events; different request
  hash → `IdempotencyConflictError`; in-progress → completed or reconciled
  before retry.
- Conventional commits; never switch branches, never push.

---

### Task 22: ops.db schema + version gate

**Branch:** `pr-22-ops-db` (base: `pr-21-index-atomicity`) — model: sonnet

**Files:** Create `src/mem/ops_db.py`, `tests/test_ops_db.py`.

**Interfaces:**

```python
OPS_SCHEMA_VERSION = 1
def open_ops(path: Path | str) -> sqlite3.Connection
# mem.db.connect; version gate: meta.schema_version mismatch → logger.warning
# ("ops.db schema version %s != %s; wiping (pre-1.0 policy)"), drop all known
# tables, recreate, set version. ":memory:" allowed.
def record_op(conn, actor, op, entity_id=None, before_revision=None,
              after_revision=None, detail=None) -> int   # state='pending', returns op id
def mark_op(conn, op_id, state: Literal["applied","failed"]) -> None
def pending_ops(conn) -> list[sqlite3.Row]
def get_head(conn, entity_id) -> sqlite3.Row | None
def set_head(conn, entity_id, path, revision) -> None
def delete_head(conn, entity_id) -> None
def log_search(conn, query: str, detail: dict) -> None
def log_event(conn, name: str, payload: dict, handler=None, outcome=None) -> int
```

**Schema (exact):** `meta(key,value)`; `entity_heads(entity_id PK, path,
revision, updated_at)`; `oplog(id INTEGER PK, ts, actor, op, entity_id,
before_revision, after_revision, detail JSON DEFAULT '{}', state CHECK
pending/applied/failed)`; `events(id PK, ts, name, payload JSON, handler,
outcome)`; `jobs(id PK, ts, type, payload JSON, status CHECK
queued/running/done/failed, attempts INT DEFAULT 0, run_after)`;
`idempotency(scope, op, key, request_hash, state, status INT, response,
ts, PRIMARY KEY(scope,op,key))`; `search_log(id PK, ts, query, detail)`.
All timestamps ISO-Z via `entity.format_ts`. Helpers commit (ops.db is not
part of the index txn).

- [ ] Tests: version gate wipes loudly (caplog asserts the warning + old
  rows gone); record→pending→mark applied; heads CRUD; search/event logs
  insert; jobs/idempotency tables exist (schema smoke via sqlite_master).
- [ ] RED → implement → GREEN → commit `feat: durable ops.db with pre-1.0 schema gate`.

---

### Task 23: MemService skeleton + save (create)

**Branch:** `pr-23-service-create` (base: `pr-22-ops-db`) — model: opus

**Files:** Create `src/mem/service.py`, `tests/test_service_create.py`.

**Interfaces:**

```python
class SaveResult(BaseModel):
    id: str; slug: str; revision: str; path: str; created: bool
class MemService:
    def __init__(self, vault_root: Path, embedder: Embedder | None | str = "auto")
    # "auto": get_embedder(config.search.embedder); MemError (e.g. mem[embed]
    # not installed) → logger.warning + None (keyword-only). Explicit None/instance honored.
    # Opens Vault, index (vault/.mem/index.db), ops (vault/.mem/ops.db);
    # self._lock = threading.Lock() single-writer; self.dated_categories from registry.
    def close(self) -> None
    def save(self, *, category: str | None = None, title: str | None = None,
             body: str = "", project: str | None = None, tags: Sequence[str] = (),
             links: Sequence[tuple[str, str]] = (),  # (target_ref, reltype)
             status: str | None = None, actor: str = "user") -> SaveResult
    # Task 23 implements CREATE only (no id/if_revision/append params yet).
```

**Create behavior (all under the lock):** registry.get(category) (error
did-you-mean); title required (`MemError("title is required to create")`);
status validated against the category's status trait (status on a
trait-less category → error; invalid value → error naming allowed values);
links: each target_ref resolved via index `get_entity` (id then slug),
unresolved → `NotFoundError`; id = new_id(); slug per Global Constraints
taken-set; path = vault.path_for(spec, slug, created_ts); Entity(created =
updated = now UTC, provenance.writer = actor, relations from links);
render via apply_entity_to_document(entity, None) + render_document.
Sequence: record_op(pending, op='entity.create', after_revision=rev) →
vault.atomic_write → mark applied + set_head → index_entity (single txn) →
SaveResult(created=True).

- [ ] Tests: created file exists with exact frontmatter (golden-ish: parse
  it back, fields match; provenance.writer honors actor="agent:claude");
  revision in result == compute_revision(file text) == heads row == index
  row; unknown category error message exact (did-you-mean); status
  validation both ways; link by slug resolves to id in frontmatter, unknown
  link target errors and writes NOTHING (no file, no head, no index row, op
  absent or failed); slug collision (existing same-title entity) gets id
  suffix; dated category filename has date prefix.
- [ ] RED → implement → GREEN → commit `feat: MemService with op-logged create path`.

---

### Task 24: save replace + append

**Branch:** `pr-24-service-replace` (base: `pr-23-service-create`) — model: opus

**Files:** Modify `src/mem/service.py`; create `tests/test_service_replace.py`.

**Interfaces:** `save(..., id: str | None = None, if_revision: str | None =
None, append: bool = False)` — full upsert semantics:

- `id` given (id or slug; resolve via index): **replace** requires
  `if_revision` (`MemError("--if-revision is required to replace")`);
  mismatch vs current file revision → `RevisionMismatchError`, nothing
  written. Body replaced; title/project/tags/status replaced only when the
  caller passed them (None/() = keep — distinguish "not passed" via
  sentinel `_UNSET`); category change rejected (`MemError`); `updated` =
  now; `created`/`provenance` preserved (never reset provenance); slug and
  path unchanged (renames are out of scope for v1 service writes).
- `append=True` (requires `id`, no revision needed): body = old_body
  (rstrip("\n") + "\n" + appended if old nonempty else appended); metadata
  untouched except `updated`. Cannot combine with `if_revision`-requiring
  changes (append + title/... → MemError).
- Sequence per create but op='entity.replace'/'entity.append',
  before_revision = current, after_revision = new.
- Unknown id → NotFoundError.

- [ ] Tests: replace happy path (result revision matches file; index/head
  advanced; unknown fields + comments in the file SURVIVE — assert the
  zotero-style extra block is byte-identical after a body replace); stale
  if_revision → RevisionMismatchError AND file untouched (bytes equal
  before/after) AND no applied op AND head/index unchanged; missing
  if_revision error; append without revision works twice (blind capture),
  exact body concatenation; append on missing id → NotFoundError; metadata
  partial update (title changed, tags kept); category change rejected;
  provenance preserved through replace by a different actor.
- [ ] RED → implement → GREEN → commit `feat: conditional replace and blind append`.

---

### Task 25: reconciliation

**Branch:** `pr-25-reconcile` (base: `pr-24-service-replace`) — model: opus

**Files:** Modify `src/mem/service.py`; create `src/mem/reconcile.py`,
`tests/test_reconcile.py`.

**Interfaces:**

```python
# mem/reconcile.py
class ReconcileReport(BaseModel):
    completed: list[int] = []; failed: list[int] = []; external: list[str] = []
def heal_pending(vault, index_conn, ops_conn) -> ReconcileReport
# For each pending op: read the file at head/detail path.
#  - file revision == after_revision → the write landed: mark applied,
#    set_head, index_entity. (crash was after file replace)
#  - file revision == before_revision (or file absent and op=create) → the
#    write never landed: mark failed. (crash was before file replace)
#  - anything else (external edit raced) → mark failed + record external op.
def absorb_external(vault, index_conn, ops_conn, sync_report) -> list[str]
# For each added/updated/removed path from sync_vault: compare index/file
# revision vs entity_heads; where they differ, record_op(actor='external',
# op='entity.external-change', before=head.revision, after=file revision or
# None for delete, state='applied') and advance/delete the head.
# MemService.__init__ runs heal_pending; MemService.sync(rebuild=False)
# runs sync_vault then absorb_external and returns both reports.
```

- [ ] Tests (crash boundaries simulated by hand-crafting ops/files):
  pending op + file already at after_revision → completed, indexed, head
  advanced; pending + file at before_revision → failed, file untouched;
  pending create + absent file → failed; external edit (file changed on
  disk, no service write) → sync records external-change op with correct
  before/after and advances head; external delete → head removed + op
  recorded; service restart (new MemService on same vault) auto-heals.
- [ ] RED → implement → GREEN → commit `feat: crash healing and external-change reconciliation`.

---

### Task 26: str_replace edit

**Branch:** `pr-26-edit` (base: `pr-25-reconcile`) — model: opus

**Files:** Create `src/mem/editing.py`; modify `src/mem/service.py`,
`src/mem/errors.py` (add `EditMatchError`); create `tests/test_edit.py`.

**Interfaces:**

```python
# mem/editing.py
def apply_patch(body: str, old_string: str, new_string: str) -> str
# Matching on LF-normalized text (normalize both body and old_string).
# 0 matches or >1 matches → EditMatchError with Anthropic's CANONICAL
# wording — read docs/research/2026-07-21-llm-agent-file-editing.md and copy
# the exact strings, including the multiple-match variant listing the
# colliding line numbers. Exactly 1 → replaced body returned.
# MemService.edit(id_or_slug, old_string, new_string, *, if_revision, actor="user") -> SaveResult
# requires if_revision (same rules as replace); op='entity.edit'; only the
# body is patched (frontmatter untouched — old_string matching against body only).
```

- [ ] Tests: unique match applies (file/index/head advanced, frontmatter
  bytes untouched); zero-match error string EXACT; multi-match error string
  EXACT incl. line numbers; CRLF old_string vs LF body matches (normalized);
  stale revision → RevisionMismatchError before any matching; patch that
  makes old_string ambiguous... (skip); empty old_string rejected.
- [ ] RED → implement → GREEN → commit `feat: unique-match str_replace editing with canonical errors`.

---

### Task 27: idempotency

**Branch:** `pr-27-idempotency` (base: `pr-26-edit`) — model: opus

**Files:** Create `src/mem/idempotency.py`; modify `src/mem/service.py`
(`idempotency_key: str | None = None` + `scope: str = "local"` params on
save/edit/link/forget), `src/mem/errors.py` (`IdempotencyConflictError`);
create `tests/test_idempotency.py`.

**Interfaces:**

```python
def request_hash(op: str, request: dict) -> str  # sha256 of canonical JSON (sorted keys)
def run_idempotent(ops_conn, scope, op, key, request: dict, fn: Callable[[], BaseModel]) -> tuple[BaseModel, bool]
# key None → (fn(), False). Completed row + same hash → (stored response
# revalidated into the result model, True) — no fn() call. Same key,
# different hash → IdempotencyConflictError. In-progress row (state
# 'in-progress'): a crashed prior attempt — re-execute fn() and overwrite
# (single-process v1; the single-writer lock serializes live requests).
# Flow: INSERT (scope,op,key,hash,'in-progress') → fn() → UPDATE state
# 'completed' + response JSON. fn() raising → DELETE the in-progress row
# (a failed op is not a recorded response), re-raise.
```

- [ ] Tests: first call executes + records; identical retry returns equal
  result WITHOUT executing (fn call-count spy; also: no duplicate oplog
  rows — retry of save creates no second applied op); different body same
  key → IdempotencyConflictError; failed fn leaves no completed row and
  retry re-executes; key=None bypasses; scope isolation (same key different
  scope both execute).
- [ ] RED → implement → GREEN → commit `feat: idempotent mutation replay`.

---

### Task 28: link + forget

**Branch:** `pr-28-link-forget` (base: `pr-27-idempotency`) — model: sonnet

**Files:** Modify `src/mem/service.py`; create `tests/test_link_forget.py`.

**Interfaces:**

```python
# MemService.link(source, target, *, reltype="relates-to", remove=False,
#                 if_revision, actor="user", idempotency_key=None, scope="local") -> SaveResult
# Resolve source and target (id or slug; NotFoundError). if_revision guards
# the SOURCE file. Adds (or with remove=True deletes) the typed relation in
# the source entity's frontmatter relations list (target stored as immutable
# id). Duplicate add → no-op success (idempotent by content); remove of
# absent relation → NotFoundError. op='entity.link'/'entity.unlink'.
# MemService.forget(id_or_slug, *, if_revision, actor="user",
#                   idempotency_key=None, scope="local") -> dict
# Revision-guarded hard delete: op pending → file unlink → applied +
# delete_head + index delete_entity (relations cleanup rides WP-B T13).
# Returns {"id":..., "slug":..., "deleted": True}.
```

- [ ] Tests: link by slug writes id into frontmatter (file parsed back);
  traversal sees the new edge after link (index updated); duplicate link
  no-op (file bytes unchanged, still one relation); unlink removes; unlink
  absent → NotFoundError; stale if_revision on link/forget → nothing
  changes; forget removes file + head + index row and incoming relations
  become unresolved; forgotten slug then resolvable for a new create.
- [ ] RED → implement → GREEN → commit `feat: revision-guarded link and forget verbs`.

---

### Task 29: artifacts

**Branch:** `pr-29-artifacts` (base: `pr-28-link-forget`) — model: opus

**Files:** Create `src/mem/artifacts.py`; modify `src/mem/index_db.py`
(artifacts table + wipe list), `src/mem/sync.py` (index declared artifacts
in index_entity); create `tests/test_artifacts.py`.

**Schema:** `artifacts(entity_id, artifact_id, role, path, media_type,
revision, blocks_path, blocks_revision, UNIQUE(entity_id, artifact_id))`
(+ delete_entity cleanup).

**Interfaces:**

```python
def validate_artifact_path(vault_root: Path, path: str) -> Path
# vault-relative, resolved inside the vault (reject absolute, .., symlink
# escape via resolve()); MemError on violation. `_`/`.` folders ALLOWED here.
def index_artifacts(vault, conn, entity: Entity, row: EntityRow) -> None
# For each declared artifact: validate path; file exists → revision =
# sha256 of bytes (raw, no LF normalization — artifacts are bytes);
# blocks sidecar declared → its revision too; missing file → row with
# revision '' (declared-but-absent is visible, not fatal). Called inside
# index_entity's txn.
# MemService.read_artifact(id_or_slug, artifact_id) -> ArtifactContent
#   (path, media_type, revision, text) — NotFoundError for undeclared id
#   or missing file.
```

- [ ] Tests: declared artifact in `_fulltext/` indexed with correct sha256;
  path escape attempts (absolute, ../, symlink out) rejected; changed
  artifact bytes → new revision on resync; missing artifact file → empty
  revision row + entity still indexed; read_artifact returns content +
  revision; undeclared → NotFoundError; artifacts row removed with entity.
- [ ] RED → implement → GREEN → commit `feat: declared artifacts with content-hash revisions`.

---

### Task 30: mem.blocks.v1 sidecar ingest + block reads

**Branch:** `pr-30-blocks-v1` (base: `pr-29-artifacts`) — model: opus

**Files:** Create `src/mem/blocks_v1.py`; modify `src/mem/sync.py` (ingest
sidecars in index_entity), `src/mem/service.py` (read_block); create
`tests/test_blocks_v1.py`.

**Interfaces:**

```python
def parse_blocks_v1(text: str) -> list[Block]
# JSONL, one record per line: {"id": str, "text": str, "parent_id"?: str,
# "section_path"?: [str], "page"?: int, "start"?: int, "end"?: int}.
# Malformed line → MemError naming the line number. section_path list
# joins with " > " into Block.section_path.
def ingest_sidecar_blocks(conn, row: EntityRow, artifact) -> None
# Replace blocks WHERE entity_id AND artifact_id=<artifact.id>: FTS-clear
# old rows first (insert-only invariant!), insert new with
# artifact_revision = artifacts.revision, blocks_revision = sidecar file
# sha256, context = context_header(title, category, artifact.role,
# section_path); then FTS-insert (and vectors when embedder present —
# rides the existing sync embed pass since it selects blocks LEFT JOIN
# vectors).
# MemService.read_block(id_or_slug, artifact_id, block_id, context: int = 0) -> BlockRead
# (block text + locator + `context` sibling blocks each side by ordinal).
# verify_locator(conn, locator: Locator) -> bool  # revisions still current
```

- [ ] Tests: sidecar ingest → blocks searchable via search() with locators
  carrying the sidecar+artifact revisions; body edit does NOT disturb
  sidecar blocks (different artifact_id); sidecar change → new
  blocks_revision, old locator verify_locator False, new True; read_block
  context=1 returns ordinal neighbors; malformed JSONL line errors with
  line number; FTS integrity-check passes after two ingest cycles
  (regression for the insert-only invariant).
- [ ] RED → implement → GREEN → commit `feat: mem.blocks.v1 sidecar ingest with verifiable locators`.

---

### Task 31: service read/list/search + search log

**Branch:** `pr-31-service-read` (base: `pr-30-blocks-v1`) — model: sonnet

**Files:** Modify `src/mem/service.py`; create `tests/test_service_read.py`.

**Interfaces:**

```python
class ReadResult(BaseModel):
    id: str; slug: str; category: str; title: str; revision: str
    project: str | None; tags: list[str]; status: str | None
    created: str; updated: str; body: str
    frontmatter: dict; links: list[Edge] | None = None
# MemService.read(id_or_slug, *, with_links=False, direction="both",
#                 rel=None, depth=1) -> ReadResult   # traversal via WP-B
# MemService.list(category=None, project=None, all_projects=False, tags=(),
#                 status=None, since=None, limit=50) -> list[EntityRow]
#   (SQL over entities; project semantics same as search filters; bare
#   list = recent all, ordered updated desc)
# MemService.search(query, filters: SearchFilters | None = None, limit=20)
#   -> list[SearchResult]  # wires embedder, dated_categories, and
#   log_fn=lambda d: log_search(ops, query, d) — every search recorded.
# MemService.status() -> dict  # vault root, counts (entities, blocks,
#   vectors), embedder model or None, pending ops count
```

- [ ] Tests: read returns revision matching file + full frontmatter incl.
  unknown fields; with_links returns edges; unknown id NotFoundError; list
  filters (category, project default incl. NULL, status, limit, order);
  search writes a search_log row (query + legs + returned ids in detail);
  search with no embedder still works; status counts sane.
- [ ] RED → implement → GREEN → commit `feat: service read/list/search with search logging`.

---

## Self-review notes (applied)

- Spec coverage: §6 verbs (save/edit/link/forget T23–28, read/list/search
  T31), §6 editing model + canonical errors (T26), §6 idempotency (T27),
  §7 ops.db + write path + reconciliation (T22, T25), §4 artifacts +
  locators (T29–30), search_log (T31). Events/jobs TABLES ship in T22;
  their runtime (emit/worker) is WP-F per roadmap.
- WP-B carried items resolved here: taken-set slug semantics (T23),
  provenance guard (T24), FTS insert-only invariant on sidecar ingest
  (T30), search_log wiring (T31).
- Type consistency: SaveResult shared by save/edit/link; Locator/Edge
  reused from WP-B by exact name; heads keyed by entity_id with the same
  revision string everywhere.
