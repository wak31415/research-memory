# mem v1 — WP-B Derived Index & Search Implementation Plan (PRs 10–18)

> **For agentic workers:** REQUIRED SUB-SKILL: Use
> superpowers:subagent-driven-development. Steps use checkbox syntax.
> Task numbers continue from WP-A (which ended at Task/PR 9).

**Goal:** Build `index.db` — the derived, always-rebuildable search index —
and hybrid search: entity cache, sync/scan, relations + traversal, block
splitting, FTS5, embedders, sqlite-vec, RRF fusion, filters.

**Architecture:** `index.db` never holds truth: `rm index.db && sync
--rebuild` fully reconstructs it from vault files. One growing seam:
`index_entity(...)` (Task 11) is extended by blocks (14), FTS (15), and
vectors (17). Search legs (FTS BM25, vector KNN) fuse via reciprocal rank
fusion with recency decay for dated categories (16–18).

**Tech Stack:** plain sqlite3 (WAL, no ORM), FTS5, sqlite-vec, httpx
(openai embedder), sentence-transformers only behind `mem[embed]`.

## Global Constraints

- **≤200 counted lines changed per PR** (insertions+deletions vs base;
  `git diff --shortstat <base> -- ':!uv.lock' ':!*.md'`). Tests in same PR;
  TDD (RED→GREEN evidence in report).
- `index.db` fully reconstructible from vault files; auto-recreated on
  index schema-version mismatch (it is derived; never precious).
- No ORM; raw SQL through `mem.db.connect` helpers only. WAL mode.
- Embedding model version stamped per vector row; switching models =
  re-embed, never re-architect; no embedder configured → keyword-only
  search (vector leg silently skipped).
- Search results always carry complete evidence locators
  `(entity_id, artifact_id, artifact_revision, blocks_revision, block_id)`;
  body blocks use reserved artifact id `body` with the entity revision for
  both revision fields.
- RRF is rank-based (BM25 and cosine scores are not comparable):
  `score = Σ_legs 1/(60 + rank)` (rank starts at 1).
- Recency decay applies only to categories with the `dated` trait:
  `final = rrf * (0.7 + 0.3 * exp(-age_days / 90))`, age from `created`.
- Relation traversal: recursive CTE, cycle suppression, depth cap from
  config `relations.max_traversal_depth` (default 5), directional
  (in/out/both), optional type filter; results carry direction, depth, path.
- Body wikilinks `[[...]]` become untyped `references` relations
  (origin `body`); frontmatter relations keep their declared type
  (origin `frontmatter`). Unresolved targets are kept with `resolved=0`
  and re-resolved on later syncs.
- WP-A interfaces are consumed by exact name (see roadmap §WP-A exports).
- Conventional commits; never switch branches, never push (controller owns
  branch/PR mechanics).

---

### Task 10: sqlite helpers + entities table

**Branch:** `pr-10-db-entities` (base: `pr-09-entity-reconcile`) — model: sonnet

**Files:**
- Create: `src/mem/db.py`, `src/mem/index_db.py`, `tests/test_index_db.py`,
  `tests/conftest.py`

**Interfaces:**

```python
# mem/db.py
def connect(path: Path | str) -> sqlite3.Connection
# row_factory=sqlite3.Row; PRAGMA journal_mode=WAL, foreign_keys=ON,
# busy_timeout=5000, synchronous=NORMAL. ":memory:" allowed for tests.

# mem/index_db.py
INDEX_SCHEMA_VERSION = 1
def open_index(path: Path | str) -> sqlite3.Connection
# connect(); if meta.schema_version != INDEX_SCHEMA_VERSION → drop all
# known tables, recreate (index is derived), store version in meta.
class EntityRow(BaseModel):
    id: str; category: str; slug: str; path: str; title: str
    project: str | None = None; status: str | None = None
    tags: list[str] = []
    created: str; updated: str          # "...Z" strings (entity.format_ts)
    frontmatter: dict[str, Any] = {}    # full plain frontmatter
    revision: str; mtime: float
def upsert_entity(conn, row: EntityRow) -> None
def get_entity(conn, id_or_slug: str) -> EntityRow | None   # id first, then slug
def delete_entity(conn, entity_id: str) -> None
def all_entities(conn) -> list[EntityRow]                    # ordered by updated desc
```

**Schema (exact):**

```sql
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS entities (
  id TEXT PRIMARY KEY, category TEXT NOT NULL, slug TEXT NOT NULL UNIQUE,
  path TEXT NOT NULL, title TEXT NOT NULL, project TEXT, status TEXT,
  tags TEXT NOT NULL DEFAULT '[]',      -- JSON array
  created TEXT NOT NULL, updated TEXT NOT NULL,
  frontmatter TEXT NOT NULL,            -- JSON object
  revision TEXT NOT NULL, mtime REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_entities_category ON entities(category);
CREATE INDEX IF NOT EXISTS idx_entities_project ON entities(project);
```

`tests/conftest.py`: shared fixtures — `vault(tmp_path)` (Vault.init'd) and
`index_conn()` (open_index(":memory:")).

- [ ] **Step 1: failing tests** — connect pragmas (WAL, Row factory);
  upsert→get by id and by slug round-trips every field incl. tags/frontmatter
  JSON; get unknown → None; delete; all_entities ordering; schema-version
  mismatch wipes (set meta to "0", reopen via `open_index`, entities gone,
  version now "1").
- [ ] **Step 2: RED.** — **Step 3: implement.** — **Step 4: GREEN (whole
  suite).** — **Step 5: commit** `feat: index.db entities table with sqlite helpers`

---

### Task 11: sync — vault scan into the index

**Branch:** `pr-11-sync-scan` (base: `pr-10-db-entities`) — model: opus

**Files:**
- Create: `src/mem/sync.py`, `tests/test_sync.py`

**Interfaces:**

```python
class SyncReport(BaseModel):
    added: list[str] = []; updated: list[str] = []; removed: list[str] = []
    unmanaged: list[str] = []           # vault-relative paths of md files w/o valid id frontmatter
    errors: list[str] = []              # "path: message"
def sync_vault(vault: Vault, conn, rebuild: bool = False) -> SyncReport
def index_entity(vault: Vault, conn, path: Path, text: str, doc, entity) -> EntityRow
# the single indexing seam later tasks extend (blocks/FTS/vectors);
# computes revision = compute_revision(text), upserts EntityRow
```

**Behavior:**
- Walk `vault.entity_paths()`. Parse each file; `FrontmatterError` or missing
  `id` key → unmanaged; parse/validation errors on an id-bearing file →
  errors (skip file, keep indexing).
- Change detection: skip re-index when stored `mtime` equals the file's AND
  `revision` equals `compute_revision(text)` — read cheap, hash to be exact
  (mtime alone is a hint, not truth). `rebuild=True` wipes all index tables
  (reuse the open_index wipe helper) and re-indexes everything (all files
  report as added).
- Rename detection: same id at a new path → update `path`, count as updated.
- Vanished path (id in DB, file gone) → delete row, count as removed (by id).
- Duplicate id in two files: first by sorted path wins; other → errors.
- Slug: derived from filename stem (strip `YYYY-MM-DD-` date prefix for
  dated categories) — the filename IS the human handle.
- After the walk, re-resolve pending relation targets — Task 12 adds this;
  here leave a no-op hook `_post_scan(conn)`.

- [ ] **Step 1: failing tests** — fresh vault indexes N entities (added);
  unchanged second sync → all-empty report; body edit → updated (revision
  changes); rename same id → path updated; delete file → removed; plain md
  without frontmatter → unmanaged (and NOT in entities); md with frontmatter
  but no id → unmanaged; duplicate id → errors + first-by-path wins;
  `rebuild=True` after manual row corruption restores truth from files.
- [ ] **Step 2: RED.** — **Step 3: implement.** — **Step 4: GREEN.** —
  **Step 5: commit** `feat: vault scan sync into derived index`

---

### Task 12: relations extraction + resolution

**Branch:** `pr-12-relations` (base: `pr-11-sync-scan`) — model: sonnet

**Files:**
- Create: `src/mem/relations.py`, `tests/test_relations.py`
- Modify: `src/mem/index_db.py` (add table to schema + wipe list),
  `src/mem/sync.py` (extract in `index_entity`; `_post_scan` → `resolve_pending`)

**Schema (exact):**

```sql
CREATE TABLE IF NOT EXISTS relations (
  source TEXT NOT NULL,            -- entity id
  target TEXT,                     -- resolved entity id, NULL if unresolved
  target_ref TEXT NOT NULL,        -- as written (id or slug)
  type TEXT NOT NULL,
  origin TEXT NOT NULL CHECK(origin IN ('frontmatter','body')),
  UNIQUE(source, target_ref, type, origin)
);
CREATE INDEX IF NOT EXISTS idx_relations_source ON relations(source);
CREATE INDEX IF NOT EXISTS idx_relations_target ON relations(target);
```

**Interfaces:**

```python
WIKILINK_RE  # matches [[target]] and [[target|label]]; target group 1
def extract_wikilinks(body: str) -> list[str]   # ordered, deduped
def replace_relations(conn, source_id: str, entity: Entity, body: str) -> None
# delete all rows for source; insert frontmatter relations (declared type,
# origin 'frontmatter') + body wikilinks (type 'references', origin 'body');
# resolve each target_ref against entities (by id, then slug):
# hit → target=id; miss → target NULL
def resolve_pending(conn) -> int    # re-resolve rows WHERE target IS NULL; returns fixed count
def relations_of(conn, entity_id: str, direction: str = "out") -> list[sqlite3.Row]
```

**Behavior:** wired into `index_entity` (extraction is part of indexing a
file) and `sync_vault` (call `resolve_pending` after the walk, so an entity
created later fixes dangling refs). Self-links and `[[..|label]]` labels
handled; a wikilink matching the entity's own id/slug is kept (graph may
have self-edges; traversal suppresses cycles).

- [ ] **Step 1: failing tests** — frontmatter relation with id target
  resolves; with slug target resolves to id; unknown target stays
  unresolved (target NULL, target_ref kept); wikilinks (plain + labeled)
  become `references`/`body` rows; re-index replaces rows (no dupes);
  entity created in a later sync resolves previously-dangling ref
  (resolve_pending); relations wiped with schema wipe.
- [ ] **Step 2: RED.** — **Step 3: implement.** — **Step 4: GREEN.** —
  **Step 5: commit** `feat: relation extraction with slug resolution`

---

### Task 13: relation traversal

**Branch:** `pr-13-traversal` (base: `pr-12-relations`) — model: opus

**Files:**
- Create: `src/mem/traversal.py`, `tests/test_traversal.py`

**Interfaces:**

```python
class Edge(BaseModel):
    source: str; target: str; type: str
    direction: Literal["out", "in"]     # relative to the start entity
    depth: int                          # 1 = adjacent
    path: list[str]                     # entity ids from start to far node, inclusive
def traverse(conn, start_id: str, direction: Literal["in","out","both"] = "both",
             rel_types: list[str] | None = None, max_depth: int = 5) -> list[Edge]
```

**Behavior:** single recursive CTE over resolved relations only
(`target IS NOT NULL`). Cycle suppression: track the visited path as a
`/`-delimited string; skip a step whose next node is already in the path.
`both` unions in+out at every hop. Type filter applies at every hop.
Deterministic order: by depth, then path. Edges deduped (same edge
reachable via two paths → shortest path wins).

- [ ] **Step 1: failing tests** — build a small fixture graph via
  `replace_relations` (A addresses B, B tests C, C relates-to A cycle,
  D references A): outgoing depth 1; incoming depth 1; both; depth cap
  (max_depth=1 vs 3); type filter; cycle terminates and A not revisited;
  path correctness for a depth-2 edge; unresolved edges never traversed.
- [ ] **Step 2: RED.** — **Step 3: implement.** — **Step 4: GREEN.** —
  **Step 5: commit** `feat: bounded recursive relation traversal`

---

### Task 14: body block splitting

**Branch:** `pr-14-blocks` (base: `pr-13-traversal`) — model: opus

**Files:**
- Create: `src/mem/blocks.py`, `tests/test_blocks.py`
- Modify: `src/mem/index_db.py` (blocks table), `src/mem/sync.py`
  (index_entity replaces the entity's body blocks)

**Schema (exact):**

```sql
CREATE TABLE IF NOT EXISTS blocks (
  rowid INTEGER PRIMARY KEY,
  entity_id TEXT NOT NULL, artifact_id TEXT NOT NULL,
  artifact_revision TEXT NOT NULL, blocks_revision TEXT NOT NULL,
  block_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
  text TEXT NOT NULL, context TEXT NOT NULL,
  section_path TEXT, page INTEGER,
  UNIQUE(entity_id, artifact_id, block_id)
);
```

**Interfaces:**

```python
class Block(BaseModel):
    block_id: str; ordinal: int; text: str
    section_path: str | None = None     # "H1 > H2" joined
    page: int | None = None
def split_body(body: str) -> list[Block]
# Split on markdown headings (#..######). Within a section, pack paragraphs
# into blocks targeting ~2400 chars, hard max 3200 (≈600–800 tokens at
# 4 chars/token); a single oversized paragraph splits at line boundaries.
# block_id = f"{slugify(last heading or 'body')}-{n}" with n the 0-based
# ordinal within that section (deterministic; stable while content ordering
# is stable). Empty body → [].
def context_header(title: str, category: str, artifact_role: str, section_path: str | None) -> str
# f"{title} · {category} · {artifact_role}" + (f" · {section_path}" if set)
def replace_body_blocks(conn, row: EntityRow, body: str) -> None
# delete blocks WHERE entity_id AND artifact_id='body'; insert split_body
# blocks with artifact_id='body', both revisions = row.revision,
# context = context_header(row.title, row.category, 'body', section_path)
```

- [ ] **Step 1: failing tests** — heading split with section paths; long
  section packs multiple blocks under 3200 chars each; oversized single
  paragraph split; deterministic ids across two runs; ids stable per
  section (`intro-0`, `intro-1`, `results-0`); context header format
  exact; empty body; sync round-trip: body edit replaces blocks and stamps
  the new revision on both revision fields; block rows wiped with entity
  delete (extend sync delete path).
- [ ] **Step 2: RED.** — **Step 3: implement.** — **Step 4: GREEN.** —
  **Step 5: commit** `feat: heading-based body block splitting into index`

---

### Task 15: FTS5 keyword leg

**Branch:** `pr-15-fts` (base: `pr-14-blocks`) — model: sonnet

**Files:**
- Create: `src/mem/fts.py`, `tests/test_fts.py`
- Modify: `src/mem/index_db.py` (fts table), `src/mem/blocks.py` or sync
  wiring so block replacement maintains FTS rows in the same transaction

**Schema (exact):**

```sql
CREATE VIRTUAL TABLE IF NOT EXISTS blocks_fts USING fts5(
  text, context, content='blocks', content_rowid='rowid'
);
```

**Interfaces:**

```python
class KeywordHit(BaseModel):
    block_rowid: int; entity_id: str; block_id: str; artifact_id: str
    rank: int          # 1-based
    snippet: str
def fts_replace(conn, entity_id: str, artifact_id: str) -> None
# rebuild fts rows for that entity/artifact's blocks (delete via
# 'delete' special insert or rowid delete + insert)
def search_keyword(conn, query: str, limit: int = 50) -> list[KeywordHit]
# MATCH with unicode61; ORDER BY bm25(blocks_fts); snippet(blocks_fts, 0, '**', '**', '…', 12)
# user query sanitized: wrap each term in double quotes to defuse FTS syntax
```

- [ ] **Step 1: failing tests** — indexed corpus of 3 entities; exact-term
  hit ranks the right block first; context column matches too (title term
  finds body block); phrase-ish multi-word query works; FTS-syntax
  metacharacters in query (`"nan (loss) AND -lr:"`) do not raise; block
  replacement keeps FTS in step (edit body → old text no longer matches,
  new does); rebuild path (wipe + resync) restores matches.
- [ ] **Step 2: RED.** — **Step 3: implement.** — **Step 4: GREEN.** —
  **Step 5: commit** `feat: FTS5 keyword search leg with snippets`

---

### Task 16: embedder interface + providers

**Branch:** `pr-16-embedder` (base: `pr-15-fts`) — model: sonnet

**Files:**
- Create: `src/mem/embed/__init__.py`, `src/mem/embed/fake.py`,
  `src/mem/embed/openai.py`, `src/mem/embed/local.py`, `tests/test_embed.py`
- Modify: `pyproject.toml` ONLY IF httpx not yet a dependency (add
  `httpx>=0.27`; sentence-transformers goes under
  `[project.optional-dependencies] embed`)

**Interfaces:**

```python
# mem/embed/__init__.py
class Embedder(Protocol):
    model_id: str
    dims: int
    def embed(self, texts: list[str]) -> list[list[float]]: ...
def register_embedder(prefix: str, factory: Callable[[str], Embedder]) -> None
def get_embedder(spec: str) -> Embedder | None
# "" → None. "local:X" / "openai:X" / any registered prefix → factory(spec).
# Unknown prefix → MemError naming known prefixes.

# mem/embed/fake.py (shipped: used by tests and later the plugin harness)
class FakeEmbedder:  # model_id="fake:test", dims=8
    # deterministic: seed sha256(text) → 8 floats in [-1,1]; similar ONLY on equal text
# registered under prefix "fake"

# mem/embed/openai.py
class OpenAIEmbedder:  # spec "openai:<model>"; httpx POST {base}/embeddings
    # base: MEM_OPENAI_BASE_URL env or https://api.openai.com/v1
    # key: OPENAI_API_KEY env; missing key → MemError at construction
# mem/embed/local.py
class LocalEmbedder:   # spec "local:<model>"; lazy sentence_transformers import;
    # ImportError → MemError('install mem[embed]')
```

- [ ] **Step 1: failing tests** — get_embedder("") is None; fake embedder
  deterministic (same text → same vector; different → different), dims 8;
  unknown prefix raises with known prefixes named; register_embedder
  custom prefix works; openai: respx-free unit test via monkeypatched
  httpx.Client.post asserting URL/payload/auth header and parsing the
  response shape; missing OPENAI_API_KEY raises MemError; local: without
  sentence-transformers installed raises MemError mentioning `mem[embed]`
  (monkeypatch import to force ImportError if the lib is present).
- [ ] **Step 2: RED.** — **Step 3: implement.** — **Step 4: GREEN.** —
  **Step 5: commit** `feat: embedder interface with local/openai/fake providers`

---

### Task 17: vectors + hybrid fusion

**Branch:** `pr-17-vectors-rrf` (base: `pr-16-embedder`) — model: opus

**Files:**
- Create: `src/mem/vectors.py`, `src/mem/fusion.py`, `tests/test_vectors.py`
- Modify: `pyproject.toml` (add `sqlite-vec>=0.1.6`), `src/mem/index_db.py`
  (vectors table creation is dynamic — see below), `src/mem/sync.py`
  (embed new/changed blocks when an embedder is passed)

**Design:**

```python
# mem/vectors.py
def ensure_vec_table(conn, dims: int) -> None
# load sqlite_vec extension (enable_load_extension); CREATE VIRTUAL TABLE
# IF NOT EXISTS vectors USING vec0(block_rowid INTEGER PRIMARY KEY,
# embedding FLOAT[dims], +model TEXT). If existing table has different
# dims (check meta key 'vec_dims') → drop + recreate + clear meta rows.
def upsert_vectors(conn, embedder, rows: list[tuple[int, str]]) -> None
# rows: (block_rowid, text-with-context); embed in batches of 32;
# store model_id per row
def delete_vectors(conn, block_rowids: list[int]) -> None
def search_vector(conn, embedder, query: str, limit: int = 50) -> list[VectorHit]
# KNN: WHERE embedding MATCH ? AND k = ?; join blocks for entity/block ids
class VectorHit(BaseModel): block_rowid: int; entity_id: str; block_id: str; artifact_id: str; rank: int

# mem/fusion.py
def rrf(legs: list[list[int]], k: int = 60) -> dict[int, float]
# legs are ordered lists of block_rowids; score[r] = Σ 1/(k + rank_1based)
def recency_multiplier(created_iso: str, dated: bool, now: datetime) -> float
# dated: 0.7 + 0.3 * exp(-age_days / 90); else 1.0
```

sqlite-vec loading: `import sqlite_vec; conn.enable_load_extension(True);
sqlite_vec.load(conn); conn.enable_load_extension(False)` — do this inside
`ensure_vec_table` (and tolerate a second call). If the extension cannot
load, raise `MemError` — callers treat a missing embedder as keyword-only
BEFORE touching vectors, so this is only reached when vectors are expected
to work.

Sync wiring: `sync_vault(vault, conn, rebuild=False, embedder=None)` —
when embedder is not None, after replacing an entity's blocks embed its
(context + "\n" + text) rows; on entity delete/removal delete its vectors.
Lazy migration: rows whose stored `model` differs from
`embedder.model_id` are re-embedded during sync (SELECT those rowids).

- [ ] **Step 1: failing tests** (all with FakeEmbedder) — ensure_vec_table
  creates + is idempotent; dims change recreates; sync with embedder
  populates one vector per block with model stamped; exact-text query
  returns its block as rank 1 (fake embedder: equal text → equal vector);
  entity delete removes vectors; model change (FakeEmbedder with
  model_id="fake:v2") re-embeds on next sync; rrf: known ranks →
  exact expected scores (assert float math); recency_multiplier: dated
  today = 1.0 (±ε), dated 90 days ≈ 0.7 + 0.3/e, non-dated = 1.0.
- [ ] **Step 2: RED.** — **Step 3: implement.** — **Step 4: GREEN.** —
  **Step 5: commit** `feat: sqlite-vec vector leg with RRF fusion`

---

### Task 18: hybrid search with filters + locators

**Branch:** `pr-18-search` (base: `pr-17-vectors-rrf`) — model: opus

**Files:**
- Create: `src/mem/search.py`, `tests/test_search.py`

**Interfaces:**

```python
class SearchFilters(BaseModel):
    categories: list[str] = []; tags: list[str] = []
    project: str | None = None; all_projects: bool = False
    status: str | None = None
    linked_to: str | None = None; rel: str | None = None
    since: str | None = None            # "2w", "3d", "6m", "1y", ISO date
class Locator(BaseModel):
    entity_id: str; artifact_id: str
    artifact_revision: str; blocks_revision: str; block_id: str
class SearchResult(BaseModel):
    entity_id: str; slug: str; title: str; category: str
    score: float; snippet: str; locator: Locator
def parse_since(value: str, now: datetime) -> datetime   # 2w/3d/6m/1y/ISO; bad → MemError
def search(conn, query: str, filters: SearchFilters | None = None,
           embedder: Embedder | None = None, limit: int = 20,
           now: datetime | None = None,
           log_fn: Callable[[dict], None] | None = None) -> list[SearchResult]
```

**Behavior:**
1. Keyword leg (`search_keyword`, top-50). 2. Vector leg when embedder
   set (`search_vector`, top-50). 3. `rrf()` fuse to block scores.
4. Map blocks→entities (best block per entity carries the snippet; entity
   score = max block score). 5. Recency multiplier for dated categories
   (registry from the vault config is NOT available here — pass
   `dated_categories: set[str]` resolved by the caller… no: keep it
   self-contained: `search` takes `dated_categories: frozenset[str] = frozenset()`
   parameter; the service layer supplies it from the registry).
6. Filters via SQL on entities/relations: categories IN, every tag present
   (JSON), project (`project = ? OR project IS NULL` unless all_projects;
   explicit project filter = exact), status, linked_to (entity ids related
   to X in either direction, optionally by rel type), since (`created >=`).
7. Results carry locators (artifact revisions from the blocks table
   columns). 8. `log_fn` (when given) receives one dict: query, filters
   dump, leg sizes, fused ids, returned ids — WP-C wires it to search_log.

- [ ] **Step 1: failing tests** — corpus from conftest (≥5 entities across
  categories/projects/tags/status incl. one dated): keyword-only search
  (no embedder) works and locators complete (artifact_id 'body', both
  revisions == entity revision, block_id real); hybrid with FakeEmbedder
  fuses (a semantic-equal-text plant ranks top); category/tag/project
  (default excludes other projects but INCLUDES project-less; all_projects
  widens; explicit project exact)/status/since filters; linked_to with and
  without rel; parse_since units + ISO + garbage; recency: two dated
  entities identical text, newer created outranks older; log_fn captures
  legs + results.
- [ ] **Step 2: RED.** — **Step 3: implement.** — **Step 4: GREEN.** —
  **Step 5: commit** `feat: hybrid search with filters and evidence locators`

---

## Self-review notes (applied)

- Spec coverage: §7 index schema (T10–T14, T17), §7 traversal (T13), §8
  ingest+query pipeline (T14–T18), §8 embedder interface (T16). search_log
  itself is ops.db (WP-C) — the `log_fn` seam is the WP-B side of it.
- artifacts table + mem.blocks.v1 sidecars are WP-C (Tasks 24–25) per
  roadmap; blocks table columns already carry artifact ids/revisions so
  sidecar ingest slots in without schema change.
- Type consistency: EntityRow (T10) consumed T11+; Block (T14) by T15/T17;
  KeywordHit/VectorHit rank contract (1-based) matches rrf() input; Locator
  fields match the spec tuple order.
