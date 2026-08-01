# Integrations and plugins

| Integration | Status | Role |
|---|---|---|
| Obsidian | Core-compatible now | Open and edit the Markdown vault; optional derived Bases and dashboards |
| Marker PDF ingestion | First-party `plugins/mem-paper` package | PDF to full text, figures, and indexed blocks |
| Zotero | First-party `plugins/mem-zotero` package | File ingested papers into Zotero; existing-library import is deferred |
| Notion | First-party `plugins/mem-notion` package | Canonical Notion databases, page content, and artifacts |

None of these are published to PyPI yet; they are workspace members of this
repository.

## Installing plugins

Plugins are normal Python packages exposing the `mem.plugins` entry-point group.
They can add actions, event handlers, jobs, categories, relations, storage
backends, artifact stores, and embedding providers. A plugin must end up in the
**same environment that runs `mem serve`**.

From a development checkout, one command installs every official plugin side by
side, with their optional extras (local embeddings, and Marker for real PDF
conversion):

```bash
uv sync --all-packages --all-extras
```

Use `--all-packages`, not `uv sync --package <name>`: the latter syncs the
environment to exactly that package, so each call uninstalls the plugin synced
before it. To skip the heavy extras, `uv sync --all-packages` is enough; to pick
them individually, `uv sync --all-packages --extra embed --extra marker`.

From a `uv tool install`, `mem plugin install` adds a plugin to the environment
running `mem` — a local checkout directory, a PyPI name, or an HTTPS Git URL:

```bash
mem plugin install ~/src/research-memory/plugins/mem-notion --vault /path/to/vault
mem plugin list --vault /path/to/vault
mem plugin update mem-notion --vault /path/to/vault
mem plugin remove mem-notion --vault /path/to/vault
```

Restart `mem serve` after any install, update, or removal: plugins load at
startup and there is no hot-reload.

Extras are not part of that syntax. To get mem-paper's heavy `marker` extra into
a tool environment, name it at install time instead:

```bash
uv tool install . --with './plugins/mem-paper[marker]'
```

Only install trusted packages — plugins run in the server process with the same
privileges as `mem`, are not sandboxed, and their pins are recorded in
`<vault>/.mem/plugins.toml`. See [security](security.md#plugin-trust).

## Actions and jobs

Whatever a plugin contributes is discoverable and invocable through every
transport:

```bash
mem action list
mem action describe paper.ingest
mem action invoke paper.ingest --input '{"source":"paper.pdf"}'
```

Long-running actions become jobs:

```bash
mem jobs list                        # newest 50; --limit for more
mem jobs list --status failed --type action.paper.ingest
mem jobs show <job-id>               # result plus the full stored traceback
mem jobs retry <job-id>              # requeue one failed job
mem jobs retry --failed              # requeue every failed job (add --type to narrow)
mem jobs retry <job-id> --force      # requeue a job stuck in running (worker known dead)
mem events list                      # the event log: name, handler, outcome
```

## Obsidian

Use an Obsidian vault itself as the mem vault, or open an initialized mem vault
in Obsidian. The default `wikilink` style is native to Obsidian, and
`.obsidian`, `.mem`, and underscore-prefixed directories are excluded from
entity discovery. Edits made in Obsidian become searchable after `mem sync`.

Set `storage.backend = "obsidian"` and run `mem schema apply` to reconcile
managed Bases and the Home/project dashboards. Obsidian is a presentation alias
over the same canonical file store, not a second synchronization backend: user
text outside dashboard markers is preserved.

Choose `link_style = "markdown"` if another Markdown editor is your primary UI.

## Notion

`mem-notion` makes Notion the canonical store (Notion API version
`2026-03-11`). Export `NOTION_API_TOKEN` and `NOTION_PARENT_PAGE_ID`, set
`storage.backend = "notion"` (and, for attachments, `[artifacts] backend =
"notion"`), then initialize or upgrade the workspace:

```bash
mem notion init
```

That creates the schema and the repeatable dashboard-style Home and project
views. Home views use short attention-oriented names, hide their linked-database
container headings, keep item titles visible, and show only decision-relevant
properties.

**Properties.** Canonical mem frontmatter is stored in managed Notion properties
and reconstructed when pages are read; it is not shown in page content. The
useful ones are Title, Authors, Projects, Created, Tags, and an ordinary select
Status. Project pages have an immutable Project Key. Experiments also expose
Outcome, Est. GPU hours, and Est. impact. Internal round-trip properties — Mem
ID, Project Keys, Updated, Writer, Source, Revision, Artifact Files, Mem
Manifest — remain schema-managed and are hidden by the provisioned default table
view. Managed views are tracked by resource ID, so similarly named human-created
views are never adopted; the hidden fields can still be shown manually.

**Schema changes.** `mem schema apply` creates missing structures and select
options but never renames, deletes, relocates, or changes incompatible
properties. Confirmed schema repair retains old values under `Legacy …` names
and performs resumable project relation backfills. `mem schema diff` reports the
gap, including `missing_relations` — the relation shapes the workspace has no
property for yet, grouped by source category.

Each relation shape becomes one relation property on the source database, and
the default vocabulary is a cross-product (six suggested types × seven
categories = 42 per database). If you want a narrower workspace, trim
`[relations] suggested` before the first `mem schema apply` — see
[configuration](configuration.md#relations).

**Paper pages** show the digest first. Marker full text is collapsed by default
and can be expanded or omitted with `[plugin.paper.page] full_text`. Figures are
real image blocks in a collapsed Figures section, while the source PDF, Marker
Markdown, block sidecar, and figure artifacts remain attached and indexed.

**Text artifacts are uploaded packed.** Cloudflare's WAF sits in front of
`file_uploads/{id}/send` and scores the raw multipart body, and real scientific
text trips its injection signatures routinely — uploading the literal
`x = Concat(a, b)` as a `.txt` returns a Cloudflare 403 block page. Text-class
artifacts (Markdown, plain text, JSON/JSONL/NDJSON) are therefore uploaded as a
deflate-compressed single-entry `.zip` and unpacked transparently on read;
compression is what does it, since a stored, uncompressed zip is still blocked.
PDFs and images pass as they are, so Notion keeps previewing them. The visible
consequence is that Artifact Files lists `full-text.zip` and
`mem.blocks.v1.zip`; reads return the original bytes either way, and text
attachments written before this change are still served exactly as stored.

**Cloudflare rejections are permanent, and named.** A WAF rejection answers with
an HTML block page rather than Notion's JSON error envelope, so a bare
`403 Forbidden` would be misleading. The client raises `NotionBlockedError`, a
permanent job error naming Cloudflare, the endpoint, the block headline, and the
`cf-ray` id — never the whole page — so the job fails at once instead of
replaying identical bytes. Notion's own 4xx responses are untouched, and a 429
is still retried with backoff.

## Marker (mem-paper)

`paper.ingest` accepts local PDFs, HTTPS URLs, arXiv identifiers/URLs, and DOI
identifiers. It resolves metadata, runs Marker in an isolated subprocess, and
stores the source PDF, Markdown, figures, and `mem.blocks.v1` sidecar in the
configured artifact store before creating or updating the paper entity.

```toml
[plugin.paper.marker]
# mode = "balanced"   # fast | balanced (local VLM); unset = Marker's device default
# vlm = true          # shorthand for mode = "balanced"; never a cloud LLM
ocr = false

[plugin.paper.page]
full_text = "collapsed" # collapsed | expanded | omit

[plugin.paper.digest]
mode = "none"           # none | subscription | api
# provider = "openai"   # openai | anthropic
# execution = "call"    # call | agent
# model = "gpt-5"
# api_key_env = "OPENAI_API_KEY"
```

**Conversion modes** are both fully local. `balanced` uses Marker's local VLM
layout model plus full-page OCR — highest quality, wants a CUDA GPU; this is
what "VLM" means here. `fast` uses lightweight CPU detectors with block-OCR only
for garbled or empty content. The mode is resolved from the first of these that
is set: per-ingest `marker_mode`, per-ingest `vlm`, `[plugin.paper.marker]
mode`, `[plugin.paper.marker] vlm`. If none is set, Marker picks by device
(`balanced` on CUDA, `fast` on CPU/MPS). Any other value is rejected before
conversion starts. `mem-paper` never sets Marker's `use_llm`, so no ingestion
path calls a cloud LLM and no API key is ever required.

**OCR is off by default.** `disable_ocr` is set unless configuration or the
per-ingest `ocr` input enables it, which keeps ingestion away from Marker's
`surya` OCR backend and its local inference requirements. If a PDF is a genuine
scan with no text layer, set `ocr = true` or pass `{"ocr": true}` per call —
otherwise Marker trusts a nonexistent text layer and silently emits empty or
garbled content.

**Digests.** Ingestion never requires AI. Mode `none` keeps it fully non-AI;
`subscription` returns a `research-digest-paper <paper-id>` next action naming
the [skill](../skills/README.md) that finishes the job once artifacts are
readable; `api` validates its provider, model, and key before conversion and
queues a separate digest job after the artifacts are durable. An API digest
failure does not remove the ingested paper. (The legacy `summary_agent` input
has been removed — the digest pipeline is the only path. A stale caller that
still sends it is accepted and the key is ignored.)

**Duplicates and resumption.** A paper counts as fully ingested when its entity
declares the whole core artifact set — `source-pdf`, `full-text`, and `blocks` —
which attach last, after every figure. `paper.digest_status = "pending"` marks
an attempt that died mid-flight, never a finished one. Re-running an ingest for
a paper mem already holds (same DOI, arXiv id, or PDF hash, without `force`)
either skips the Marker run entirely and just re-resolves the digest state
against the current config, or, after a partial attempt, resumes: re-converts,
re-uploads (artifact writes are idempotent per ref), and finalizes the digest
state as a first ingest would, preserving a digest already in the body and other
`paper.*` keys (`bibtex`, `citation_key`, `venue`). Every path emits
`paper.ingested`, so consumers of that event must be idempotent.

`[plugin.paper.*]` config is snapshotted when `mem serve` starts; editing it
while the server runs has no effect until a restart.

## Zotero

`mem-zotero` files ingested papers into Zotero: a handler on `paper.ingested`
creates or finds the item (dedupe by DOI/arXiv id), attaches the PDF, and files
it into a collection, creating missing collections on demand. The Zotero item
key is written back into the paper entity's `zotero:` namespaced fields, and the
plugin emits `zotero.item.added`. It only ever adds papers to Zotero; importing
an existing library is out of scope for v1.

```toml
[plugin.zotero]
api_key_env = "ZOTERO_API_KEY"
library_id = "1234567"
default_collection = "mem"
pdf_attachment_backend = "zotero"
```

| Key | Required | Meaning |
|---|---|---|
| `api_key_env` | yes (for web writes) | name of the environment variable holding your Zotero API key — read by indirection, never from config directly |
| `library_id` | yes (for web writes) | your Zotero user or group library id, **numeric** (e.g. `"1234567"`) |
| `default_collection` | no (default `"mem"`) | collection new items are filed into when the ingest payload doesn't specify one |
| `pdf_attachment_backend` | no (default `"zotero"`) | where the attached PDF copy is stored: `"zotero"` or `"webdav"` |
| `webdav_url_env` | for WebDAV | environment variable with the same parent WebDAV URL configured in Zotero; `/zotero` is appended when absent |
| `webdav_username_env` | for WebDAV | environment variable with the WebDAV username |
| `webdav_password_env` | for WebDAV | environment variable with the WebDAV password or app password |
| `webdav_auth` | no (default `"basic"`) | `"basic"` or `"digest"` |

**The library id is numeric.** It is shown at
[zotero.org/settings/keys](https://www.zotero.org/settings/keys) as *"Your
userID for use in API calls"* (a group's id is the number in its group URL).
Your Zotero *username* sits next to it on that page and is not a library id;
filing with it produces only opaque `400`s, so a non-numeric value is rejected
as a misconfiguration up front. Create the key with **library read/write**
access — the plugin creates items, attachments, and collections.

WebDAV attachment syncing is supported by Zotero only for personal libraries;
group-library attachments must use Zotero File Storage. Credentials are never
stored in `config.toml`.

When Zotero rejects a filing job with a client error (`403` from an invalid or
read-only key, `404` from a library the key cannot see, `400` from a malformed
request), the job fails on its first attempt with the diagnostic preserved in
`mem jobs show <id>` — replaying it would only produce the same answer. Server
errors, rate limits, and network failures keep normal retry-with-backoff, and
`mem jobs retry <id>` re-runs a job once the config is fixed.

Each plugin's own README (`plugins/mem-notion`, `plugins/mem-paper`,
`plugins/mem-zotero`) carries its test-gating details and development notes.
