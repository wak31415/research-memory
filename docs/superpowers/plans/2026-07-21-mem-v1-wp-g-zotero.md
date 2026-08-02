# mem v1 — WP-G Core Plugin Affordances + mem-zotero (PRs 54–55 core; mem-zotero repo)

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:subagent-driven-development.
> Task numbers continue from WP-F (ended at PR 53).

**Goal:** The two core affordances mem-zotero/mem-paper need (namespaced
frontmatter writes; `ctx.artifacts`), then the mem-zotero plugin in its own
repo with tests that run against the locally running Zotero (API-key tests
skip-marked per the session goal).

## Global Constraints

- Core PRs: ≤200 changed lines each (usual counting); tests with code; TDD.
- mem-zotero lives at `/Users/william/Local/coding_projects/mem-zotero`
  (separate git repo, NOT published without the user's say-so). Its
  CLAUDE.md mirrors the 200-line PR rule; its commits follow the same
  conventions on a `main` branch (no stack needed — repo is new).
- mem-zotero tests NEVER write to the user's real Zotero library. Live
  tests against the running Zotero are read-only/reachability
  (`http://127.0.0.1:23119`); write-path tests hit api.zotero.org and are
  skip-marked unless `ZOTERO_API_KEY` (+`ZOTERO_LIBRARY_ID`) are set; unit
  tests mock HTTP.
- Plugin rules (spec §11): frontmatter fields namespaced under `zotero`;
  no raw SQLite; provenance writer `plugin:zotero`.

---

### Task 54 (core): namespaced frontmatter writes

**Branch:** `pr-54-namespaced-fields` (base: `pr-53-wpf-fixes`) — model: opus

`MemService.save` gains `set_fields: Mapping[str, Any] | None = None`:
top-level namespaced keys (e.g. `{"zotero": {"key": "ABCD1234"}}`) written
onto the document at apply time (create AND replace legs; append rejects
set_fields like other metadata). Validation: keys must be valid slugs, must
NOT collide with `mem.entity.KNOWN_FIELDS` (or `body`); values must be
JSON-serializable; a key set to None deletes the namespaced table. Unknown
OTHER keys remain untouched (the WP-A preservation contract). Plumb through:
HTTP POST /entities body field `fields`, MCP save param `fields`, CLI
`--fields JSON`. Idempotency hash includes it. Revision guard: set_fields on
an existing entity requires if_revision (it can lose content).
Tests: create-with-fields lands `zotero:` block (parse file back);
replace-with-fields updates ONLY that table (other unknown keys + comments
byte-preserved); collision with known key rejected; None deletes; append +
set_fields rejected; HTTP/MCP/CLI plumbing (one test each); idempotency
replay.

### Task 55 (core): PluginContext.artifacts

**Branch:** `pr-55-ctx-artifacts` (base: `pr-54-namespaced-fields`) — model: opus

`MemService.attach_artifact(id_or_slug, *, artifact: ArtifactDecl,
content: bytes | None = None, blocks_content: str | None = None,
if_revision, actor, idempotency_key=None, scope="local")`:
when content given, write it atomically to the artifact's vault-relative
path (validate containment; create parent dirs; bytes BEFORE manifest per
spec §4); same for blocks sidecar; then update the entity's `artifacts`
list (replace-by-artifact-id semantics) through the op-logged write path
(op `entity.attach-artifact`); index_entity picks up revisions + sidecar
ingest (existing artifacts/blocks machinery). `PluginContext.artifacts`
facade: `attach(...)` bound to the service + `read(...)` = read_artifact.
Tests: attach with content creates file + manifest + indexed revision +
searchable sidecar blocks; re-attach same id replaces; containment escape
rejected before any write; stale if_revision writes nothing; ctx facade
works under the harness.

### mem-zotero repo (3 PRs on its main)

**MZ-1 scaffold + client** (sonnet): uv project `mem-zotero` (package
`mem_zotero`), CLAUDE.md (200-line rule, uv, TDD), `mem` as a path dev
dependency (`../research-memory`, editable) + entry point
`[project.entry-points."mem.plugins"] zotero = "mem_zotero:plugin"`.
`client.py`: `ZoteroWebClient` (httpx; base https://api.zotero.org;
key/library from ctx.secrets `api_key_env`/`library_id`; create_item,
find_by_doi_or_arxiv, attach_pdf, ensure_collection, add_to_collection)
and `LocalZotero` (base http://127.0.0.1:23119; `ping()` via
/connector/ping; `read_items(limit)` via the Zotero 7 local read API
/api/users/0/items — read-only). Unit tests: mocked httpx request-shape
pins for every client method. Live test (real running Zotero, no key):
`test_local_zotero_reachable` — ping returns OK; `read_items` parses
(skip with a clear message if 23119 unreachable).

**MZ-2 the handler** (opus): `plugin` object (`name="zotero"`,
`register(registry)`): `on_event("paper.ingested", handle, "zotero.file")`.
`handle(payload, ctx)`: payload {paper_id, doi?, arxiv_id?, title,
pdf_path?, collection?}; dedupe (find_by_doi_or_arxiv) else create_item;
attach PDF when given; ensure/insert into collection (payload.collection
or secrets default_collection); write the item key back via
`ctx.entities.save(id=paper_id, if_revision=<current>,
set_fields={"zotero": {"key": ...}})`; `ctx.events.emit("zotero.item.added",
{...})`. Cursor/notes in `ctx.blobs`. All Zotero calls through the web
client — **handler enqueues nothing itself; it IS the enqueued work's
consumer** (it must be fast; PDF attach is one upload call). Unit tests:
mocked client end-to-end through PluginHarness (emit paper.ingested →
item created, key written back into the paper entity's zotero: block,
zotero.item.added logged); dedupe path; missing-secrets → logged error
outcome, no crash.

**MZ-3 live-write tests, skip-marked** (sonnet): tests hitting
api.zotero.org gated on `ZOTERO_API_KEY` + `ZOTERO_LIBRARY_ID` env
(`pytest.mark.skipif`), creating items in a dedicated `mem-test`
collection only. README: setup, key scopes needed, local-vs-web behavior,
what runs keyless.

## Notes

- Publishing mem-zotero to GitHub: NOT done autonomously; the local repo is
  the deliverable; ask the user.
- mem-paper (marker, torch) remains deferred (WP-H) — heavy deps.
- Risk carried from WP-F review: event chain is at-most-once across
  crashes (v1-accepted; per-handler delivery tracking deferred).
