---
name: research-init
description: Bootstrap a NEW research project repository from scratch with the standard stack — pixi, hydra configs/, packaged src/<package>/ layout, scripts/ as thin entrypoints, notebooks/, tests/, launch/ for local and Slurm runs, per-module CLAUDE.md/AGENTS.md — and bind it to mem from the first commit via .mem.yaml. Trigger ONLY when the user clearly wants a brand-new repository — "spin up a new project", "init a research repo", "create a new ML project", "starter template for [a paper/thesis/idea]", scaffolding a fresh codebase, or working in an empty directory that obviously needs a project. Do NOT trigger when the user wants to try a new idea, experiment, or research direction inside an existing project — that's a new branch plus `research-ideate`, not a new repo. If unsure, ask before scaffolding anything.
---

# research-init — Bootstrap a New Research Project

Scaffolds a research-grade repository in an opinionated layout — pixi, hydra
configs, packaged `src/`, launch scripts — and binds it to mem from the first
commit, so `research-ideate`, `research-add-paper`, `research-run-experiment`,
and `research-write-paper` all work against it immediately. See `../README.md`
for the pipeline map.

**Delegation:** no — mechanical file writing.

## Decision flow

0. **Confirm a new repo is actually what's wanted.** Check `pwd`, `ls -A`, and
   git state (`git rev-parse --show-toplevel`, `git status -s`).
   - **Empty directory** (nothing, or only `.git/` and maybe a stub
     `README.md`/`.gitignore`): proceed to scaffold here.
   - **Inside an existing project** (any of: `pixi.toml`, `pyproject.toml`,
     `src/`, `CLAUDE.md`/`AGENTS.md`, non-trivial `git log`): this skill is
     almost certainly the wrong tool. Stop and clarify — the user most likely
     wants a new idea or direction *within this repo*, which means a branch, a
     `docs/experiments/<area>/YYYY-MM-DD-<question>.md` entry, and
     `research-ideate` for the framing. Only scaffold a new repo if the user
     explicitly confirms a separate repository is wanted — and even then,
     create it as a sibling directory, never inside the existing one.
   - **Ambiguous** (an empty-ish directory inside a parent that looks like a
     workspace): ask before scaffolding.
1. **Interview** (see below). Group related questions, use sensible defaults,
   skip anything already volunteered. If your harness has a structured
   multiple-choice prompt, use it; otherwise ask in plain text. Don't ask more
   than ~3 questions at once, and stop prompting once the user says "just use
   defaults."
2. **Create the GitHub repo** (if requested):
   `gh repo create <name> --<public|private> --source=. --remote=origin`. Only
   push after the initial commit and the user's confirmation.
3. **Generate the scaffold.** Python by default; C++/CUDA only if explicitly
   requested.
4. **Bind the repo to mem.** Write `.mem.yaml`, then create the project
   entity. See "Binding to mem" below.
5. **Wire `CLAUDE.md` and `AGENTS.md`** (root and per-module), pointing at the
   research pipeline and naming the mem project key.
6. **Install the skill pack** into the new repo and print the command used.
7. **Initial commit + first push.** Run `pixi install` (or the equivalent
   build step) first and fix any failure before declaring success — don't
   paper over it with `--frozen` or by deleting the lockfile.
8. **Offer next steps**: ingesting seed papers via `research-add-paper`,
   framing the first problem via `research-ideate`, setting `WANDB_PROJECT`,
   running the local smoke test.

## Interview — key design decisions

Always ask these (with defaults). Skip a question already answered in the
user's prompt.

### Block 1 — Project identity
- **Project name** (repo name and Python package name; convert to
  `snake_case` for the package). Default: derive from the description.
- **One-line description** (README, pyproject, GitHub repo description).
- **GitHub**: create a remote? If yes, public/private? Owner (user vs. org)?

### Block 2 — Stack
- **Language**: Python (default), C++/CUDA, or mixed (Python + CUDA extension).
- **Deep learning framework** (if Python ML): PyTorch (default), JAX, none.
- **Experiment tracking**: W&B (default), TensorBoard only, none. If W&B, what
  project name?
- **Cluster usage**: will this run on a Slurm cluster? If yes, generate
  `launch/slurm.sh` with clearly marked placeholders and point the user at
  `research-compute` for the site-configured version.

### Block 3 — mem binding
- **mem project key**: default the project name.
- **mem server URL**: default `http://127.0.0.1:6363` (local). Ask only if the
  user has a shared/remote server.
- **Auth**: only relevant for a non-loopback server — ask which environment
  variable holds the token (default `MEM_TOKEN`) and tell the user to export
  it themselves; this skill never writes a token value to disk.

### Block 4 — Project-specific decisions
These depend on the actual research. Examples — adapt to the domain:
- For ML: dataset location, model size class (affects default multi-GPU
  configs), whether DDP/FSDP is needed.
- For systems/CUDA: target GPU arch (`sm_80`, `sm_90`, …), kernel-vs-library
  focus.
- For theory/empirical-only: property-based vs. example-based tests by
  default.
- For papers-driven projects: 1–3 seed papers to ingest immediately via
  `research-add-paper` once the repo exists (not written as local files —
  they land in mem).

## Python project layout (default)

Generate exactly this skeleton, adjusting names. Use the `pixi` toolchain —
assume it's installed (if `pixi --version` fails, point the user at
`https://pixi.sh/` and stop). Pixi owns the environment: conda + PyPI deps,
features/environments (e.g. separate `gpu`/`tpu`/`cpu` variants), and tasks as
a make/just replacement.

```
<project_name>/
├── .github/workflows/ci.yml          # only if user wants CI; otherwise skip
├── .gitignore
├── .mem.yaml                         # binds this repo to its mem project
├── AGENTS.md                         # identical content to CLAUDE.md
├── CLAUDE.md
├── LICENSE                           # ask user; default MIT
├── README.md
├── pixi.toml                         # env / deps / features / tasks
├── pixi.lock                         # produced by `pixi install`
├── configs/                          # hydra config tree
│   ├── config.yaml                   # root config
│   ├── data/default.yaml
│   ├── model/default.yaml
│   ├── training/default.yaml
│   └── launcher/                     # optional: hydra launcher configs
│       ├── local.yaml
│       └── slurm.yaml
├── docs/
│   ├── README.md                     # explains docs/ layout + the "write it down" rule
│   ├── bugs/                         # long-running debugging logs
│   │   └── README.md
│   └── experiments/                  # research questions / experiment notes
│       └── README.md
├── launch/
│   ├── local.sh                      # quick local launch wrapper
│   └── slurm.sh                      # sbatch script (see research-compute)
├── notebooks/
│   └── README.md                     # "User experiments & exploration. Not for production code."
├── pyproject.toml                    # package metadata + tool config only
├── scripts/
│   ├── train.py                      # @hydra.main entrypoint
│   └── eval.py
├── src/
│   └── <package_name>/
│       ├── __init__.py               # exports __version__
│       ├── CLAUDE.md                 # required in every src subdirectory
│       ├── AGENTS.md                 # identical content
│       ├── data/
│       │   ├── __init__.py
│       │   ├── CLAUDE.md
│       │   └── AGENTS.md
│       ├── models/
│       │   ├── __init__.py
│       │   ├── CLAUDE.md
│       │   └── AGENTS.md
│       ├── training/
│       │   ├── __init__.py
│       │   ├── CLAUDE.md
│       │   └── AGENTS.md
│       └── utils/
│           ├── __init__.py
│           ├── CLAUDE.md
│           └── AGENTS.md
└── tests/
    ├── __init__.py
    └── test_smoke.py                 # imports the package, asserts version
```

There is no `docs/related_works/`. Papers live in mem now, added through
`research-add-paper` — pre-creating a local paper directory would just give
future sessions a second, competing place to write them.

### Why this shape

- **`src/` layout** prevents accidental imports of un-installed code and makes
  the package install behave the same in dev and CI.
- **Configs live in `configs/`, not in code.** Hydra resolves them at
  runtime; experiments are reproducible by changing YAML, not by editing
  scripts. This is a hard requirement for anything `research-run-experiment`
  drives.
- **`scripts/` are thin entrypoints.** Real logic lives in `src/<package>/`.
  Scripts orchestrate; they don't implement.
- **`launch/` separates *how to run* from *what to run*.** `train.py` doesn't
  know about Slurm; `launch/slurm.sh` does.
- **`notebooks/` is for the user, not the agent.** Don't dump production code
  there.
- **`.mem.yaml` binds every `mem` CLI call in this repo to the right project
  automatically** — no `--project` flag needed, and no risk of a stray write
  landing in the wrong project's memory.
- **`docs/bugs/` and `docs/experiments/`** exist to give a consistent place to
  write things down as work happens. The convention, enforced by
  `CLAUDE.md`/`AGENTS.md`:
  - Long-running debugging task → `docs/bugs/YYYY-MM-DD-<short-description>.md`
  - Research question / experiment / ablation idea →
    `docs/experiments/<area>/YYYY-MM-DD-<specific>.md`
  - Every subdirectory under `docs/` keeps a `README.md` with a one-line
    aggregate description at the top, then 1–2 sentence summaries for each
    file. Update the README every time a file is added or substantially
    changed.
  - The durable conclusion from either — a resolved bug's root cause, an
    experiment's outcome — also goes to mem via `research-memory` /
    `research-run-experiment`. `docs/` is the working log; mem is the system
    of record.
- **Every subdirectory under `src/<package>/` ships its own `CLAUDE.md` and
  `AGENTS.md`.** Most harnesses auto-load the nearest one when working inside
  a module. Same one-line-description-plus-per-file-summary shape as the docs
  READMEs, plus local conventions (naming, allowed dependencies, gotchas).
  Update in the same change as the code.

### Generating the files

Use the templates in `templates/` (see `templates/README.md` for the file
list and substitution map). For each template: read it, substitute the
project-specific tokens (`{{project_name}}`, `{{package_name}}`,
`{{description}}`, `{{mem_url}}`, etc.), and write it to the target location.
`claude.md` and `module_claude.md` are each written twice — once as
`CLAUDE.md`, once as `AGENTS.md` — with identical content; see "Wiring
CLAUDE.md and AGENTS.md" below.

After writing all files, run:

```bash
pixi install                                                              # solves + installs the default env
pixi run python -c "import {{package_name}}; print({{package_name}}.__version__)"
pixi run test                                                             # smoke test
```

If `pixi install` fails, fix the failure before claiming success.

### Hydra config conventions

The root `configs/config.yaml` uses group composition (`defaults:` block with
`data`/`model`/`training` groups, plus `hydra.run.dir`/`hydra.sweep.dir` set to
`outputs/...`). `scripts/train.py` is a single-decorator `@hydra.main`
entrypoint with `config_path="../configs"` and `config_name="config"`. See
`templates/configs/config.yaml` and `templates/scripts/train.py` — copy as-is.

## C++/CUDA project layout

Only generate this if explicitly requested. Use CMake; mirror the Python
layout's spirit (clear src/include split, tests, docs, launch/).

```
<project_name>/
├── CMakeLists.txt
├── .mem.yaml
├── AGENTS.md
├── CLAUDE.md
├── README.md
├── .gitignore
├── include/<project_name>/           # public headers
├── src/                              # implementation (.cu, .cpp)
├── tests/                            # GoogleTest or Catch2
├── benchmarks/                       # google-benchmark or hand-rolled
├── scripts/                          # shell helpers, build wrappers
├── launch/
│   ├── local.sh
│   └── slurm.sh
└── third_party/                      # vendored deps (or use CPM/FetchContent)
```

Default CMake setup: `CMAKE_CXX_STANDARD 20`, `CMAKE_CUDA_STANDARD 17`, target
architectures from the user's answer (`sm_80` for A100, `sm_90` for H100,
etc.).

For mixed Python+CUDA extensions, use `scikit-build-core` as the
`pyproject.toml` build backend, then declare the package under
`[pypi-dependencies]` in `pixi.toml` with `{ path = ".", editable = true }`.
`pixi install` builds the extension as part of the editable install. Pin CUDA
toolkit via `cuda-version` in `[dependencies]` if a specific version is needed
reproducibly.

## Wiring CLAUDE.md and AGENTS.md

Copy `templates/claude.md`, substitute the tokens, and write the **same
content** to both `<project>/CLAUDE.md` and `<project>/AGENTS.md` — one set of
guidance behind two filenames, so whichever file a given harness auto-loads
carries the full briefing. Don't rewrite the content from scratch. The
template covers: working principles; layout; the research pipeline
(`research-memory`, `research-ideate`, `research-add-paper`,
`research-find-papers`, `research-run-experiment`, `research-compute`,
`research-write-paper`, `research-auto`, `research-audit`) by bare name; the
"writing things down" rule; the per-module `CLAUDE.md`/`AGENTS.md` rule; quick
commands; pixi conventions; code style, debugging, and pre-commit checklist;
the hydra-composition note.

Do the same per module with `templates/module_claude.md`, writing identical
content to `src/<package>/<module>/CLAUDE.md` and `.../AGENTS.md`.

Also copy `templates/examples.md` verbatim to `<project>/EXAMPLES.md` (no
token substitution) unless the user explicitly declines it.

If the user has unusual constraints (no cluster, no W&B), trim those sections
from the generated files — don't carry dead pointers.

## Launch scripts

`templates/launch/local.sh` (a tiny `exec pixi run python scripts/train.py
"$@"` wrapper) and `templates/launch/slurm.sh` (sbatch directives with
commented-out partition/account placeholders, then `srun pixi run python
...`) are ready to copy as-is. The slurm template is a *generic starting
point* — tell the user `research-compute` has the canonical, site-configured
version and to defer to it before submitting anything beyond a local smoke
test.

## Binding to mem

After the scaffold is written, before or alongside the initial commit:

1. Write `.mem.yaml` from `templates/mem.yaml` with the project key and mem
   URL from the interview.
2. Run `mem status` from the new repo root. If the server is unreachable,
   tell the user, leave `.mem.yaml` in place (so the binding is ready once the
   server is up), and skip step 3 — don't fabricate a project entity offline.
3. `mem project add <key> --title "<name>"` to create the project entity.

Report the resulting project id alongside the other entity/repo state at the
end.

## Installing the skill pack

Install the pack into the new repo and print the exact command used, so the
user has a record:

```bash
npx skills add <owner>/research-memory --all
```

Substitute the actual GitHub owner of this pack's repository — check its
`origin` remote, or ask if it isn't obvious.

## What not to do

- **Don't generate placeholder model/data code.** Empty `__init__.py` files
  plus the smoke test are enough. Over-scaffolding creates code-rot from day
  one.
- **Don't add CI by default.** Ask first.
- **Don't write a long README.** Ten lines is enough: title, one-paragraph
  description, install, run, pointer to `CLAUDE.md`/`AGENTS.md`.
- **Don't `git push` without confirmation**, especially to public repos.
- **Don't pre-create empty subdirectories** under `src/<package>/` like
  `data/`, `models/` if the project clearly doesn't need them yet.
- **Don't create `docs/related_works/`** or any local paper-summary directory.
  Papers go through `research-add-paper` into mem.
- **Don't skip the mem binding** even when the user seems eager to start
  coding — an unbound repo means every later skill in the pack has nothing to
  write to.

## Templates directory

`templates/` contains starter files with `{{token}}` placeholders. See
`templates/README.md` for the file list and substitution map. Keep new
templates minimal — the goal is "compiles and runs," not "feature-complete."

## Before you finish

- A `project` entity exists in mem and `.mem.yaml` names it (or, if the server
  was unreachable, `.mem.yaml` is written and the user knows to run `mem
  project add` themselves once it's back).
- `CLAUDE.md` and `AGENTS.md` exist at the repo root with identical content,
  both pointing at this pack.
- `pixi install` (or equivalent) succeeded and the smoke test passes.
- The skill pack is installed into the new repo, and the exact install command
  was printed to the user.
- If a GitHub remote was requested, the initial commit is pushed only after
  the user confirmed.
- Report: the repo path, the mem project id, the GitHub URL (if any), and the
  suggested next step (`research-add-paper` for seed papers,
  `research-ideate` for the first problem).
