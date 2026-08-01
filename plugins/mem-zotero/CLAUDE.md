# mem-zotero

mem-zotero is a first-party plugin for `mem` (`../..`): it files
papers into Zotero (dedupe by DOI/arXiv id, attach PDF, collection) on the
`paper.ingested` event. Read mem's plugin contract before making
architectural decisions:

- Plugin contract: `../../docs/superpowers/specs/2026-07-21-mem-v1-design.md`
  §12 (mem-zotero)

## Workflow

- Package layout: `src/mem_zotero/`, tests in `tests/`. Python ≥3.12.
- Use `uv` for everything: `uv sync` to install/update the environment,
  `uv run pytest` to run tests, `uv run <tool>` for any other command that
  needs the project environment.
- Practice TDD: write a failing test before writing the code that makes it
  pass.
- Tests ship in the same commit as the code they cover — never land
  implementation without its tests.

## PR size limit

Every PR/commit is capped at **200 lines of code changed** (insertions +
deletions, `git diff --shortstat`). This excludes lockfiles (e.g. `uv.lock`),
generated files, and prose docs (`*.md`). Keep changes small and reviewable;
split work that would exceed the cap.
