# mem v1 — WP-A Foundations Implementation Plan (PRs 1–8)

> **For agentic workers:** REQUIRED SUB-SKILL: Use
> superpowers:subagent-driven-development (recommended) or
> superpowers:executing-plans to implement this plan task-by-task. Steps use
> checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build mem's pure content layer — ids, revisions, frontmatter
round-trip, slugs, entity model, config, categories, vault — as PRs 1–8 of the
v1 stack (roadmap: `2026-07-21-mem-v1-roadmap.md`).

**Architecture:** Files-canonical: an entity is one markdown file with YAML
frontmatter. This package has **no service, no SQLite, no HTTP** — only pure
functions and the `Vault` filesystem wrapper. Everything later (index, service,
API) builds on these exact interfaces.

**Tech Stack:** Python ≥3.12, uv, Pydantic v2, ruamel.yaml (round-trip YAML),
python-ulid, pytest.

## Global Constraints

- **≤200 lines of code changed per PR** (insertions + deletions vs the PR
  base). Counted: `src/`, `tests/`, tool config. Excluded: `uv.lock`,
  generated files, prose docs (`*.md`). Check:
  `git diff --shortstat <base> -- ':!uv.lock' ':!*.md'`.
- Tests accompany the code they cover in the same PR. TDD: failing test first.
- Package layout `src/mem/`; Python ≥3.12.
- Unknown frontmatter fields round-trip unmodified — always; untouched files
  round-trip **byte-for-byte**.
- Revisions: SHA-256 hex over LF-normalized UTF-8 bytes.
- `id` is an immutable 26-char ULID; filename/slug is a mutable human handle
  (kebab-cased title; short id suffix on collision).
- Folders starting with `_` or `.` are never scanned for entities.
- Timestamps serialize as UTC `YYYY-MM-DDTHH:MM:SSZ` (second precision).
- Preset categories exactly: problem (status open/resolved), bug (status
  open/fixed), hypothesis (status untested/testing/supported/refuted),
  experiment (dated), paper (external), dataset (external).
- Default config: host `127.0.0.1`, port `6363`, embedder
  `local:bge-small-en-v1.5`, link_style `wikilink`, max_traversal_depth `5`,
  suggested relations `addresses, tests, resolves, based-on, references,
  relates-to`.
- Commit style: conventional commits. Never switch git branches, never push —
  the controller owns branch/PR mechanics.

---

### Task 1: Project scaffolding

**Branch:** `pr-01-scaffolding` (base: `main`) — model: sonnet

**Files:**
- Create: `pyproject.toml`, `.python-version`, `.gitignore`,
  `src/mem/__init__.py`, `tests/test_smoke.py`, `CLAUDE.md`, `README.md`

**Interfaces:**
- Produces: importable `mem` package with `__version__ = "0.1.0"`; working
  `uv run pytest`.

- [ ] **Step 1: Write project files**

`pyproject.toml`:

```toml
[project]
name = "mem-research"
version = "0.1.0"
description = "mem: portable semantic memory layer for research work"
requires-python = ">=3.12"
dependencies = []

[dependency-groups]
dev = ["pytest>=8.0", "ruff>=0.6"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/mem"]

[tool.ruff]
line-length = 100
src = ["src", "tests"]

[tool.pytest.ini_options]
testpaths = ["tests"]
```

`.python-version`: `3.12`

`.gitignore`: standard Python (`.venv/`, `__pycache__/`, `*.pyc`,
`.pytest_cache/`, `.ruff_cache/`, `dist/`) — do NOT ignore `uv.lock` (commit it).

`src/mem/__init__.py`:

```python
__version__ = "0.1.0"
```

`tests/test_smoke.py`:

```python
import mem


def test_version():
    assert mem.__version__ == "0.1.0"
```

`CLAUDE.md` (prose, excluded from LOC count) — must state: every PR ≤200
lines of code changed (excluding lockfiles, generated files, prose docs);
tests ship in the same PR as the code they cover; TDD; uv workflow
(`uv sync`, `uv run pytest`); `src/mem` layout; spec + roadmap paths.

`README.md`: one paragraph (what mem is, spec pointer, status: v1 under
construction).

- [ ] **Step 2: Verify** — Run `uv sync && uv run pytest`. Expected: 1 passed.
- [ ] **Step 3: Commit** — `chore: scaffold mem package (uv, pytest, ruff)`

---

### Task 2: IDs, revisions, error base

**Branch:** `pr-02-ids-revision` (base: `pr-01-scaffolding`) — model: sonnet

**Files:**
- Create: `src/mem/ids.py`, `src/mem/revision.py`, `src/mem/errors.py`,
  `tests/test_ids.py`, `tests/test_revision.py`
- Modify: `pyproject.toml` (add dependency `python-ulid>=2.7`)

**Interfaces:**
- Produces: `mem.ids.new_id() -> str`; `mem.revision.normalize_lf(text: str)
  -> str`; `mem.revision.compute_revision(text: str) -> str`;
  `mem.errors.MemError`, `NotFoundError`, `RevisionMismatchError(expected,
  actual)`.

- [ ] **Step 1: Write failing tests**

```python
# tests/test_ids.py
import time
from mem.ids import new_id

CROCKFORD = set("0123456789ABCDEFGHJKMNPQRSTVWXYZ")


def test_new_id_is_26_char_crockford():
    i = new_id()
    assert len(i) == 26
    assert set(i) <= CROCKFORD


def test_new_ids_unique_and_time_ordered():
    a = new_id()
    time.sleep(0.002)
    b = new_id()
    assert a != b
    assert a < b  # ULIDs sort by creation time
```

```python
# tests/test_revision.py
import hashlib
from mem.revision import compute_revision, normalize_lf


def test_normalize_lf():
    assert normalize_lf("a\r\nb\rc\n") == "a\nb\nc\n"


def test_revision_is_sha256_of_lf_bytes():
    assert compute_revision("hello\n") == hashlib.sha256(b"hello\n").hexdigest()


def test_crlf_and_lf_share_revision():
    assert compute_revision("a\r\nb") == compute_revision("a\nb")
```

- [ ] **Step 2: Run tests, verify failure** (`uv run pytest tests/test_ids.py
  tests/test_revision.py`) — ModuleNotFoundError expected.
- [ ] **Step 3: Implement**

```python
# src/mem/ids.py
from ulid import ULID


def new_id() -> str:
    """Return a new 26-character Crockford-base32 ULID string."""
    return str(ULID())
```

```python
# src/mem/revision.py
import hashlib


def normalize_lf(text: str) -> str:
    """Normalize CRLF and lone-CR line endings to LF."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def compute_revision(text: str) -> str:
    """SHA-256 hex digest over the canonical LF-normalized UTF-8 bytes."""
    return hashlib.sha256(normalize_lf(text).encode("utf-8")).hexdigest()
```

```python
# src/mem/errors.py
class MemError(Exception):
    """Base class for all mem errors."""


class NotFoundError(MemError):
    """Entity, artifact, or block does not exist."""


class RevisionMismatchError(MemError):
    """A conditional write named a revision that is no longer current."""

    def __init__(self, expected: str, actual: str):
        self.expected = expected
        self.actual = actual
        super().__init__(
            f"revision mismatch: expected {expected}, current is {actual}"
        )
```

- [ ] **Step 4: Run tests, verify pass**; also `uv run pytest` (whole suite).
- [ ] **Step 5: Commit** — `feat: add ULID ids, LF-normalized revisions, error base`

---

### Task 3: Frontmatter round-trip

**Branch:** `pr-03-frontmatter` (base: `pr-02-ids-revision`) — model: opus

**Files:**
- Create: `src/mem/frontmatter.py`, `tests/test_frontmatter.py`
- Modify: `pyproject.toml` (add `ruamel.yaml>=0.18`), `src/mem/errors.py`
  (add `FrontmatterError`)

**Interfaces:**
- Produces:
  - `Document` dataclass: `frontmatter` (ruamel `CommentedMap`), `body: str`.
  - `parse_document(text: str) -> Document` — raises `FrontmatterError` when
    the text does not start with a `---` fence or YAML is invalid/not a
    mapping.
  - `render_document(doc: Document) -> str`.
  - `new_document(fields: dict, body: str) -> Document` — for entity creation.
- **Round-trip guarantee (the point of this task):** for any parsed file
  whose frontmatter *values* were not modified, `render_document` emits the
  original frontmatter bytes verbatim (raw-passthrough), so unknown fields
  and comments survive byte-for-byte even when the body changes. Achieve this
  by capturing the raw frontmatter text and a `copy.deepcopy` pristine
  snapshot at parse time; `render_document` re-dumps YAML only when
  `doc.frontmatter != pristine`.

**Implementation notes:**
- Fence parsing: text must start with `---\n` (or `---\r\n`); the closing
  fence is the next line that is exactly `---` (allow trailing `\r`). Body is
  everything after the closing fence's newline, kept raw (no LF
  normalization here).
- YAML config: `YAML()` (round-trip mode), `preserve_quotes = True`,
  `width = 4096`, `default_flow_style = False`, and
  `yaml.representer.add_representer(str, ...)` is NOT needed — keep plain.
- `new_document` builds a `CommentedMap` in insertion order and marks list
  values like `tags` with flow style only when the caller passes flow-style
  ruamel nodes — plain lists are fine here; canonical creation style is
  Task 5's concern.
- Rendered form: `"---\n" + <yaml> + "---\n" + body`.

- [ ] **Step 1: Write failing tests** — must include at minimum:

```python
# tests/test_frontmatter.py (representative cases; keep total file lean)
import pytest
from mem.errors import FrontmatterError
from mem.frontmatter import Document, new_document, parse_document, render_document

SPEC_EXAMPLE = """---
id: 01J9F3ZK7QABCDEFGHJKMNPQRS
category: paper               # exactly one; declared categories only
title: Attention Is All You Need
tags: [transformers]
created: 2026-07-21T16:40:00Z
provenance:
  writer: plugin:zotero
zotero:
  key: ABCD1234
---
Free-form markdown body with [[wikilinks]].
"""


def test_round_trip_byte_identical():
    assert render_document(parse_document(SPEC_EXAMPLE)) == SPEC_EXAMPLE


def test_body_change_keeps_frontmatter_bytes():
    doc = parse_document(SPEC_EXAMPLE)
    doc.body = "New body.\n"
    out = render_document(doc)
    assert out.startswith(SPEC_EXAMPLE.split("---\n", 2)[0] + "---\n")
    fm_original = SPEC_EXAMPLE.rsplit("---\n", 1)[0]
    assert out.rsplit("---\n", 1)[0] == fm_original
    assert out.endswith("New body.\n")


def test_frontmatter_edit_preserves_unknown_fields_and_comments():
    doc = parse_document(SPEC_EXAMPLE)
    doc.frontmatter["title"] = "Attention Is All You Need (annotated)"
    out = render_document(doc)
    assert "zotero:" in out and "key: ABCD1234" in out
    assert "# exactly one; declared categories only" in out


def test_missing_frontmatter_raises():
    with pytest.raises(FrontmatterError):
        parse_document("just a body\n")


def test_non_mapping_frontmatter_raises():
    with pytest.raises(FrontmatterError):
        parse_document("---\n- a\n- b\n---\nbody\n")


def test_new_document_renders():
    doc = new_document({"id": "X", "category": "problem"}, "b\n")
    assert render_document(doc) == "---\nid: X\ncategory: problem\n---\nb\n"
```

Also cover: empty body (`---\n...---\n` then EOF), body containing a `---`
line (must stay in body), CRLF input parses (fence detection tolerates
`\r`).

- [ ] **Step 2: Run tests, verify failure.**
- [ ] **Step 3: Implement `src/mem/frontmatter.py`** per the notes above
  (~90 lines). Add `FrontmatterError(MemError)` to `errors.py`.
- [ ] **Step 4: Run whole suite, verify pass.**
- [ ] **Step 5: Commit** — `feat: frontmatter parse/render with byte-exact round-trip`

---

### Task 4: Slugs and dated filenames

**Branch:** `pr-04-slugs` (base: `pr-03-frontmatter`) — model: sonnet

**Files:**
- Create: `src/mem/slugs.py`, `tests/test_slugs.py`

**Interfaces:**
- Produces: `slugify(title: str) -> str`;
  `unique_slug(title: str, entity_id: str, taken: Collection[str]) -> str`;
  `dated_filename(slug: str, on: date) -> str` returning
  `f"{on:%Y-%m-%d}-{slug}"`.

**Behavior:**
- `slugify`: NFKD-normalize and strip diacritics, lowercase, replace every
  run of characters outside `[a-z0-9]` with a single `-`, strip leading and
  trailing `-`; empty result → `"untitled"`.
- `unique_slug`: `slugify(title)`; if the result is in `taken`, append
  `"-" + entity_id[-6:].lower()`.

- [ ] **Step 1: Write failing tests** — cases: `"NaN loss at high LR!" →
  "nan-loss-at-high-lr"`; `"Naïve Bayes ≥ 2×" → "naive-bayes-2"`; `"" →
  "untitled"`; collision appends last-6-of-id lowercased; no collision keeps
  plain slug; `dated_filename("castle-17", date(2026, 7, 21)) ==
  "2026-07-21-castle-17"`.
- [ ] **Step 2: Verify failure.**
- [ ] **Step 3: Implement (~30 lines, stdlib `unicodedata` + `re`).**
- [ ] **Step 4: Verify pass (whole suite).**
- [ ] **Step 5: Commit** — `feat: slug generation with id-suffix collision handling`

---

### Task 5: Entity model and document mapping

**Branch:** `pr-05-entity` (base: `pr-04-slugs`) — model: opus

**Files:**
- Create: `src/mem/entity.py`, `tests/test_entity.py`
- Modify: `pyproject.toml` (add `pydantic>=2.7`)

**Interfaces:**
- Produces (exact names — later packages import these):

```python
class Relation(BaseModel):
    type: str
    target: str  # entity id (or unresolved slug before service resolution)

class ArtifactDecl(BaseModel):
    id: str
    role: str
    path: str  # vault-relative
    media_type: str = "text/markdown"
    blocks: str | None = None  # vault-relative JSONL sidecar path

class Provenance(BaseModel):
    writer: str = "user"  # user | agent:<name> | plugin:<name>
    source: str | None = None

class Entity(BaseModel):
    id: str
    category: str
    title: str
    project: str | None = None
    tags: list[str] = []
    created: datetime  # tz-aware UTC
    updated: datetime
    status: str | None = None
    provenance: Provenance = Provenance()
    relations: list[Relation] = []
    artifacts: list[ArtifactDecl] = []
    extra: dict[str, Any] = {}  # unknown frontmatter, read-only view
    body: str = ""

KNOWN_FIELDS: frozenset[str]  # the 11 frontmatter keys above (not body/extra)

def entity_from_document(doc: Document) -> Entity
def apply_entity_to_document(entity: Entity, doc: Document | None) -> Document
def format_ts(dt: datetime) -> str      # "2026-07-21T16:40:00Z"
def parse_ts(value: str | datetime) -> datetime
```

- Consumes: `Document`, `parse_document`, `render_document`, `new_document`
  from Task 3.

**Behavior:**
- `entity_from_document`: known keys → typed fields (converting ruamel nodes
  to plain Python); every other top-level key → `extra` (plain-dict deep
  conversion). Timestamps accept both `str` and `datetime` (ruamel parses
  unquoted ISO stamps to `datetime`); result is tz-aware UTC.
- `apply_entity_to_document(entity, None)`: build a new `Document` with
  canonical field order `id, category, title, project?, tags?, created,
  updated, status?, provenance?, relations?, artifacts?` (optional fields
  omitted when None/empty; `provenance` omitted when it equals the default).
  `tags` renders flow-style (`[a, b]`); each `relations` item renders as a
  flow map (`- {type: informs, target: X}`). Timestamps are written as
  `format_ts` strings (they dump unquoted and re-parse as datetimes).
- `apply_entity_to_document(entity, doc)`: mutate `doc.frontmatter` in place
  — set changed known fields, delete known fields that became None/empty,
  never touch unknown keys — and set `doc.body`. This preserves comments and
  unknown fields via Task 3's machinery. **Never write `extra` back**; it is
  a read-only view (unknown keys live untouched in the document).

- [ ] **Step 1: Write failing tests** — must include:
  - Parse the full spec §4 example (id/category/title/project/tags/created/
    updated/status/provenance/relations/artifacts/zotero): typed fields
    correct; `extra == {"zotero": {"key": "ABCD1234"}}`.
  - New-entity golden render: exact expected string for a minimal entity
    (id, category, title, created, updated, body) — assert full equality.
  - Round-trip with unknown fields: parse spec example → bump `title` and
    `updated` → apply to same doc → render: `zotero:` block and comments
    intact.
  - `format_ts(datetime(2026, 7, 21, 16, 40, tzinfo=UTC)) ==
    "2026-07-21T16:40:00Z"`; `parse_ts` accepts that string and a
    `datetime`; naive datetimes are rejected (`ValueError`).
  - Optional-field omission: no `project`/`status` keys in rendered output
    when None.
- [ ] **Step 2: Verify failure.**
- [ ] **Step 3: Implement `src/mem/entity.py` (~110 lines).**
- [ ] **Step 4: Verify pass (whole suite).**
- [ ] **Step 5: Commit** — `feat: entity model with lossless document mapping`

---

### Task 6: Configuration

**Branch:** `pr-06-config` (base: `pr-05-entity`) — model: sonnet

**Files:**
- Create: `src/mem/config.py`, `tests/test_config.py`

**Interfaces:**
- Produces:

```python
class VaultSection(BaseModel):   link_style: Literal["wikilink", "markdown"] = "wikilink"
class ServerSection(BaseModel):  host: str = "127.0.0.1"; port: int = 6363; token: str = ""
class SearchSection(BaseModel):  embedder: str = "local:bge-small-en-v1.5"
class RelationsSection(BaseModel):
    suggested: list[str] = ["addresses", "tests", "resolves", "based-on", "references", "relates-to"]
    max_traversal_depth: int = 5

class Config(BaseModel):
    vault: VaultSection
    server: ServerSection
    search: SearchSection
    relations: RelationsSection
    categories: dict[str, dict[str, Any]] = {}  # raw [categories.X] tables (Task 7 parses)
    plugin: dict[str, dict[str, Any]] = {}      # raw [plugin.X] tables

def load_config(vault_root: Path) -> Config  # reads <root>/.mem/config.toml via tomllib
DEFAULT_CONFIG_TOML: str  # template written by `mem init` (Task 8)
```

**Behavior:** missing file → all defaults. Unknown keys ignored
(`model_config = ConfigDict(extra="ignore")` on sections). Invalid values
raise pydantic `ValidationError` unchanged. `DEFAULT_CONFIG_TOML` contains
the spec §13 `[vault]`, `[server]`, `[search]`, `[relations]` sections with
default values, plus the six preset `[categories.*]` tables (exact trait
values from Global Constraints), and **no** `[plugin.*]` sections.

- [ ] **Step 1: Write failing tests** — defaults on missing file; full parse
  of a config containing every section incl. `[categories.problem]`
  `status = ["open", "resolved"]` and `[plugin.zotero]` passthrough;
  `load_config(root)` after writing `DEFAULT_CONFIG_TOML` yields defaults
  and all six preset category tables; bad `port = "abc"` raises.
- [ ] **Step 2: Verify failure.** — **Step 3: Implement (~80 lines).**
- [ ] **Step 4: Verify pass.** — **Step 5: Commit** —
  `feat: vault-local config loading with defaults`

---

### Task 7: Categories and traits

**Branch:** `pr-07-categories` (base: `pr-06-config`) — model: sonnet

**Files:**
- Create: `src/mem/categories.py`, `tests/test_categories.py`
- Modify: `src/mem/errors.py` (add `UnknownCategoryError`,
  `DuplicateCategoryError`)

**Interfaces:**
- Produces:

```python
class CategorySpec(BaseModel):
    name: str
    folder: str            # defaults to name + "s" when not given
    dated: bool = False
    status: list[str] | None = None  # status trait present iff not None
    external: bool = False

PRESETS: dict[str, CategorySpec]  # the six from Global Constraints;
                                  # folders: problems, bugs, hypotheses,
                                  # experiments, papers, datasets

class CategoryRegistry:
    def __init__(self, specs: Iterable[CategorySpec] = ())
    @classmethod
    def from_config(cls, config: Config) -> "CategoryRegistry"
    def get(self, name: str) -> CategorySpec   # raises UnknownCategoryError
    def add(self, spec: CategorySpec) -> None  # raises DuplicateCategoryError
    def all(self) -> list[CategorySpec]        # sorted by name
```

- Consumes: `Config` (Task 6), `MemError` (Task 2).

**Behavior:**
- `from_config`: parse `config.categories` tables into specs (`folder`
  defaulting to `name + "s"`, `hypothesis` preset carries explicit
  `folder="hypotheses"`); when `config.categories` is empty, fall back to
  `PRESETS` (a vault without seeded config still works).
- `UnknownCategoryError(name, suggestion, declared)` message exactly:
  `Unknown category 'papr'. Did you mean 'paper'? Declared categories:
  bug, dataset, experiment, hypothesis, paper, problem` (suggestion via
  `difflib.get_close_matches`, n=1, cutoff 0.6; omit the "Did you mean"
  sentence when no match).

- [ ] **Step 1: Write failing tests** — presets complete with exact trait
  values and folders; `get("papr")` raises with the exact message above;
  `get("zzz")` raises without a did-you-mean sentence; `add` duplicate
  raises; `from_config` with a `[categories.decision]` `status=["open",
  "done"]` table yields a registry containing `decision` (folder
  `decisions`); empty-config fallback equals presets.
- [ ] **Step 2: Verify failure.** — **Step 3: Implement (~80 lines).**
- [ ] **Step 4: Verify pass.** — **Step 5: Commit** —
  `feat: declared-only category registry with traits`

---

### Task 8: Vault

**Branch:** `pr-08-vault` (base: `pr-07-categories`) — model: opus

**Files:**
- Create: `src/mem/vault.py`, `tests/test_vault.py`

**Interfaces:**
- Produces:

```python
class Vault:
    def __init__(self, root: Path, config: Config | None = None)
    # loads config via load_config(root) when None; builds
    # self.registry = CategoryRegistry.from_config(config)
    root: Path
    config: Config
    registry: CategoryRegistry
    def mem_dir(self) -> Path            # root/.mem
    def blobs_dir(self) -> Path          # root/.mem/blobs
    def entity_paths(self) -> Iterator[Path]
    def path_for(self, spec: CategorySpec, slug: str, created: datetime) -> Path
    def read_document(self, path: Path) -> Document
    def atomic_write(self, path: Path, text: str) -> None
    def delete(self, path: Path) -> None
    @staticmethod
    def init(root: Path) -> "Vault"
```

- Consumes: `load_config`, `DEFAULT_CONFIG_TOML` (Task 6),
  `CategoryRegistry`, `CategorySpec` (Task 7), `Document`, `parse_document`
  (Task 3).

**Behavior:**
- `entity_paths()`: yield every `*.md` under `root` (recursive,
  `os.walk`), pruning any directory whose name starts with `_` or `.`
  before descent. Sorted for determinism. Files directly in `root` are
  included (classification into managed/unmanaged happens later, at sync).
- `path_for`: `root/<spec.folder>/<slug>.md`; when `spec.dated`, filename is
  `dated_filename(slug, created.date())` + `.md`.
- `atomic_write`: create parent dirs; write to `path.with_name(f".tmp-{path.name}")`
  in the same directory, `flush` + `os.fsync`, then `os.replace` onto the
  target. No temp file survives success or exception (use try/finally
  unlink).
- `delete`: `Path.unlink()`; missing file raises `NotFoundError`.
- `init(root)`: create `root`, `.mem/`, `.mem/blobs/`; write
  `.mem/config.toml` from `DEFAULT_CONFIG_TOML` **only if absent**; write
  `.mem/.gitignore` containing `index.db*\nops.db*\n`; create the six preset
  category folders; return `Vault(root)`.

- [ ] **Step 1: Write failing tests** — must include:
  - `init` on a tmp dir creates `.mem/config.toml`, `.mem/.gitignore`,
    `blobs/`, and the folders `problems bugs hypotheses experiments papers
    datasets`; a second `init` call does not overwrite an edited config.
  - `entity_paths` finds `problems/a.md` and `notes/b.md` but never
    `_fulltext/x.md`, `.mem/y.md`, `.obsidian/z.md`, or files under
    `problems/_drafts/`.
  - `path_for` plain (`papers/attention.md`) and dated
    (`experiments/2026-07-21-castle-17.md`).
  - `atomic_write` writes new + overwrites existing content; no `.tmp-*`
    sibling remains afterward.
  - `read_document` parses a written entity file; `delete` removes and
    raises `NotFoundError` on a missing path.
- [ ] **Step 2: Verify failure.** — **Step 3: Implement (~100 lines).**
- [ ] **Step 4: Verify pass (whole suite).** — **Step 5: Commit** —
  `feat: vault layout, discovery, atomic writes, init`

---

## Self-review notes (already applied)

- Spec coverage for this package: §4 file format (Tasks 3, 5, 8), §5
  categories/traits/presets (Task 7), §13 config (Task 6), revision rule §6
  (Task 2), slug rule §4 (Task 4). Index/search/service/API deliberately in
  WP-B/C/D per roadmap.
- Type consistency: `Document` (T3) consumed by T5/T8; `Config` (T6) by
  T7/T8; `CategorySpec` (T7) by T8; names match verbatim.
- All steps carry concrete content; no placeholders.
