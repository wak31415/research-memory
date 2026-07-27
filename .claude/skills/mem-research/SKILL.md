---
name: mem-research
description: Use the mem CLI or MCP tools as a project research-memory workflow. Trigger when an agent should search prior research before work, record a problem, hypothesis, experiment, paper, dataset, or decision-like custom category, preserve evidence and provenance, or connect findings with typed links. Also use when curating a mem-backed Markdown or Obsidian vault.
---

# Work with mem research memory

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

Hard deletion with `forget` is exceptional. Confirm the exact entity and its
revision, and prefer retaining resolved/refuted knowledge when it remains useful
research history.

## Close the loop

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
