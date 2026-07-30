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
vlm = false

[plugin.paper.page]
full_text = "collapsed" # collapsed | expanded | omit

[plugin.paper.digest]
mode = "none"           # none | subscription | api
provider = "openai"     # openai | anthropic
execution = "call"      # call | agent
model = "gpt-5"
# api_key_env defaults to OPENAI_API_KEY or ANTHROPIC_API_KEY
```

Marker VLM is off in both fast and accurate modes unless configuration or the
per-ingest `vlm` input explicitly enables it. Digest mode `none` keeps ingestion
fully non-AI. `subscription` returns `research-digest-paper <paper-id>` after
artifacts are readable. `api` validates its provider, model, and key before conversion,
then queues `paper.digest.generate` after artifacts are attached. API digest
failure does not remove the ingested paper.

`execution = "call"` sends only Marker Markdown to the provider.
`execution = "agent"` also enables the provider's hosted public web search; it
does not inspect local or private repositories. The older `summary_agent` input
is retained for compatibility and is superseded by this digest pipeline.
