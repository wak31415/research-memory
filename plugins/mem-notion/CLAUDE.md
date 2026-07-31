# mem-notion

Notion canonical storage and artifact providers for `mem` (`../..`).

## Workflow

- Python ≥3.12; use `uv` for dependency management, tests, and tools.
- Package code lives in `src/mem_notion/`; tests live in `tests/`.
- Practice TDD and commit tests with the implementation they cover.
- Never print credential values. Live tests load `.env` programmatically and are skipped
  unless explicitly enabled.
- Live fixtures use unique prefixes and archive only IDs recorded as created by that run.
- Keep commits under 200 changed code lines, excluding lockfiles and Markdown.
