# Templates

Starter files for `research-write-paper`. `{{token}}` placeholders are
substituted when the manuscript repo is created; everything else is copied
as-is.

## Substitution tokens

| Token | Example | Notes |
|---|---|---|
| `{{paper_title}}` | `Routing CUDA Kernel Selection at Runtime` | Working title; update as it firms up. |
| `{{authors}}` | `Jane Doe \and John Smith` | LaTeX `\author` content. |
| `{{venue}}` | `NeurIPS 2026` | From the venue/deadline step. |
| `{{deadline}}` | `2026-05-15` | ISO date. |
| `{{overleaf_url}}` | `https://overleaf.com/project/...` | Filled in after GitHub sync is set up; leave blank until then. |

## File list

- `Makefile` — `latexmk`-based build; also drives figure/table regeneration.
- `main.tex.tmpl` — skeleton with a placeholder `\documentclass`. **Replace the
  preamble with the venue's official current-year author-kit template before
  writing content** — this file is a structural starting point, not a style
  file.
- `sections/*.tex` — one stub per conventional section
  (abstract, introduction, related_work, method, experiments, conclusion).
  Add, remove, or rename to fit the paper; `main.tex` just needs its
  `\input{}` list to match.
- `scripts/make_figures.py`, `scripts/make_tables.py` — stubs establishing the
  pattern: one function per figure/table, each naming the mem experiment
  id(s) it reads from `data/`. Do not skip this structure even for a single
  figure.
- `data/README.md` — convention for exported experiment data.
- `refs.bib` — starts empty; assembled from `paper.bibtex` fields already
  stored by `research-add-paper`, never hand-typed.
- `gitignore` — LaTeX build artifacts (renames to `.gitignore` on copy).
- `README.md.tmpl` — short top-level readme (renames to `README.md` on copy).

Figures and tables themselves are never templated — they're generated fresh
by the scripts above, every time.
