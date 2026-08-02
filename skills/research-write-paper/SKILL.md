---
name: research-write-paper
description: Set up and maintain a manuscript repository whose figures and tables are generated programmatically from mem experiment data, and keep it linked to the project's mem entity. Use when starting a paper, thesis chapter, or workshop submission from results already in mem; when finding or verifying a venue's current-year LaTeX template; when regenerating figures/tables after new experiment results land; when setting up Overleaf sync; or when assembling refs.bib from papers already added via research-add-paper. Do not use for drafting research direction or running the underlying experiments — that is `research-ideate` and `research-run-experiment`.
---

# research-write-paper — Set Up the Manuscript Repo

Writing stage of the pipeline; see `../README.md` for the pipeline map and
`research-memory` for write safety (revision guards, merge-not-replace).

**The rule that matters most, stated once here and enforced throughout:**
every figure and table in the manuscript is generated programmatically from
experiment data by a script checked into the repo. No pasted images, no
hand-typed numbers, ever. Each generator names the mem experiment id(s) it
draws from, so picking up new results after a rerun is one command.

**Delegation:** only for two bounded jobs — hunting down and verifying the
official current-year venue template (web-heavy), and reviewing a drafted
section against the results actually in mem (needs eyes that didn't write the
section). Never delegate one agent per section — parallel section drafts read
like they were written by four people, because they were; drafting stays in
the main thread for a consistent voice.

## 1. Determine venue and template

Get the venue and deadline from the user or the linked `project` entity's
existing `manuscript.venue`/`manuscript.deadline` if this is a rerun. Then
find the venue's **official current-year author-kit page** — not a cached
style file from a prior year, not a community mirror — and verify the year
printed in it matches. Delegate this search to a subagent if your harness
supports it; it should return only the template's source URL, the confirmed
year, and the download/clone command, not the raw page contents.

## 2. Create the repository

```bash
gh repo create <name> --private --source=. --remote=origin
```

Private by default. Confirm with the user before the first push, same as any
new repo — this one especially, since it may contain unpublished results.

## 3. Repo structure

```
<manuscript-repo>/
├── main.tex
├── sections/
│   ├── abstract.tex
│   ├── introduction.tex
│   ├── related_work.tex
│   ├── method.tex
│   ├── experiments.tex
│   └── conclusion.tex
├── figures/                # generated only — see step 4
├── tables/                 # generated only — see step 4
├── data/                   # exported experiment results — see step 4
├── scripts/
│   ├── make_figures.py
│   └── make_tables.py
├── refs.bib                 # assembled — see step 5
├── Makefile                 # latexmk-based; see templates/Makefile
├── .gitignore
└── README.md
```

Copy from `templates/` (see `templates/README.md` for the substitution map),
then replace `main.tex`'s placeholder `\documentclass` and preamble with the
venue's actual template from step 1 before writing any content.

## 4. Generate every figure and table from data

`data/` holds experiment results exported from mem — one file per experiment
consumed, named by its mem experiment id (see `templates/data/README.md`).
Export by reading the experiment (and any runs it links to) with `mem --json
read <experiment-id>` and writing out the fields the figure/table actually
needs; re-export whenever `research-run-experiment` moves a relevant
experiment to `done` with new results.

`scripts/make_figures.py` and `scripts/make_tables.py` read only from `data/`
— never from mem directly at plot time — so a build never blocks on mem being
reachable, and the export step is the one auditable place results enter the
paper. One function per figure/table; its docstring names the mem experiment
id(s) it reads. `make figures` / `make tables` (or `make`) regenerates
everything; that is the whole point of the rule — a new result becomes a
current paper in one command, not a manual re-plot-and-re-paste cycle.

If asked to add a figure or table without backing experiment data in mem, say
so and point at `research-run-experiment` rather than inventing numbers or
accepting a pasted image.

## 5. Assemble refs.bib

Every citation's BibTeX already exists on its mem `paper` entity —
`research-add-paper` stores it as `paper.bibtex` (step 4 of that skill,
preferring the published venue over the arXiv preprint). For each paper
referenced by the manuscript:

```bash
mem --json read <paper-id>
```

Take `paper.bibtex` and append the entry to `refs.bib`, keyed by
`paper.citation_key`. Do not hand-type or paraphrase an entry — if a paper
lacks `paper.bibtex`, that is a gap in `research-add-paper`'s work on it, not
something to patch locally.

## 6. Set up Overleaf sync

This is a user action: Overleaf's GitHub sync needs the user's Overleaf
account and repo authorization, so print the steps rather than attempting
them.

1. In Overleaf: New Project → Import from GitHub, select the repo from step 2.
2. Confirm the sync direction (GitHub → Overleaf, or bidirectional) with the
   user.
3. Ask the user for the resulting Overleaf project URL once sync is live, and
   record it in step 7.

Skip this step if the user doesn't use Overleaf; both `overleaf_url` fields
in step 7 stay unset.

## 7. Record on the project entity

Manuscripts reuse the existing `project` entity — there is no separate
manuscript category. Read, merge into any existing `manuscript` table, and
save with the revision just read:

```bash
mem --json read <project-id>
mem save --id <project-id> --if-revision <rev> \
  --fields '{"manuscript":{"latex_repo":"<repo-url>","overleaf_url":"<url-or-omit>","venue":"<venue>","deadline":"<deadline>"}}'
```

`--fields` replaces the whole `manuscript` table, not just the keys named —
spread the table read in the first call before adding or updating a key, the
same read-merge-write pattern as any other `--fields` write (see
`research-memory`). Both URLs are optional; a rerun that only adds
`overleaf_url` must still carry forward `latex_repo`, `venue`, and
`deadline` from the existing table.

## 8. Link citations

For every `\cite{}` in the manuscript, its paper must exist in mem and be
linked to the project:

```bash
mem link <project-id> <paper-id> --type references
```

If a cited paper has no mem entity yet, run `research-add-paper` on it first
— don't add a bare BibTeX entry without the entity behind it, or the citation
becomes untracked the moment someone asks "why did we cite this."

## Before you finish

- The `project` entity carries a `manuscript` table with at least `latex_repo`
  and `venue` set (and `overleaf_url`/`deadline` when applicable), merged
  rather than overwritten.
- Every `\cite{}` in the manuscript has a corresponding mem `paper` entity
  linked `references` from the project.
- Every figure and table traces to a script in `scripts/` and named mem
  experiment id(s) — none pasted or hand-typed.
- `make` builds `main.pdf` cleanly.
- Report: the repo URL, the Overleaf URL if set, and the entity ids touched.
