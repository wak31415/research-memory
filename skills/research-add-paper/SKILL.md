---
name: research-add-paper
description: Ingest a paper into mem end to end — dedupe, run paper.ingest, finish its digest, resolve authoritative BibTeX (preferring the published venue over an arXiv preprint), record project relevance, and link it to what it supports. Use when asked to add, ingest, save, or cite a paper from an arXiv id, DOI, URL, or local PDF path. Do not use for a paper mem already holds that only needs its digest finished — that is `research-digest-paper` alone. Do not use for surveying or shortlisting candidate papers before deciding what to ingest — that is `research-find-papers`.
---

# Add a paper to mem

Literature stage of the pipeline; see `../README.md` for the pipeline map and
`research-memory` for write safety (revision guards, and why `--project` and
`--fields` need read-merge-write). Everything this skill produces lands in
mem — no `docs/related_works/*.md`, no `CLAUDE.md` edit, no local file at all.

**Delegation:** inherits `research-digest-paper`'s single analysis subagent for
the digest step. Ingestion polling, the dedup check, and BibTeX resolution stay
inline — each is short, sequential, and needs one consistent judgment across
sources rather than a parallel split.

## 1. Dedupe before ingesting

```
mem search "<title>"
mem list paper
```

`paper.ingest` also dedupes internally, in order, by DOI, then arXiv id, then
PDF hash — but checking first avoids running Marker (full PDF conversion)
pointlessly when a search would have caught it. If a clear duplicate exists,
use its paper id for the remaining steps instead of ingesting again; only add
what it is missing (digest, BibTeX, project membership, relevance, links).

## 2. Ingest

```
mem action invoke paper.ingest --input '{"source":"<arxiv-id|doi|url|path>"}'
mem --json jobs show <job-id>
```

Pass `project`, `tags`, or `authors` in the input when known — setting
`project` here avoids the membership merge in step 6. While the job's status
is `queued` or `running`, keep polling the same job. If it fails, report the
failure and suggest `mem jobs retry <job-id>`; do not re-invoke with a new
payload. On success, take `paper_id`, `digest_status`, and `next_action` from
`result`.

## 3. Finish the digest

Branch on `digest_status`:

- `action_required` — run `research-digest-paper` against `paper_id` (the
  job's `next_action` already names it). Delegate to one analysis subagent if
  your harness supports it, otherwise let `research-digest-paper` produce the
  digest inline as it directs.
- `queued` — poll `result.digest_job_id` the same way as step 2, then re-read
  the paper.
- `complete` or `disabled` — continue immediately. `disabled` means this vault
  has no digest configured, not a failure.
- `failed` — report the failure and ask whether to retry the digest job or
  proceed without one; do not silently continue as if it succeeded.

## 4. Resolve authoritative BibTeX

Run this after the digest, so the publisher and code links the digest surfaced
are available as input. Preference order, because arXiv's own BibTeX usually
omits the published venue:

1. **DBLP** — fetch `https://dblp.org/search/publ/api?q=<title>&format=json`,
   match a hit by title and authors, take its `info.url`, then fetch that URL
   with `.bib` appended. When DBLP lists both a `CoRR` record and a
   conference/journal record for the same work, take the non-CoRR one — that
   is the entire point of preferring DBLP.
2. **Crossref by DOI** —
   `https://api.crossref.org/works/<doi>/transform/application/x-bibtex`, when
   the paper carries a DOI.
3. **Publisher or author page** — links the digest already found; official
   code repositories often carry a "please cite" block.
4. **arXiv** — `https://arxiv.org/bibtex/<id>`, fallback only. Record that the
   venue is unconfirmed so it can be upgraded later.

Do not use Google Scholar: it blocks aggressively at any volume and exposes no
stable BibTeX endpoint.

Take the citation key from the winning entry (the text before the first comma
inside the outermost braces, e.g. `DBLP:conf/nips/VaswaniSPUJGKP17`) and the
venue from `booktitle`/`journal` when present. Merge into the existing `paper`
table — it already holds `doi`, `arxiv_id`, `pdf_sha256`, `source_url`, and
`digest_status`, and replacing it wholesale would discard those:

```
mem --json read <paper-id>
mem save --id <paper-id> --if-revision <revision> \
  --fields '{"paper":{...existing paper table..., "bibtex":"<entry>", "citation_key":"<key>", "venue":"<venue-or-null>", "venue_confirmed":<false-only-for-the-arxiv-fallback>}}'
```

## 5. Record project relevance

Append a short section to the paper body: what it supplies (method, baseline,
dataset, or negative result), which problem(s) or hypothesis(es) it touches,
and what it leaves open.

```
mem save --id <paper-id> --append -m "## Relevance to <project>

<what it supplies, what it touches, what's open>"
```

Append is blind — it cannot carry `--if-revision`, `--fields`, or status
changes — which is what makes it safe to run right after the BibTeX write
without re-reading the revision.

## 6. Add project membership

Skip this if `project` was already set at ingest time. Otherwise, `--project`
replaces the whole membership list, so read, merge, and write the full list:

```
mem --json read <paper-id>
mem save --id <paper-id> --project <existing-project-1> --project <existing-project-2> --project <new-project> --if-revision <revision>
```

## 7. Link it in

```
mem link <paper-id> <problem-or-hypothesis-or-experiment-id> --type references|based-on
```

The paper is the link source, which is what keeps parallel ingestion of
different papers against the same target collision-free.

## 8. Surface gaps

When the paper exposes a real gap for this project that nothing in mem
captures yet, save a `problem` and link it back:

```
mem save --category problem --title "<gap>" --status open -m "<framing>"
mem link <problem-id> <paper-id> --type relates-to
```

## Before you finish

- The `paper` entity has a complete digest, `paper.bibtex`, and
  `paper.citation_key`.
- It carries project membership, a relevance section, and at least one typed
  link.
- Report the paper id, its BibTeX source (DBLP, Crossref, publisher, or arXiv
  fallback), and every entity id created or linked.
