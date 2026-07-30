# Templates

Starter files for `research-init`. All `{{token}}` placeholders are substituted at scaffold time.

## Substitution tokens

| Token | Example | Notes |
|---|---|---|
| `{{project_name}}` | `kernel-router` | Repo name, kebab-case. Also used as the mem project key. |
| `{{package_name}}` | `kernel_router` | Python identifier, snake_case. |
| `{{description}}` | `Routing CUDA kernel selection at runtime.` | One line, no trailing period needed. |
| `{{python_version}}` | `3.12` | Declared in `pixi.toml` under `[dependencies] python`. |
| `{{python_version_nodot}}` | `312` | Used in `pyproject.toml`'s `tool.ruff.target-version` (e.g. `py312`). |
| `{{author_name}}` | `William Koch` | From `git config user.name`. |
| `{{author_email}}` | `mail@william-koch.com` | From `git config user.email`. |
| `{{wandb_project}}` | `kernel-router` | Empty string disables W&B sections. |
| `{{license}}` | `MIT` | Copied into `LICENSE`. |
| `{{year}}` | `2026` | Current year, for the license file. |
| `{{mem_url}}` | `http://127.0.0.1:6363` | mem server URL for `.mem.yaml`; default is local. |
| `{{mem_token_env}}` | `MEM_TOKEN` | Env var name mem reads a token from; harmless if unset for local servers. |

## File list

- `pixi.toml` — env / deps / features / environments / tasks
- `pyproject.toml.tmpl` — package metadata + tool config only, no runtime
  deps (renames to `pyproject.toml` on copy; kept as `.tmpl` here so this
  repo's own `ruff check .` doesn't try to parse its placeholder
  `requires-python` as a real version)
- `gitignore` — Python + research outputs, including `.pixi/` (renames to `.gitignore` on copy)
- `mem.yaml` — binds the repo to its mem project (renames to `.mem.yaml` on copy)
- `README.md.tmpl` — short top-level readme (renames to `README.md` on copy)
- `claude.md` — copied to **both** `CLAUDE.md` and `AGENTS.md` at the repo
  root, unchanged — one set of content behind two filenames so every agent's
  auto-loaded context stays in sync
- `examples.md` — copied to `EXAMPLES.md`; worked examples for the four
  working principles in `claude.md`. No token substitution.
- `configs/` — root + group defaults for hydra
- `scripts/train.py`, `scripts/eval.py` — hydra entrypoints
- `launch/local.sh`, `launch/slurm.sh` — launch wrappers; `slurm.sh` is a
  generic starting point with placeholder partition/account lines, not a
  site-configured script — see `research-compute`
- `tests/test_smoke.py.tmpl` — import-and-version smoke test (renames to
  `test_smoke.py` on copy; kept as `.tmpl` here because its literal
  `import {{package_name}}` isn't valid Python until substituted)
- `package_init.py` — copied to `src/{{package_name}}/__init__.py`
- `module_claude.md` — copied to **both**
  `src/{{package_name}}/<module>/CLAUDE.md` and the matching `AGENTS.md` for
  each module subdirectory; `{{module_name}}` and
  `{{one_line_module_description}}` are substituted per module
- `notebooks_readme.md`, `docs_readme.md`, `bugs_readme.md`,
  `experiments_readme.md` — directory README stubs

There is no `related_works_readme.md` or `docs/related_works/` — papers live
in mem via `research-add-paper`, not as local Markdown.

Add templates only when they earn their keep. If something is two lines, just inline-write it from SKILL.md.
