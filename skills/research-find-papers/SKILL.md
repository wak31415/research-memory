---
name: research-find-papers
description: Expand the citation graph from a seed paper — citations, references, and recommendations — and triage candidates against the project's open problems and hypotheses already in mem. Use when asked to find related work, run a literature sweep, find what cites or is cited by a paper, or find what to read next for an open research problem. Hands only clearly relevant hits to `research-add-paper`; never ingests a paper itself. Do not use once the papers to ingest are already decided — go straight to `research-add-paper`. Do not use to re-sweep a seed that already carries a recent dated sweep note for the same problem.
---

# Find related papers from a seed

Literature stage of the pipeline, upstream of `research-add-paper`; see
`../README.md` for the pipeline map and `research-memory` for write safety. No
integration ships for this in mem itself — every source here is a public web
API, and results are triaged, not ingested.

**Delegation:** yes, when the sweep is broad — one subagent per branch
(citations, references, recommendations, or an extra seed), each returning a
compact, self-contained triaged shortlist with reasons. A single seed's
citations alone is small enough to do inline. Delegate to subagents if your
harness supports it; otherwise work each branch inline, one after another.

## Resolve the seed

Accept either a mem `paper` entity (id or slug) or a raw identifier (arXiv id,
DOI, URL). For a mem entity, read it first to recover the identifiers and
title needed for the graph lookup:

```
mem --json read <seed-id>
```

Use its `paper.arxiv_id` or `paper.doi` to build a Semantic Scholar external
id: `ARXIV:<id>` or `DOI:<doi>`.

## Gather candidates

Query the Semantic Scholar Graph API, respecting its unauthenticated rate
limit — batch fields into one request per endpoint rather than issuing one
call per candidate:

```
https://api.semanticscholar.org/graph/v1/paper/<ARXIV:id|DOI:id>/citations?fields=title,year,abstract,externalIds,citationCount
https://api.semanticscholar.org/graph/v1/paper/<ARXIV:id|DOI:id>/references?fields=title,year,abstract,externalIds,citationCount
https://api.semanticscholar.org/recommendations/v1/papers/forpaper/<id>
```

Use DBLP and arXiv listings as secondary sources when Semantic Scholar is thin
or unavailable for a given identifier.

## Triage

Read the project's open work before ranking anything:

```
mem list problem --status open
mem list hypothesis
```

Skip any hypothesis already `refuted`. Produce a ranked shortlist against
these — each candidate with a one-line reason tying it to a specific problem
or hypothesis (a baseline, a `based-on` candidate for a direction, a method
that closes a stated gap). Drop candidates with no such tie rather than
padding the list.

## Hand off deliberately

Ingesting a paper is expensive — it runs full PDF conversion. Hand only
clearly relevant hits to `research-add-paper`, one at a time or batched as that
skill allows. When the shortlist runs past a handful, ask before ingesting all
of it; ingest only what gets approved.

## Record the sweep

Whether or not anything gets ingested, append a dated note to the seed paper
listing every candidate considered — kept and rejected, each with its reason.
This is what keeps the sweep from being redone next time:

```
mem save --id <seed-id> --append -m "## Related-work sweep <date>

- kept: <title> (<external-id>) — <reason>
- rejected: <title> (<external-id>) — <reason>
..."
```

If the seed has no mem entity yet (a raw identifier only), there is nothing to
attach the note to — skip this step, or run `research-add-paper` on the seed
first if it is worth keeping in memory.

## Before you finish

- If the seed exists in mem, it carries a dated sweep note listing every
  candidate considered, kept or rejected, with reasons.
- Nothing was ingested directly by this skill; approved candidates were handed
  to `research-add-paper`.
- Report the seed, the shortlist with its reasons, and what was or was not
  handed off for ingestion.
