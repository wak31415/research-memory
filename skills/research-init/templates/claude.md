# {{project_name}}

{{description}}

This file and `AGENTS.md` are identical — kept in sync so every agent working
in this repo gets the same briefing regardless of which file its harness
loads.

## Working principles

Behavioral guidelines to reduce common LLM coding mistakes. Bias toward caution
over speed; for trivial tasks, use judgment. Worked examples (what these
principles look like in real diffs) live in `EXAMPLES.md` — read it when a
principle below feels ambiguous.

### Think before coding

Don't assume. Don't hide confusion. Surface tradeoffs.

- State assumptions explicitly. If uncertain, ask.
- If multiple interpretations exist, present them — don't pick silently.
- If a simpler approach exists, say so. Push back when warranted.
- If something is unclear, stop. Name what's confusing. Ask.

### Simplicity first

Minimum code that solves the problem. Nothing speculative.

- No features beyond what was asked.
- No abstractions for single-use code.
- No "flexibility" or "configurability" that wasn't requested.
- No error handling for impossible scenarios.
- If you write 200 lines and it could be 50, rewrite it.

Ask: "Would a senior engineer say this is overcomplicated?" If yes, simplify.

### Surgical changes

Touch only what you must. Clean up only your own mess.

- Don't "improve" adjacent code, comments, or formatting.
- Don't refactor things that aren't broken.
- Match existing style, even if you'd do it differently.
- If you notice unrelated dead code, mention it — don't delete it.
- Remove imports/variables/functions that *your* changes made unused; leave
  pre-existing dead code alone unless asked.

Every changed line should trace directly to the user's request.

### Goal-driven execution

Define success criteria. Loop until verified.

- "Add validation" → "Write tests for invalid inputs, then make them pass"
- "Fix the bug" → "Write a test that reproduces it, then make it pass"
- "Refactor X" → "Ensure tests pass before and after"

For multi-step tasks, state a brief plan with a verification check per step.
Strong success criteria let you loop independently; weak criteria ("make it
work") force constant clarification.

## Layout

- `src/{{package_name}}/` — library code (the actual implementation)
- `scripts/` — entrypoints (`train.py`, `eval.py`); thin wrappers around library code
- `configs/` — Hydra configs; change these to change experiments, not the code
- `notebooks/` — user exploration; don't put production code here
- `launch/` — `local.sh` for local runs, `slurm.sh` for cluster runs
- `tests/` — pytest tests
- `docs/` — working notes (see "Writing things down" below)
  - `docs/bugs/` — long-running debugging logs
  - `docs/experiments/` — research questions and experiment working logs
- `.mem.yaml` — binds this repo to its mem project; every `mem` CLI call here
  resolves to it automatically

## Research memory and pipeline

This project's durable research state — problems, hypotheses, experiments,
papers, datasets — lives in mem, not in `docs/`. `.mem.yaml` names the
project; see `research-memory` for how to read and write it safely.

- **New research direction or open question** → `research-ideate`: turns it
  into a `problem`, candidate `hypothesis` entities, and triaged `experiment`
  proposals.
- **Adding a paper** → `research-add-paper` (ingest, digest, BibTeX, linking).
  Finding what to read next → `research-find-papers`.
- **Running an experiment** → `research-run-experiment` owns its status from
  `open` through `done`; it calls `research-compute` for submission mechanics.
  Never hand-edit an experiment's status.
- **Writing up results** → `research-write-paper` sets up the manuscript repo
  and generates every figure/table from mem experiment data.
- **Driving the whole loop** → `research-auto`. **Checking memory matches
  reality** → `research-audit`.

Don't write paper summaries or experiment conclusions by hand into `docs/` as
the system of record — mem is. `docs/` is the working log; see below.

## Cluster jobs

For batch scheduling — submission, partitions/accounts, queue monitoring,
the debug → smoke-job → batch progression — defer to `research-compute`.
`launch/slurm.sh` here is a generic starting point with placeholders, not the
canonical script.

## Writing things down

When you do non-trivial work, leave a trail in `docs/`. The convention:

- **Long-running debugging session** → `docs/bugs/YYYY-MM-DD-<short-slug>.md`.
  Log hypotheses, what you tried, what you observed, and the resolution.
  Update it as you go, not at the end.
- **Research question / experiment / ablation** →
  `docs/experiments/<general-area>/YYYY-MM-DD-<specific-question>.md`. State
  the question, the setup, the result, and what (if anything) it changes about
  the plan.
- **Every subdirectory under `docs/` keeps a `README.md`** with a one-line
  description of the area at the top, then 1–2 sentence summaries of each
  file. Update the README in the same change as the file. Stale READMEs are
  worse than none.
- **Every subdirectory under `src/{{package_name}}/` ships its own
  `CLAUDE.md`/`AGENTS.md` pair** — most harnesses load the nearest one
  automatically. Same shape as the docs READMEs: one-line aggregate
  description at the top, 1–2 sentence summary of each file/submodule, plus
  any local conventions (naming, allowed dependencies, gotchas). When you add
  or rename a file in a module, update that module's `CLAUDE.md`/`AGENTS.md`
  in the same change.
- **The durable conclusion goes to mem, not just `docs/`.** A resolved bug's
  root cause, a hypothesis's outcome, an experiment's result — record those
  through `research-memory` / `research-run-experiment` so they're searchable
  and linkable. `docs/` is the working log; mem is the system of record.

## Feature development

Build each new feature on its own **git worktree**, not in the main checkout. A
worktree gives the feature an isolated working directory and branch, so
in-progress work, long-running experiments, and the main tree never collide.
Keep worktrees under `.worktrees/` (gitignored) so the repo root stays clean:

- **Start a feature** on a new branch in its own worktree:
  `git worktree add .worktrees/<feature> -b <feature>`. Do the work there —
  commit as you go.
- **At the end of a session, commit and push** the worktree's branch. Nothing
  should be stranded in a local-only working tree overnight; pushed branches
  survive a lost machine and are visible to collaborators. Open a PR once it's
  ready to merge.
- **Prune worktrees you're done with.** Once a branch is merged — or the idea is
  abandoned and you're confident you won't return to it — remove the worktree to
  keep things tidy: `git worktree remove .worktrees/<feature>`. The commits live
  on the remote, so you can always re-check the branch out later. Don't remove a
  worktree that still has uncommitted or unpushed work.

## Quick commands

```bash
pixi install                                  # install / update deps
pixi run test                                 # tests
pixi run lint                                 # lint + check formatting
pixi run fmt                                  # format + autofix
bash launch/local.sh                          # local training run
sbatch launch/slurm.sh                        # cluster training run
pixi run python scripts/train.py model=foo    # hydra override
pixi shell                                    # activate env interactively
mem status                                    # check research-memory server
```

**Always use `pixi run`** (or `pixi shell`), not bare `python`. It guarantees
the right interpreter, deps, and platform configuration.

### Pixi conventions

- **Adding deps**: `pixi add <pkg>` for conda packages, `pixi add --pypi <pkg>`
  for PyPI. Both update `pixi.toml` and re-solve `pixi.lock` — keep them in sync,
  don't hand-edit `pixi.lock`.
- **Define commands as tasks**, not as one-off shell snippets. If you've typed
  the same `pixi run python ...` twice, add it to `[tasks]` in `pixi.toml` so
  it shows up in `pixi task list` and gets a name.
- **Multiple environments**: features compose into environments
  (`default`, `gpu`, `cpu`, `tpu`, …). Switch with `pixi shell -e <env>` for an
  interactive session, or `pixi run -e <env> <cmd>` for one-offs.
- **System requirements** (`[feature.<name>.system-requirements]`) pin glibc /
  CUDA version per feature. Use these on features that need a specific
  accelerator so the solver fails loudly when the host can't satisfy them,
  rather than silently picking incompatible wheels.
- **Wheels with strict manylinux baselines** sometimes can't be installed via
  `[pypi-dependencies]` (pixi's resolver is strict about baselines). Workaround:
  declare a task that `pip install`s the package inside the env after
  `pixi install`. Use this as a last resort — prefer real deps when possible.

## Conventions

### Project shape

- Configs over flags: experiments are reproducible by changing YAML, not editing scripts.
- `src/` layout: the package is installed (editable, via `pixi install`), so imports work the same in dev, tests, and CI.
- Keep `scripts/` thin: orchestration only; logic lives in `src/{{package_name}}/`.
- Runtime deps live in `pixi.toml`. `pyproject.toml` is just package metadata + tool config; don't duplicate dependency lists.

### Code style

- **Type annotations** are required on every public function (parameters and
  return). Use `Any` explicitly when something really is dynamic — don't leave it
  off and hope.
- **Functions fit on one screen** (~100 lines max). The reason isn't aesthetic:
  if a human or an LLM can't see the whole function at once, neither can reason
  about it well. Long functions during prototyping are fine; refactor on review.
- **No `print()` in library code.** Use `logging` (`logger = logging.getLogger(__name__)`).
  CLI entrypoints in `scripts/` may use `print` for user-facing output. Debug
  prints during development → either delete before committing, or convert to
  `logger.debug()`.
- **Error messages are precise, greppable, and actionable.** Include the
  relevant context — the missing key, the available options, the actual value
  you saw. "Path must be specified" is useless; "`vae_checkpoint_path` must be
  set in config (got keys: …)" lets the user fix it without a debugger.

### Debugging

- **Ground debugging in experimentation, not guesses.** Measure (timing,
  memory, intermediate shapes) instead of theorizing about what's slow or wrong.
- Profiling/timing/memory-logging code stays behind a `verbose` flag rather
  than getting deleted — useful next time, doesn't pollute normal runs.
- Long-running investigations → `docs/bugs/YYYY-MM-DD-<slug>.md` (see above).

### Before committing

- [ ] No stray debug `print()` statements
- [ ] Essential dev prints converted to `logger.debug()`
- [ ] Profiling/timing gated behind a verbose flag
- [ ] `pixi run lint` clean
- [ ] `pixi run test` passes

### Hydra composition

Avoid duplicated configs. Factor shared settings into a `train_base.yaml` and
have variants (e.g., `train_local.yaml`, `train_slurm.yaml`) override only what
differs. Same for dataset/model groups.
