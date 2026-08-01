# mem-notion

Pluggable Notion canonical-content and artifact providers for
[mem](../..), using Notion API version `2026-03-11`.

The plugin is local and unpublished. Install with `uv sync`.

Live tests require `NOTION_API_TOKEN` and `NOTION_PARENT_PAGE_ID` in `.env`, and
must be opted into with `MEM_NOTION_LIVE=1`. Secrets are loaded without being logged.

Canonical mem frontmatter is stored in managed Notion properties and is
reconstructed when pages are read; it is not shown in page content. The useful
properties are Title, Authors, Projects, Created, Tags, and an ordinary select
Status. Project pages have an immutable Project Key. Experiments also expose
Outcome, Est. GPU hours, and Est. impact. Internal round-trip properties such as
Mem ID, Project Keys, Updated, Writer, Source, Revision, Artifact Files, and Mem
Manifest remain schema-managed.

The provisioned default table view automatically hides Mem ID, Mem Manifest,
Project Keys, Revision, and Writer. Managed workspace views are tracked by
resource ID, so similarly named human-created views are never adopted. The
fields remain schema-managed for synchronization and can still be shown
manually in Notion.

With a Notion-backed server running, initialize or upgrade the workspace:

```bash
mem notion init
```

This creates the schema and repeatable dashboard-style Home/project views. Home
views use short attention-oriented names, hide their linked-database container
headings, keep item titles visible, and show only decision-relevant properties.

Schema apply creates missing structures and select options but does not rename,
delete, relocate, or change incompatible properties. Confirmed schema repair
retains old values under `Legacy …` names and performs resumable project
relation backfills.

Paper pages show the digest first. Marker full text is collapsed by default and
can be expanded or omitted with `[plugin.paper.page] full_text`. Figures are
real image blocks in a collapsed Figures section, while the source PDF, Marker
Markdown, block sidecar, and figure artifacts remain attached and indexed.

## Text artifacts are uploaded packed

Cloudflare's WAF sits in front of `file_uploads/{id}/send` and scores the raw
multipart body, and real scientific text trips its injection signatures routinely:
uploading the literal `x = Concat(a, b)` as a `.txt` returns a Cloudflare 403 block
page, and a Marker conversion of a real paper hits it reliably. Text-class
artifacts (Markdown, plain text, JSON/JSONL/NDJSON) are therefore uploaded as a
deflate-compressed single-entry `.zip` and unpacked transparently on read.
Compression is what does it — a *stored*, uncompressed zip of the same text is
still blocked. PDFs and images pass as they are, so Notion keeps previewing them,
and the JSON page-content APIs were never affected.

The visible consequence is that Artifact Files lists `full-text.zip` and
`mem.blocks.v1.zip` rather than `.txt`/`.json`; each archive holds one entry under
the artifact's own name. Reads through `ctx.artifacts.read`/`open` return the
original bytes either way, and text attachments written before this change are
still found and served exactly as they were stored.

## Cloudflare rejections are permanent, and named

`api.notion.com` sits behind Cloudflare, whose WAF can reject a request before
Notion ever sees it — it answers with an HTML block page rather than Notion's JSON
error envelope, so a bare `403 Forbidden` is misleading. The client detects that
case and raises `NotionBlockedError`, a `PermanentJobError` naming Cloudflare, the
endpoint, the block headline, and the `cf-ray` id (never the whole page). Because
the verdict is a function of the bytes sent, the job fails at once instead of
replaying identical bytes through its remaining attempts. Notion's own 4xx
responses are untouched, and a 429 is still retried with backoff.
