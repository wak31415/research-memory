# Data

Exported experiment results that `scripts/make_figures.py` and
`scripts/make_tables.py` read — never edited by hand.

## Convention

- One export per mem experiment consumed by the paper, named
  `<mem-experiment-id>.json` (or `.csv` when a table format is more natural).
- Export by reading the experiment (and any linked runs) from mem —
  `mem --json read <experiment-id>` — and writing out exactly the fields the
  figure/table scripts need. Re-export after a `research-run-experiment` run
  moves to `done` with new results.
- Commit these exports. They're what makes a figure reproducible even if mem
  is temporarily unreachable — the generator script never talks to mem
  directly.

## Files

(none yet — add a one-line note here naming the source experiment as you add exports)
