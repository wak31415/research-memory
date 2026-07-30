# mem

mem is a portable semantic memory layer for research work. Read the full
design before making architectural decisions:

- Spec: `docs/superpowers/specs/2026-07-21-mem-v1-design.md`
- Roadmap: `docs/superpowers/plans/2026-07-21-mem-v1-roadmap.md`

## Workflow

- Package layout: `src/mem/`, tests in `tests/`. Python ≥3.12.
- Use `uv` for everything: `uv sync` to install/update the environment,
  `uv run pytest` to run tests, `uv run <tool>` for any other command that
  needs the project environment.
- Practice TDD: write a failing test before writing the code that makes it
  pass.
- Tests ship in the same PR as the code they cover — never land
  implementation without its tests.

## Agent skills

`skills/` holds the research-pipeline skill pack — the canonical files.
`.claude/skills/` and `.agents/skills/` are symlink farms pointing into it;
add a symlink to **both** whenever you add a skill. `skills/README.md` defines
the memory contract, the exit conditions, and the subagent policy every skill
must follow. `tests/test_skills_pack.py` enforces the mechanical parts.

The 200-line cap below does not constrain skill Markdown.

## PR size limit

Every PR is capped at **200 lines of code changed** (insertions + deletions,
`git diff --shortstat` against the PR base). This excludes lockfiles (e.g.
`uv.lock`), generated files, and prose docs (`*.md`). Keep PRs small and
reviewable; split work that would exceed the cap.
