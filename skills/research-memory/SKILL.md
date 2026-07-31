---
name: research-memory
description: Use the mem CLI or MCP tools as a project research-memory workflow. Trigger when an agent should search prior research before work, record a problem, hypothesis, experiment, paper, dataset, or decision-like custom category, preserve evidence and provenance, or connect findings with typed links. Also use when curating a mem-backed Markdown or Obsidian vault.
---

# Work with mem research memory

The reference skill for the research pipeline pack: every other skill defers to
it for *how* to write to mem safely. See `../README.md` for the pipeline map,
the shared memory contract, and the subagent policy.

**Delegation:** none. This is reference material, not a workflow.

Use MCP tools when connected. Otherwise use the `mem` CLI. Do not edit managed
entity frontmatter directly unless the user explicitly requests file-level
repair.

## Establish context

1. Read the nearest `.mem.yaml` or `.config/mem.yaml` to identify the project.
2. Run `mem status` before mutations. If the server is unavailable, report that
   state instead of silently writing unrelated local notes.
3. Search before starting substantive work:

```bash
mem search "<task concepts>"
mem list hypothesis --status testing
mem list experiment --since 30d
```

Use `--all-projects` only when cross-project results are relevant. Papers and
other entities without a project may already appear in project-scoped search.

## Capture durable knowledge

Save conclusions, not raw conversational exhaust. Choose the narrowest declared
category and include the current project unless the entity is intentionally
cross-project.

```bash
mem save --category hypothesis --title "<claim>" --status untested \
  --tag <topic> -m "<rationale and falsifiable prediction>"

mem save --category experiment --title "<run name>" \
  --link <hypothesis-id>:tests --file <experiment-note.md>
```

Record enough evidence to reproduce or falsify a claim: commands, configuration,
dataset/version, metrics, run or commit identifiers, and important failures.
Prefer stable entity IDs when linking. Use relation types consistently:
`tests`, `addresses`, `resolves`, `based-on`, `references`, and `relates-to`.

## Update safely

Read immediately before any destructive or replacement mutation and reuse the
returned revision:

```bash
mem read <id-or-slug>
mem edit <id-or-slug> --replace '<exact old text>' '<replacement>' \
  --if-revision <revision>
```

Use append for additive logs. Use replacement for curated state. Never retry a
write with changed input under the same idempotency key. On a revision conflict,
read again, reconcile the newer content, and retry with its revision.

### Two writes that replace rather than merge

Both silently discard data if you pass only what you want to add. Read the
current value, merge in memory, then write the whole thing back:

- **`--project`/`projects`** replaces the entire membership list. To add a
  project to a paper, read its `projects`, append, and save the full list.
- **`--fields '{"ns": {...}}'`** replaces the whole named table, not the keys
  you name. To add one key, spread the existing table first:
  `{"paper": {...existing..., "bibtex": "..."}}`.

Relations do not have this problem. `mem link` writes only the **source**
entity's frontmatter; the target is stored as an immutable id and is never
touched. Parallel agents can therefore link many new entities to one shared
target without conflicting — as long as the new entity is the source.

### Experiment status: CLI only

Always update an experiment's status with the `mem` CLI, even when MCP is
connected. Never change it through MCP, raw HTTP, Notion, Obsidian, or direct
frontmatter edits. Read immediately before the update:

```bash
mem --json read <experiment-id>
mem save --id <experiment-id> --status <state> --if-revision <revision>
```

Allowed states are `open`, `thinking`, `running`, `need-input`, and `done`.
New experiments default to `open`. On a revision conflict, read again,
reconcile the new state, and retry with the new revision. When marking an
experiment `done`, record an outcome (`promising`, `negative`, or
`inconclusive`) when the evidence supports one.

Within this pack, `research-run-experiment` is the single writer of experiment
`status` and `outcome`. Other skills read them; they do not write them.

Hard deletion with `forget` is exceptional. Confirm the exact entity and its
revision, and prefer retaining resolved/refuted knowledge when it remains useful
research history.

## Before you finish

After meaningful work:

1. Update the tested hypothesis status when evidence justifies it.
2. Save or update the experiment with results and reproducibility details.
3. Link the experiment to hypotheses, problems, papers, and datasets.
4. Search once more for duplicates or contradictory prior findings.
5. Report the entities created or changed to the user.

When humans edit the Markdown or Obsidian vault directly, run `mem sync` before
searching. Treat Obsidian as a view/editor over the canonical Markdown vault,
not as a separate backend.

## Use plugin actions

Discover contracts rather than guessing plugin payloads:

```bash
mem action list
mem action describe <action-name>
mem action invoke <action-name> --input '<json>' --idempotency-key <key>
```

Long-running actions return a job handle. Inspect it with `mem jobs list`.
Marker, Zotero, and other external behavior exists only when the corresponding
plugin action is installed and listed; do not claim an integration succeeded
from core-only tests.
