# mem

> **v0.1 — beta.** First public release. The core verbs, plugins, and skill
> pack are tested end to end, but expect rough edges; issues are triaged in
> the [tracker](https://github.com/wak31415/research-memory/issues).

**mem is a research memory you own.** Your notes stay plain Markdown in a
directory you control; mem keeps a rebuildable hybrid index (full-text +
vectors) over them and exposes the same seven verbs — `save`, `search`, `list`,
`read`, `edit`, `link`, `forget` — from your shell, over HTTP, and to any agent
that speaks MCP. A skill pack ships alongside it so your agents keep the memory
current as part of the work instead of after it.

```text
              you and your agents write
                          │
        ┌─────────────────▼─────────────────┐
        │  Markdown vault you own           │  plain files · Obsidian-native
        │  problems/  hypotheses/  papers/  │  Git-friendly · yours to grep
        │  experiments/  datasets/  …       │
        └─────────────────┬─────────────────┘
                          │  indexed into .mem/index.db (throw it away, rebuild it)
        ┌─────────────────▼─────────────────┐
        │ hybrid search: full-text + vector │
        └─────────────────┬─────────────────┘
                          │  one service, the same seven verbs
        ┌───────────┬─────┴──────┬──────────────────┐
        │    CLI    │    HTTP    │   MCP (agents)   │
        └───────────┴────────────┴──────────────────┘
                          │
          plugins:  Notion  ·  Zotero  ·  Marker (PDF → full text)
```

<!-- screenshot inserted by release session -->
<!-- TODO before announcing: capture docs/images/notion-home.png (the Notion Home page) and docs/images/project-page.png (a project page), then restore the two image embeds from git history. Chrome was unavailable in the release session. -->

<!-- screenshot inserted by release session -->

<!-- screenshot inserted by release session -->
![A terminal running mem search, printing ranked results as score, category/slug, title, and a matching snippet](docs/images/cli-search.png)

## Install

One command for the tool:

```bash
uv tool install 'mem-research[embed] @ git+https://github.com/wak31415/research-memory'
```

One for the agent skills, from the research project you want them in:

```bash
npx skills add wak31415/research-memory --all
```

Then a vault and a running service:

```bash
mem init ~/research-vault
mem serve --vault ~/research-vault
```

And, in another terminal:

```bash
mem save --category hypothesis --title "Hierarchical memory improves recall" \
  --project pyramid-vidmem --status untested \
  -m "Test retrieval quality against a flat memory baseline."
mem search "hierarchical memory"
```

That is the whole loop. `mem read hypothesis/hierarchical-memory-improves-recall`
prints it back, `mem list hypothesis` shows what you have, and
`mem link <hypothesis> <problem> --type addresses` connects it to the problem it
addresses.

Dropping `[embed]` installs a smaller, dependency-light mem: search is
keyword-only, which is reported once at startup and is otherwise fine —
[configuration](docs/configuration.md#embedding-providers) covers local and
OpenAI-compatible embedders and `mem reindex --embeddings`.

Requirements: Python 3.12+ and [`uv`](https://docs.astral.sh/uv/). Git and
Obsidian are both optional and both work directly on the vault.

## Agents

`mem serve` publishes a streamable HTTP MCP endpoint at
`http://127.0.0.1:6363/mcp`. Point an agent at it:

```bash
claude mcp add --transport http mem http://127.0.0.1:6363/mcp
```

It exposes the seven verbs plus `action_*`, `schema_*`, and `backend_*` tools.
When a token is configured, clients send it as a bearer token.

The [skill pack](skills/README.md) is the other half: eleven agent skills for
ideation, literature, experimentation, and writing, each with the memory
contract it must satisfy — who may write experiment status, what must be true in
mem when the skill finishes, when to fan out to subagents. The skills are
agent-agnostic; `npx skills add` installs them for Claude Code, Codex, and
Gemini/Antigravity alike (`-g` for every project at once, `npx skills update`
to refresh). See [skills/README.md](skills/README.md) for the pipeline and
[the agent-skills notes](docs/agent-skills.md) for following this repository
with a symlinked clone instead.

Drop a `.mem.yaml` in a research repo and every `mem` call from it uses the
right project and server:

```yaml
project: pyramid-vidmem
url: http://127.0.0.1:6363
```

## Plugins

Plugins are ordinary Python packages that must end up in the same environment
that runs `mem serve`. The three first-party ones live in this repository.

From a development checkout, one command gets all of them plus every optional
extra:

```bash
uv sync --all-packages --all-extras
```

From a `uv tool install`, install them into the tool environment by path (clone
this repository first) and restart the server:

```bash
mem plugin install ~/src/research-memory/plugins/mem-notion --vault ~/research-vault
mem plugin list --vault ~/research-vault
```

- **Marker** (`mem-paper`) turns a PDF, arXiv id, or DOI into a paper entity with
  full text, figures, and indexed blocks. It never calls a cloud LLM; set
  `[plugin.paper.marker] vlm = true` to use Marker's **local** VLM layout model
  (wants a CUDA GPU).
- **Zotero** (`mem-zotero`) files ingested papers into your library.
  `[plugin.zotero] library_id` is the **numeric** user or group id from
  [zotero.org/settings/keys](https://www.zotero.org/settings/keys) — your
  username is not a library id and is rejected as a misconfiguration.
- **Notion** (`mem-notion`) makes Notion the canonical store. Export
  `NOTION_API_TOKEN` and `NOTION_PARENT_PAGE_ID`, set
  `storage.backend = "notion"`, and run `mem notion init` to create the
  databases and dashboards.

Only install plugins you trust: they run inside the server process with its
privileges and are not sandboxed. Full setup, configuration keys, and backend
semantics are in [docs/integrations.md](docs/integrations.md).

## Under the hood

The vault is the source of truth: one Markdown file per entity, frontmatter for
the structured fields, wikilinks between them. `.mem/index.db` is derived state
you can delete and rebuild; `.mem/ops.db` holds durable operational state such
as jobs and idempotency records. Edits you make in Obsidian or any other editor
become searchable after `mem sync`.

Writes that can lose content — replace-`save`, `edit`, and `forget` — take the
12-character revision that `save` and `read` print, so a concurrent agent can
never silently clobber a note. `mem link` fetches its own revision, because
appending a link cannot lose anything.

Entities carry a category (`problem`, `bug`, `hypothesis`, `experiment`,
`paper`, `dataset`, `project`, plus any you declare), a status from that
category's allowed set, and typed relations — `addresses`, `tests`, `resolves`,
`based-on`, `references`, `relates-to` — usable between any two categories in a
fresh vault.

## Docs

- [Configuration](docs/configuration.md) — the complete `config.toml`,
  categories, relations, embedding providers, project context files
- [Integrations](docs/integrations.md) — Obsidian, Notion, Marker/mem-paper,
  Zotero, the plugin SDK, actions and jobs
- [Security](docs/security.md) — network exposure, authentication, plugin trust
- [Agent skills](docs/agent-skills.md) — installing and following the skill pack
- [Design spec](docs/superpowers/specs/2026-07-21-mem-v1-design.md) and
  [roadmap](docs/superpowers/plans/2026-07-21-mem-v1-roadmap.md)

## Status

Pre-1.0 and under active development. The core service, CLI, HTTP and MCP
transports, hybrid search, artifact indexing, jobs, the plugin SDK, and the
Notion, Marker, and Zotero plugins are implemented and tested; nothing is
published to PyPI yet and interfaces can still change. Bugs, gaps, and planned
work are in the
[issue tracker](https://github.com/wak31415/research-memory/issues).

## Development

```bash
git clone https://github.com/wak31415/research-memory && cd research-memory
uv sync
uv run mem --help
uv run pytest
uv run ruff check .
uv run --package mem-notion pytest plugins/mem-notion/tests
uv run --package mem-paper pytest plugins/mem-paper/tests
uv run --package mem-zotero pytest plugins/mem-zotero/tests
```

Package code lives in `src/mem/`, tests in `tests/`. New behavior arrives with
its tests. Read the
[design spec](docs/superpowers/specs/2026-07-21-mem-v1-design.md) before making
architectural decisions.
