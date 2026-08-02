# mem-paper

Paper ingestion for [mem](../..). The `paper.ingest` job action
accepts local PDFs, HTTPS URLs, arXiv identifiers/URLs, and DOI identifiers.
It resolves metadata, runs Marker in an isolated process, stores the source
PDF, Markdown, figures, and `mem.blocks.v1` sidecar in the configured artifact
store, and creates or updates a paper entity.

Marker is intentionally optional for lightweight plugin development:

```console
uv sync --extra marker
```

Real Marker tests are gated behind `MEM_PAPER_REAL_MARKER=1`.

## Configuration

```toml
[plugin.paper.marker]
# mode = "balanced"     # fast | balanced; unset = Marker's device default
# vlm  = true           # shorthand for mode: true -> balanced, false -> fast
ocr = false

[plugin.paper.page]
full_text = "collapsed" # collapsed | expanded | omit

[plugin.paper.digest]
mode = "none"           # none | subscription | api
provider = "openai"     # openai | anthropic
execution = "call"      # call | agent
model = "gpt-5"
# api_key_env defaults to OPENAI_API_KEY or ANTHROPIC_API_KEY
```

### Marker conversion mode

Marker 2.0 has two layout/OCR modes, both fully local:

- `balanced` — Marker's **local VLM** layout model plus full-page OCR. Highest
  quality; wants a CUDA GPU. This is what "VLM" means here.
- `fast` — lightweight CPU detectors for layout and tables, block-OCR only for
  garbled or empty content.

`mem-paper` never sets Marker's `use_llm`, so no ingestion path calls a cloud
LLM and no API key is ever required. (Before this contract, `vlm = true` mapped
to `use_llm` and pulled in Marker's default `GoogleGeminiService`; the stale
`accurate` mode is gone — use `balanced`.)

The mode is resolved from the first of these that is set:

1. per-ingest `marker_mode` (`"fast" | "balanced"`)
2. per-ingest `vlm` (`true` → `balanced`, `false` → `fast`)
3. `[plugin.paper.marker] mode`
4. `[plugin.paper.marker] vlm`

If none is set, `mem-paper` passes no mode and Marker picks by device:
`balanced` on CUDA, `fast` on CPU/MPS. Any other value is rejected with a
`MemError` before conversion starts.

### Digest

Digest mode `none` keeps ingestion fully non-AI. `subscription` returns
`research-digest-paper <paper-id>` after artifacts are readable. `api`
validates its provider, model, and key before conversion, then queues
`paper.digest.generate` after artifacts are attached. API digest failure does
not remove the ingested paper.

### Retries, duplicates, and what counts as ingested

A paper counts as **fully ingested** when its entity declares the whole core
artifact set — `source-pdf`, `full-text`, and `blocks`. Those three attach last,
after every figure, so their presence means nothing from the conversion was lost.

`paper.ingest` writes `paper.digest_status = "pending"` in the save that opens an
ingest and replaces it with the decided status (`disabled`, `action_required`,
`queued`, or `complete`) once the artifacts are attached. A `pending` paper is an
attempt that died mid-flight, never a finished one.

Re-running an ingest for a paper mem already holds (same DOI, arXiv id, or PDF
hash, without `force`):

- **Fully ingested** — no Marker run and no re-upload. The digest state is
  re-resolved against the digest config in force *now*, so a paper ingested under
  `mode = "none"` reports `action_required` (and its `next_action`) once the vault
  switches to `subscription`. An already-queued API digest is never queued twice.
- **Partial prior attempt** — the ingest resumes: it re-runs the conversion,
  re-uploads the artifacts (artifact-store writes are idempotent per ref), and
  finalizes the digest state exactly as a first-time ingest would. A digest already
  written into the body and any other `paper.*` keys (`bibtex`, `citation_key`,
  `venue`) survive the rewrite.

Every path emits `paper.ingested`, so consumers of that event must be idempotent
(mem-zotero's filing is: it checkpoints the Zotero item key on the paper entity
and skips attachments it already uploaded).

Marker OCR is off by default: `disable_ocr` is set unless configuration or the
per-ingest `ocr` input explicitly enables it. This keeps `paper.ingest` from
routing pages to Marker's `surya`-based OCR backend, which requires a local
inference backend (e.g. `llama.cpp` on macOS) that most installs won't have.
If a PDF is a genuine scan with no text layer, set `ocr = true` here or pass
`{"ocr": true}` per call — otherwise Marker will trust a nonexistent text
layer and silently emit empty or garbled content.

### Tables with OCR disabled

Marker's `TableProcessor` rebuilds a digital table from the PDF text layer and
scores the result. Below `min_recon_score` it *discards* the reconstruction and
re-OCRs the table crop instead — but `disable_ocr` returns early from that
fallback, so a rejected table ends up with **no body at all**. Its caption is a
separate block and survives, which is why a paper could keep "Table 2: The
Transformer achieves better BLEU scores…" while the BLEU numbers vanished from
`full-text` and `blocks` alike (`blocks` is derived from the same Markdown).

Marker's threshold defaults by mode — 0.75 in `balanced`, 0.5 in `fast` — and
the strict one assumes the OCR fallback exists. `mem-paper` therefore pins
`min_recon_score` to the fast-path floor whenever it disables OCR: with no
fallback to fall back to, the best available reconstruction beats nothing.
`disable_ocr` already routes layout through Marker's fast detector, so an
OCR-less run is on the fast path regardless of the requested mode. On
arXiv:1706.03762 (`mode = "balanced"`, `ocr = false`) this moves Marker from
1/4 to 4/4 reconstructed tables and restores Tables 1–3.

Reconstruction can still fail (a vector-drawn table, or no text layer at all).
`paper.ingest` therefore compares table captions against rendered table bodies
and returns the leftovers in its `warnings`, e.g. `Marker rendered no table body
for Table 1, Table 2: …`. Read those tables from the stored `source-pdf`.

`[plugin.paper.*]` config is snapshotted once when `mem serve` starts. Editing
it while the server is running (including in digest mode) has no effect until
the server is restarted.

`execution = "call"` sends only Marker Markdown to the provider.
`execution = "agent"` also enables the provider's hosted public web search; it
does not inspect local or private repositories. This digest pipeline is the only
path to a digest: the older `summary_agent` input has been removed, and passing
it to `paper.ingest` is ignored.
