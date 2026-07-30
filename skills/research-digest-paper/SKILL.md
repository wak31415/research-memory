---
name: research-digest-paper
description: Create and save a structured reimplementation digest for a paper already ingested by mem. Use when invoked with either a paper ID or a paper-ingest job ID, when a paper.ingest result reports digest_status action_required, or when asked to finish a subscription-mode paper digest without downloading or extracting the PDF again.
---

# Digest an ingested paper

Called by `research-add-paper` after ingestion, and standalone when a
`paper.ingest` result reports `digest_status: action_required`. See
`../README.md` for the pipeline map and `research-memory` for write safety.

**Delegation:** yes — one subagent reads the full Marker text and returns only
the digest. The paper is far larger than the answer, so this keeps the calling
context clean.

Use mem's stored Marker Markdown as the source of truth. Do not download the PDF,
run Marker, create a reference document, edit `CLAUDE.md`, or write any local file.

## Resolve the paper

Accept one supplied identifier.

- For a numeric job ID, run `mem --json jobs show <id>`. While its status is
  `queued` or `running`, wait briefly and poll that same job. If it fails, report
  the failure and suggest `mem jobs retry <id>`. When done, take
  `result.paper_id`.
- For a paper ID, use it directly. If uncertain, try `mem --json read <id>`
  before treating it as a job ID.

Do not proceed until the paper-ingest result contains `paper_id`.

## Wait for Marker output

Run:

```console
mem --json read <paper-id> --artifact full-text
```

The response must contain non-empty `text`. If ingestion is still active, keep
polling its job before retrying the artifact read. Never substitute a local PDF,
an arXiv download, or a new extraction.

## Generate one digest

Delegate to exactly one analysis subagent if your harness supports it; otherwise
produce the digest inline. Give it the paper ID and require it to read the
`full-text` artifact through mem. It may search public paper and code sources
when links or implementation details would improve accuracy, but it must not
inspect local or private codebases.

Require concise Markdown with:

1. contribution summary;
2. paper and code links;
3. algorithm overview;
4. rewritten pseudocode;
5. hyperparameters;
6. architecture;
7. training setup;
8. key results; and
9. reimplementation notes.

Tell the subagent not to invent missing details and to label uncertainty. Use
only its final Markdown as the digest.

## Save without files

Construct `{"paper_id":"<id>","digest":"<markdown>"}` as JSON and pipe it through
standard input:

```console
<json-producing-command> | mem action invoke paper.digest.save
```

Do not pass the digest as an unescaped shell interpolation. Confirm the action
returns the same `paper_id` and `digest_status: complete`. Re-running this
workflow replaces the marked digest region; it must not append a duplicate.

## Before you finish

- The paper's `digest_status` is `complete`.
- No local file was created and no PDF was downloaded.
- Report the paper ID and note anything the digest marked uncertain.
