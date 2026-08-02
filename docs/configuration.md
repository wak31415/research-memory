# Configuration

Everything mem needs lives in two places: a per-vault `config.toml`, and an
optional per-repository context file that tells the CLI which vault and project
a directory belongs to.

## Project context

Add `.mem.yaml` (or `.config/mem.yaml`) to a research repository so CLI calls
from anywhere inside it automatically use the right project and server:

```yaml
project: <your-project>
url: http://127.0.0.1:6363
token_env: MEM_TOKEN
```

Settings resolve in this order:

1. `--url` and `--token`
2. `MEM_URL` and `MEM_TOKEN`
3. the nearest context file found by walking up from the current directory
4. `http://127.0.0.1:6363`

For safety, `MEM_TOKEN` is never sent to a URL supplied by a context file
unless that file explicitly names a `token_env` variable.

The CLI waits 300s for a response. Raise it with `--timeout <seconds>`,
`MEM_TIMEOUT`, or a `timeout:` key in the context file when a Notion-backed
vault is under load. A timeout is reported as an unanswered request rather
than an unreachable server: the write may have been committed before the
deadline passed, so re-read the entity before retrying it.

## Vault configuration

`mem init` creates `<vault>/.mem/config.toml`. The complete built-in shape is:

```toml
[vault]
link_style = "wikilink"   # "wikilink" or "markdown"

[storage]
backend = "file"          # "file", "obsidian", or "notion"
sync_interval_seconds = 300

[storage.notion]
token_env = "NOTION_API_TOKEN"
parent_page_id_env = "NOTION_PARENT_PAGE_ID"

[artifacts]
backend = "local"         # "local" or "notion"

[server]
host = "127.0.0.1"
port = 6363
token = ""                # required before binding to a non-loopback address

[search]
# local:<sentence-transformers model>, openai:<model>, or "" for keyword-only
embedder = "local:BAAI/bge-small-en-v1.5"

[relations]
suggested = ["addresses", "tests", "resolves", "based-on", "references", "relates-to"]
max_traversal_depth = 5

[categories.problem]
status = ["open", "resolved"]

[categories.bug]
status = ["open", "fixed"]

[categories.hypothesis]
status = ["untested", "testing", "supported", "refuted"]
folder = "hypotheses"

[categories.experiment]
dated = true
status = ["open", "thinking", "running", "need-input", "done"]
default_status = "open"

[categories.paper]
external = true

[categories.dataset]
external = true

[categories.project]
status = ["active", "paused", "archived"]
default_status = "active"
```

Plugin-specific settings go in namespaced `[plugin.<name>]` tables; core
preserves them verbatim and hands them to the plugin. See
[integrations](integrations.md).

`mem serve` binds to `127.0.0.1:6363` unless `--host`/`--port` say otherwise.
Run it from a service manager for long-lived use and point clients at it with
`MEM_URL`. Exposing it beyond loopback has its own rules — see
[security](security.md).

## Categories

Category tables support `folder`, `dated`, `external`, `status` (the allowed
values), and `default_status`. Categories are declared-only: once any category
tables exist, only those configured categories — plus whatever plugins
contribute — are valid.

```bash
mem category list                      # name, folder, dated, external, allowed status
mem category add decision --status open,made --vault ~/research-vault
```

`category add` edits `config.toml` directly and takes effect when the server
restarts.

## Projects and experiments

Projects and experiments are created through the CLI like any other entity:

```bash
mem project add compiler --title "Compiler research"
mem project list          # key, status, and title per project (--json for machines)
mem save --category experiment --title "Ablate tokenizer" \
  --project compiler --estimated-gpu-hours 12 --estimated-impact high
```

Experiments default to `open`. Their lifecycle is `open`, `thinking`,
`running`, `need-input`, `done`; agents must change experiment status through
the CLI rather than by editing the file.

## Relations

`[relations] suggested` is the vault's relation vocabulary, and it is
enforceable: **every suggested type is usable between any two of the vault's
categories**, so a fresh vault can express every link the docs and the skill
pack describe without further configuration. A category added later joins the
vocabulary automatically — the rule is a cross-product, not a fixed table.

`[[relations.declared]]` is the escape hatch for custom typing:

```bash
mem schema relation add cites --from paper --to paper --vault ~/research-vault
mem schema relation list --vault ~/research-vault
```

```text
addresses    vocabulary (any of bug, dataset, experiment, hypothesis, paper, problem, project)
tests        vocabulary (any of bug, dataset, experiment, hypothesis, paper, problem, project)
resolves     vocabulary (any of bug, dataset, experiment, hypothesis, paper, problem, project)
based-on     vocabulary (any of bug, dataset, experiment, hypothesis, paper, problem, project)
references   vocabulary (any of bug, dataset, experiment, hypothesis, paper, problem, project)
relates-to   vocabulary (any of bug, dataset, experiment, hypothesis, paper, problem, project)
cites        declared (paper -> paper)
total shapes: 295 (6 vocabulary types across 7 categories, plus 1 declared)
```

Stricter typing is the same knob from the other end: trim `suggested` (or set
it to `[]`) and enumerate exactly the shapes the vault accepts. That matters for
a Notion-backed vault, where each shape becomes a relation property on the
source database — see [integrations](integrations.md#notion).

Both relation commands read and write `config.toml` directly, so they work
without a running server. Relation types written into the Markdown itself stay
free-form; the vocabulary governs what a storage backend provisions and
enforces. `max_traversal_depth` caps how far link traversal follows a chain.

## Embedding providers

Keyword-only search needs no configuration and no extra dependencies:

```toml
[search]
embedder = ""
```

Local embeddings need the `embed` extra
(`uv sync --extra embed` from a checkout, `uv tool install '.[embed]'` for a
tool install):

```toml
[search]
embedder = "local:BAAI/bge-small-en-v1.5"
```

Without that extra the default local embedder is unavailable and the service
falls back to keyword-only search. That is safe, and it is reported once at
startup:

```text
embedder unavailable; search will be keyword-only: Local embedder
'BAAI/bge-small-en-v1.5' requires sentence-transformers. …
```

OpenAI-compatible embeddings read the key from the environment rather than
storing it in the vault:

```toml
[search]
embedder = "openai:text-embedding-3-small"
```

```bash
export OPENAI_API_KEY=...
# Optional, for a compatible self-hosted endpoint:
export MEM_OPENAI_BASE_URL=http://127.0.0.1:8080/v1
```

After changing providers, rebuild the vectors:

```bash
mem reindex --embeddings
```

## Safe writes

Writes that can lose content — replace-`save`, `edit`, and `forget` — are
revision-guarded: they take the revision that `save` and `read` print.

```bash
mem read hierarchical-memory-improves-recall   # ... rev 8162e3da13d6
mem edit hierarchical-memory-improves-recall --replace "flat" "hierarchical" \
  --if-revision 8162e3da13d6
mem forget hierarchical-memory-improves-recall --if-revision <revision>
```

The full 64-character revision works too; anything shorter than the printed 12
characters, or a revision that is no longer current, is refused and writes
nothing.

`mem link` is the exception. Appending a link cannot lose content — it touches
only the source entity's link list, and the target is stored as an immutable id
— so the CLI fetches the source revision itself and retries once if the source
moved underneath it. Every request still carries the server's `If-Match` guard.
`--if-revision` remains available as an explicit override, and a stale one still
fails without retrying. `--remove` takes the same path.

Every write verb also accepts `--idempotency-key`, so a retried agent call
cannot apply the same change twice; the records live in `.mem/ops.db`.

This is why fan-out is safer than it looks: several agents can each save an
entity and link it to one shared problem without colliding, as long as the newly
created entity is the link's *source*.

## Keeping the index current

`.mem/index.db` is derived state — delete it and it rebuilds.
`.mem/ops.db` holds durable operational state such as jobs and idempotency
records.

```bash
mem status              # vault root, entity/block/vector counts, active embedder
mem sync                # pick up edits made in Obsidian or any other editor
mem sync --rebuild      # rebuild the index from the Markdown
mem reindex --embeddings
mem list experiment --limit 100   # default 50; a full page says so
```

A file-backed vault also syncs itself periodically according to
`[storage] sync_interval_seconds`.
