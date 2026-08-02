# Docs

Working notes and durable documentation. Anything you discover that isn't
visible in the code itself goes here, so future-you (and future agent
sessions) don't have to rediscover it.

## Subdirectories

- `bugs/` — long-running debugging logs, one file per investigation.
- `experiments/` — research questions, experiments, ablations, and their
  working logs.

Papers do not live here. Add and track them in mem via `research-add-paper`.

## Conventions

- File naming for new entries: `YYYY-MM-DD-<short-slug>.md`.
- Every subdirectory has a `README.md` with a one-line description of the area
  at the top, followed by a 1–2 sentence summary of each file in the directory.
- When you add, rename, or substantially rewrite a file, update the directory's
  README in the same change. Stale READMEs are worse than no READMEs.
- These files are the working log. The durable conclusion — a resolved bug's
  root cause, an experiment's outcome — also goes to mem (see
  `research-memory`), because that is what search, linking, and future agents
  actually query. Docs and mem should agree; if they diverge, mem wins.
