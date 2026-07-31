# Research workspace rollout

The canonical stores remain global by category. Project membership is metadata;
Notion and Obsidian dashboards are derived projections and can be rebuilt.

## Data contract

- Experiment status is an ordinary select with `open`, `thinking`, `running`,
  `need-input`, and `done`; create defaults to `open`.
- Project status is `active`, `paused`, or `archived`; create defaults to
  `active`.
- Outcome is optional: `promising`, `negative`, or `inconclusive`.
- Estimated GPU hours is an optional finite, non-negative decimal.
- Estimated impact is optional: `high`, `medium`, or `low`.
- `projects` is the canonical multi-project membership list. The singular
  `project` field is accepted when reading legacy content and by compatibility
  transports.
- Project entities carry an immutable, unique `project_key`.

Use `mem project add <key> --title <title>` to create a project. A repository's
`.mem.yaml` may still provide one default project; it is injected only when
creating an entity.

## Rollout order

1. Upgrade core and run the full test suite.
2. Run `mem sync --rebuild` so the v2 derived index is rebuilt and its old
   incremental cursor is invalidated.
3. Run `mem schema diff`.
4. Run `mem schema apply` to add missing non-destructive structures and derived
   presentation resources.
5. Review any incompatible managed properties reported by the diff.
6. Back up the Notion workspace, then run confirmed schema repair when ready.
7. Re-run schema apply and sync; both should be idempotent.

Customized category tables are never silently rewritten. Exact legacy built-in
layouts receive the new built-ins in memory; required additions for customized
tables remain an explicit manual choice.

## Notion safety

Projects are database-backed pages in the global Projects data source. Other
categories keep a hidden JSON `Project Keys` property and a visible `Projects`
relation. During migration, missing project rows are created before relations
are backfilled. The old singular Project property is renamed `Legacy Project`;
its values are never deleted.

Normal schema apply is additive. Type repair and relocation beneath `_Data`
require confirmed repair. Managed pages and views are owned by recorded Notion
IDs, never by matching a title. Project narrative updates target a marker-owned
region and refuse missing, duplicate, or truncated markers.

## Obsidian safety

`storage.backend = "obsidian"` uses the same physical Markdown store as
`"file"`; migration between those names is rejected. Schema apply produces
byte-stable Bases under `_views/` and marker-managed dashboards under
`_dashboards/`. It refuses to overwrite a Base without its ownership marker or
a dashboard at a managed path without exactly one marker pair. User text
outside the markers is preserved.

## Agent status workflow

Agents always change experiment status through the CLI:

```bash
mem --json read <experiment-id>
mem save --id <experiment-id> --status running --if-revision <revision>
```

On a revision conflict, read again, reconcile the newer content, and retry with
the new revision. Do not update status through MCP, HTTP, Notion, Obsidian, or
direct frontmatter edits.
