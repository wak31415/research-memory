# mem

`mem` is a local-first semantic memory service for research projects. It keeps
the canonical record as readable Markdown in a directory you own, builds a
recreatable SQLite full-text/vector index, and exposes the same small verb set
through a CLI, HTTP API, and MCP server:

`save`, `search`, `list`, `read`, `edit`, `link`, and `forget`.

The vault may be an ordinary folder or an Obsidian vault. Notes remain editable
with normal tools and suitable for Git; `.mem/index.db` is derived state, while
`.mem/ops.db` stores durable operational state such as jobs and idempotency
records.

> **Status:** pre-1.0 and under active development. The core service, CLI,
> HTTP/MCP transports, hybrid search, artifact indexing, jobs, and plugin SDK
> are implemented and tested. The planned Marker (`mem-paper`) and Zotero
> (`mem-zotero`) integrations live in separate packages and are not included in
> this repository. Notion is available through the local `mem-notion` workspace
> plugin. Obsidian can use the Markdown vault directly or enable its derived
> Bases and dashboards with `storage.backend = "obsidian"`.

## Highlights

- Human-readable Markdown is canonical; databases can be rebuilt.
- Keyword search works in the base install; local or OpenAI-compatible
  embeddings add semantic search.
- Typed links connect problems, hypotheses, experiments, papers, and datasets.
- Revision guards and idempotency keys protect agent-driven writes.
- One service exposes HTTP, streamable HTTP MCP at `/mcp`, and a thin CLI.
- Python entry-point plugins can add actions, event handlers, jobs, categories,
  relations, and embedding providers.

## Requirements

- Python 3.12 or newer
- [`uv`](https://docs.astral.sh/uv/)
- Optional: Git for versioning the vault
- Optional: Obsidian for browsing and editing the vault

## Installation

For development from this checkout:

```bash
git clone <repository-url> research-memory
cd research-memory
uv sync
uv run pytest
uv run mem --help
```

Install the CLI from a checkout into an isolated `uv` tool environment:

```bash
uv tool install .
mem --help
```

For local semantic embeddings, include the heavier optional dependency:

```bash
uv sync --extra embed
# or, for a tool install from this checkout:
uv tool install '.[embed]'
```

Without that extra, the default local embedder is unavailable and the service
falls back to keyword-only search. This is safe and is reported as a warning.

## Quick start

Initialize a vault and start the service:

```bash
mkdir research-vault
mem init research-vault
mem serve --vault research-vault
```

In another terminal:

```bash
mem status
mem save --category hypothesis --title "Hierarchical memory improves recall" \
  --project pyramid-vidmem --status untested \
  -m "Test retrieval quality against a flat memory baseline."
mem search "hierarchical memory" --project pyramid-vidmem
mem list experiment --project pyramid-vidmem
```

Writes that can lose content — replace, `edit`, and `forget` — are
revision-guarded, so they take the revision `save` and `read` print:

```bash
mem read hierarchical-memory-improves-recall   # ... rev 8162e3da13d6
mem edit hierarchical-memory-improves-recall --replace "flat" "hierarchical" \
  --if-revision 8162e3da13d6
mem forget hierarchical-memory-improves-recall --if-revision <revision>
```

The full 64-character revision works too; anything shorter than the printed 12
characters, or a revision that is no longer current, is refused and writes
nothing.

`link` is guarded the same way on the server, but appending a link is
commutative on the source's link list, so the CLI fetches the source revision
for you and retries once if it loses a race:

```bash
mem link <experiment-id> <hypothesis-id> --type tests
mem link <experiment-id> <hypothesis-id> --type tests --remove
```

Pass `--if-revision` to make the guard explicit instead: a stale revision then
fails rather than retrying. Every failure prints its hint first and the error
last, so `mem ... | tail -1` is always the verdict.

`mem serve` binds to `127.0.0.1:6363` by default. Run it from a service manager
for long-lived use, and point clients at it with `MEM_URL`.

## Project context

Add `.mem.yaml` (or `.config/mem.yaml`) to a research repository so CLI calls
automatically use the right project:

```yaml
project: pyramid-vidmem
url: http://127.0.0.1:6363
token_env: MEM_TOKEN
```

Configuration precedence is:

1. `--url` and `--token`
2. `MEM_URL` and `MEM_TOKEN`
3. the nearest context file found by walking up from the current directory
4. `http://127.0.0.1:6363`

For safety, `MEM_TOKEN` is not sent to a URL supplied by a context file unless
that file explicitly names a `token_env` variable.

## Vault configuration

`mem init` creates `<vault>/.mem/config.toml`. The complete built-in shape is:

```toml
[vault]
link_style = "wikilink" # "wikilink" or "markdown"

[server]
host = "127.0.0.1"
port = 6363
token = "" # required before binding to a non-loopback address

[search]
# local:<sentence-transformers model>, openai:<model>, or "" for keyword-only
embedder = "local:bge-small-en-v1.5"

[relations]
suggested = ["addresses", "tests", "resolves", "based-on", "references", "relates-to"]
max_traversal_depth = 5

[categories.problem]
status = ["open", "resolved"]

[categories.bug]
status = ["open", "fixed"]

[categories.hypothesis]
folder = "hypotheses"
status = ["untested", "testing", "supported", "refuted"]

[categories.experiment]
dated = true

[categories.paper]
external = true

[categories.dataset]
external = true
```

Category tables support `folder`, `dated`, `external`, and an optional list of
allowed `status` values. Categories are declared-only: once any category tables
exist, only those configured categories (plus plugin contributions) are valid.

### Relations

`[relations] suggested` is the vault's link vocabulary, and it is a contract
rather than a hint: **every suggested type is a usable shape between any two of
the vault's categories**. A fresh `mem init` vault therefore links out of the
box, and a category added later joins the vocabulary automatically:

```bash
mem link <hypothesis-id> <problem-id> --type addresses
mem link <experiment-id> <hypothesis-id> --type tests
mem link <paper-id> <dataset-id> --type references
```

`[[relations.declared]]` adds shapes the vocabulary does not cover — a custom
type, or a type kept to one category pair:

```bash
mem schema relation add cites --from paper --to paper
```

Stricter typing is the same knob from the other end: trim `suggested` (or set
it to `[]`) and enumerate the shapes the vault should accept.

The vocabulary is what a storage backend provisions and enforces; the Markdown
itself keeps whatever relation type it was written with. On the Notion backend
each shape becomes a relation property on the source database — six suggested
types across seven categories is 42 properties per database — so trim
`suggested` before the first apply if a narrower workspace matters.
`mem schema diff` reports every shape the backend cannot express yet under
`missing_relations`, and `mem schema apply` creates them.

### Embedding providers

Keyword-only search needs no configuration:

```toml
[search]
embedder = ""
```

Local embeddings require the `embed` extra:

```toml
[search]
embedder = "local:bge-small-en-v1.5"
```

OpenAI-compatible embeddings use environment variables rather than storing a
key in the vault:

```toml
[search]
embedder = "openai:text-embedding-3-small"
```

```bash
export OPENAI_API_KEY=...
# Optional for a compatible self-hosted endpoint:
export MEM_OPENAI_BASE_URL=http://127.0.0.1:8080/v1
```

After changing providers, rebuild vectors with:

```bash
mem reindex --embeddings
```

### Network and authentication

Loopback clients require no token. To listen on another interface, first set a
non-empty token in `.mem/config.toml`, then explicitly pass a host:

```toml
[server]
host = "0.0.0.0"
port = 6363
token = "replace-with-a-long-random-secret"
```

```bash
mem serve --vault /path/to/vault --host 0.0.0.0
export MEM_URL=http://server.example:6363
export MEM_TOKEN=replace-with-a-long-random-secret
```

Prefer an SSH tunnel or private overlay network. The server intentionally
refuses a non-loopback bind without a configured bearer token.

Do not expose `mem` through a local reverse proxy or sidecar unless that proxy
independently authenticates every request. The v1 server trusts a loopback
socket peer, so proxy-forwarded remote traffic would otherwise appear local.
Do not send the bearer token over unencrypted remote HTTP; use an SSH tunnel,
Tailscale, or a TLS-terminating authenticated gateway. Proxy-aware
authentication and startup enforcement are tracked in
[issue #72](https://github.com/wak31415/research-memory/issues/72).

## Obsidian

Use an Obsidian vault itself as the `mem` vault, or open an initialized `mem`
vault in Obsidian. Set `storage.backend = "obsidian"` and run
`mem schema apply` to reconcile managed Bases and the Home/project dashboards.
The default `wikilink` style is native to Obsidian, and
`.obsidian`, `.mem`, and underscore-prefixed directories are excluded from
entity discovery. Edits made in Obsidian become searchable after:

```bash
mem sync
```

Choose `link_style = "markdown"` if another Markdown editor is the primary UI.
Obsidian is a presentation alias over the same canonical file store, not a
second synchronization backend. User text outside dashboard markers is
preserved.

Create projects and experiments through the CLI:

```bash
mem project add compiler --title "Compiler research"
mem project list          # key, status, and title per project (--json for machines)
mem save --category experiment --title "Ablate tokenizer" \
  --project compiler --estimated-gpu-hours 12 --estimated-impact high
```

Experiments default to `open`. Their lifecycle is `open`, `thinking`, `running`,
`need-input`, and `done`; agents must change experiment status through the CLI.

## Plugins and external integrations

Plugins are normal Python packages exposing the `mem.plugins` entry-point
group. The official plugins live as independently packaged workspace members
under `plugins/`, keeping their optional dependencies out of the core package.
A plugin must end up in the same environment that runs `mem serve`.

From a development checkout, one command installs every official plugin side by
side:

```bash
uv sync --all-packages                 # core + mem-notion, mem-paper, mem-zotero
# with the optional extras: local embeddings, and Marker for real PDF conversion
uv sync --all-packages --extra embed --extra marker
```

Use `--all-packages`, not `uv sync --package <name>`: the latter syncs the
environment to exactly that package, so each call uninstalls the plugin synced
before it.

From a `uv tool install`, `mem plugin install` adds a plugin to the environment
running `mem` — a local checkout directory, a PyPI name, or an HTTPS Git URL:

```bash
mem plugin install ./plugins/mem-notion --vault /path/to/vault
mem plugin install <pypi-package-or-https-github-url> --vault /path/to/vault
mem plugin list --vault /path/to/vault
# restart mem serve after install, update, or removal
```

Extras are not part of that syntax; to get mem-paper's heavy `marker` extra in a
tool environment, name it at install time instead:
`uv tool install . --with './plugins/mem-paper[marker]'`.

Only install trusted packages: plugins run in the server process with the same
filesystem and network privileges as `mem`. Pins are recorded in
`.mem/plugins.toml`; plugins are not sandboxed.

Plugin-specific configuration uses a namespaced table:

```toml
[plugin.zotero]
library_id = "1234567"
api_key_env = "ZOTERO_API_KEY"
default_collection = "pyramid-vidmem"

[plugin.paper.marker]
# mode = "balanced"   # fast | balanced (local VLM); unset = Marker device default
# vlm = true          # shorthand for mode = "balanced"; never a cloud LLM

[plugin.paper.page]
full_text = "collapsed" # collapsed | expanded | omit

[plugin.paper.digest]
mode = "none"           # none | subscription | api
# provider = "openai"   # openai | anthropic
# execution = "call"    # call | agent
# model = "gpt-5"
# api_key_env = "OPENAI_API_KEY"
```

The exact keys belong to each plugin; core preserves the tables and exposes
them through the plugin context. Discover and invoke installed actions through
any transport:

```bash
mem action list
mem action describe paper.ingest
mem action invoke paper.ingest --input '{"source":"paper.pdf"}'
mem jobs show <job-id>
mem jobs retry <job-id>              # requeue one failed job
mem jobs retry --failed              # requeue every failed job (add --type to narrow)
mem jobs retry <job-id> --force      # requeue a job stuck in running (worker known dead)
```

A job left in `running` by a crashed or restarted worker is requeued
automatically the next time the worker starts — there is one global worker, so a
`running` row at startup is provably orphaned. Its `attempts` count is kept as
is: the attempt died, it did not fail. `--force` is only for requeueing such a
job by hand while the server is up.

Paper ingestion never requires AI by default. Subscription mode returns a
`research-digest-paper <paper-id>` next action naming the skill in
[`skills/`](skills/README.md) that finishes the job; API mode queues
a separate digest job after Marker artifacts are durable. The digest pipeline is
the only path to a paper digest.

Current integration support:

| Integration | Status | Intended role |
|---|---|---|
| Obsidian | Core-compatible now | Open/edit the Markdown vault |
| Marker PDF ingestion | First-party `plugins/mem-paper` package | PDF to full text, figures, and indexed blocks |
| Zotero | First-party `plugins/mem-zotero` package | File ingested papers into Zotero; existing-library import is deferred |
| Notion | First-party `plugins/mem-notion` package | Canonical Notion databases, page content, and artifacts |

## MCP

The streamable HTTP MCP endpoint is served at:

```text
http://127.0.0.1:6363/mcp
```

It exposes the seven core verbs plus `action_list`, `action_describe`, and
`action_invoke`. When authentication is configured, supply the same bearer
token used by the HTTP API.

## Agent skills

[`skills/`](skills/README.md) ships a pack of agent skills that structure a
research project on top of mem — ideation, literature, coding, experimentation,
and writing — with the memory contract each stage must satisfy. They work with
Claude Code, Codex, and Gemini/Antigravity.

The skills belong in the research project you are working on, not here. Install
them from that project's directory:

```bash
npx skills add wak31415/research-memory --all
```

`--all` takes every skill for every agent it detects; drop it to pick
interactively. `-g` installs once for every project rather than the current
one, which also avoids having to know each agent's global directory. Re-run
`npx skills update` to pull in later changes.

To follow this repository directly instead, clone it once and link the pack in.
A `git pull` then refreshes every project that points at it:

```bash
git clone https://github.com/wak31415/research-memory ~/src/research-memory
ln -s ~/src/research-memory/skills .agents/skills   # Codex, Gemini, Antigravity
ln -s ../.agents/skills .claude/skills              # Claude Code reads only this
```

## Development

```bash
uv sync
uv run pytest
uv run ruff check .
uv run --package mem-notion pytest plugins/mem-notion/tests
uv run --package mem-paper pytest plugins/mem-paper/tests
uv run --package mem-zotero pytest plugins/mem-zotero/tests
```

Tests live in `tests/`; package code lives in `src/mem/`. New behavior should
arrive with tests. See the [design](docs/superpowers/specs/2026-07-21-mem-v1-design.md)
and [implementation roadmap](docs/superpowers/plans/2026-07-21-mem-v1-roadmap.md)
for invariants and planned work.
