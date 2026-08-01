# Notion workspace presentation redesign

Date: 2026-07-29
Status: approved design, pending implementation plan
Scope: `plugins/mem-notion` presentation layer (`workspace.py`, `workspace_views.py`,
`schema.py`, and the presentation paths of `backend.py`)

## Problem

The Notion workspace is functionally correct and visually unusable. Verified live
state of the Home page (`NOTION_PARENT_PAGE_ID`, read 2026-07-29):

| Live fact | Consequence for the user |
| --- | --- |
| All seven view containers are titled `⠀` (U+2800 braille blank), intended to "hide the repeated heading" | Notion falls back to rendering the **source data source name**, so Home shows `↗ mem · experiment` four times, plus `mem · bug` and `mem · project`. The sidebar shows seven **nameless** table icons. |
| Six of seven views are type `list` (Projects is `gallery`) | List views render property values with **no headers**, so the page shows bare `high`, `promising`, `Yesterday` with nothing indicating which property they belong to. |
| View names (`🔴 Needs input`, `📥 Inbox`, …) exist only as the view-tab chip inside each block | The attention labels are invisible until the user clicks into a block. |
| Home has **zero** frame blocks — no callout, headings, captions, or dividers | Nothing explains what any view is or why it is there. |
| `Quick navigation` is raw Markdown in a marker region appended **after** all views, and the markers themselves render as visible paragraphs (`<!-- mem:home-navigation:start -->`) | Navigation is buried at the bottom, with two lines of visible comment noise. |
| `Explore` child page is **empty**, yet `Quick navigation` links to it as "Explore all research data" | A prominent link to a blank page. |
| `_Data` holds the seven canonical tables named `mem · project`, `mem · bug`, … in alphabetical order, with no icons or explanation | The one page a human might browse looks like plumbing. |
| No page, database, or record anywhere has an icon; all select options render identical gray | No visual differentiation at all. |

Project pages share the failure mode: a well-structured narrative region followed by
six more `⠀` containers.

## Verified API capabilities

Probed live against API version `2026-03-11` in a scratch page (since trashed). All
confirmed working:

- Page `icon` (emoji) and `cover` (external URL; Notion's own
  `https://www.notion.so/images/page-cover/*.png` assets work, so no third-party host).
- `PATCH /databases/{id}` accepts `icon` and `title` — the mechanism for naming and
  iconifying both view containers and canonical tables.
- `POST /views` with `create_database.parent` (`page_id` only) and
  `create_database.position = {type: "after_block", block_id}` for exact placement.
- `PATCH /blocks/{parent}/children` with `position` of `{type: "start"}`,
  `{type: "end"}`, or `{type: "after_block", after_block: {id}}`.
- `table` view configuration: `properties[]` (`visible`, `width`, `wrap`,
  `date_format`, `time_format`), `group_by`, `wrap_cells`, `frozen_column_index`,
  `show_vertical_lines`.
- `gallery` view configuration: `cover` (`page_cover` | `page_content` | `property`),
  `cover_size`, `cover_aspect`, `card_layout`.
- `quick_filters` — a map of property name/ID to filter condition, rendered as
  clickable pills. Accepts property names and echoes back property IDs.
- Select option `color` on data source property schemas.

Constraints and gotchas that shape the design:

- **Blocks can never be moved.** `PATCH /blocks/{id}/children` only creates. Existing
  child-page blocks (`_Data`) therefore cannot be relocated.
- **Markdown-authored `<database>` references create a *new* linked block** pointing at
  the referenced data source, and silently **drop** the `icon` and title given in the
  tag. Titles and icons must be applied afterwards via `PATCH /databases/{id}`.
- **`dashboard` views and chart widgets are out of scope**: the API accepts them, but
  they are a Notion Business plan feature this workspace does not have. No live count
  tiles are therefore possible — no view configuration exposes a count/calculation
  field either. The lists themselves are the signal.
- Enhanced-Markdown `insert_content.position` supports only `start` and `end`, and its
  marker regions render as visible paragraphs. The presentation layer therefore uses
  the **blocks API**, not Markdown, for all frame content. The Markdown path stays in
  use only for the project narrative region, which is user-editable prose.

## Design

### Principles

1. **One label per thing, and it is always visible.** Every container carries a real
   icon and title; no blanking tricks. Sidebar entries are self-describing.
2. **Headers, not bare values.** `table` is the default view type so every column is
   labelled. `gallery` is used only where item identity matters more than columns.
3. **Three to four properties per view.** Anything not needed for a decision is hidden.
4. **Explain in one line, not a paragraph.** Every section gets a gray caption.
5. **State owns every ID.** No resource is ever discovered by title.

### Home page

Page gets icon `🧠` and cover `https://www.notion.so/images/page-cover/gradients_8.png`.

Layout, top to bottom. Each section is `heading_2` (human label) → gray italic
`paragraph` (what it is for) → one view container (titled `source · filter`, which is
what makes the sidebar readable):

| # | Heading | Caption | Container title | Source · filter | View | Visible properties |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | `⚡ Needs your decision` | An agent stopped and asked you something. Clear these first. | `🧪 Experiments · need-input` | experiment, `Status = need-input` | table | Title, Projects, Est. impact, Updated |
| 2 | `🧱 Blockers` | Open problems standing between you and progress. | `🧱 Problems · open` | problem, `Status = open` | table | Title, Projects, Updated |
| 3 | `📥 Inbox` | Captured without a project yet. File these when you get a chance. | `🧪 Experiments · unfiled` | experiment, `Project Keys = "[]"` and `Status = open` | table | Title, Est. impact, Created |
| 4 | `🟢 Running now` | Experiments currently on the cluster. | `🧪 Experiments · running` | experiment, `Status = running` | table | Title, Projects, Updated |
| 5 | `🗂 Projects` | One page per project — the research narrative lives inside. | `🗂 Projects · active` | project, `Status = active` | gallery | Title, Status |
| 6 | `✅ Recently landed` | Experiments that finished, newest first. | `🧪 Experiments · done` | experiment, `Status = done` | table | Title, Outcome, Updated |
| 7 | `📚 New papers` | Literature ingested into your library, newest first. | `📚 Papers · newest` | paper, sorted `Created` desc | table | Title, Authors, Created |

Then a `divider`, then a gray paragraph `Raw category tables — rarely needed:`. The
leftover `_Data` child-page block (renamed `🗄 Raw tables`, icon `🗄`) sits immediately
below it, because managed content is inserted above it (see Mechanism). No separate
footer callout is needed; the child-page link is the navigation.

An intro `callout` (icon `🧠`, `blue_background`) is the first block on the page:
*"Written by your agents as they work. Edit any page's text freely — properties stay in
sync."*

The `⚠️ Sync issues` view (bugs tagged `sync`) is **removed** from Home. It is mem's own
plumbing, not research; bugs remain browsable on the Raw tables page.

Sorting: sections 1, 2, 4, 6 sort by `Updated` descending; 3 and 7 by `Created`
descending; 5 by `Updated` descending.

Table view defaults for every table on Home and project pages: `wrap_cells: true`,
`frozen_column_index: 1`, `show_vertical_lines: false`; `Title` width 420px, other
columns 140px; `Created`/`Updated` use `date_format: "relative"`,
`time_format: "hidden"`.

Gallery defaults for Projects: `card_layout: "compact"`, `cover: {type: "page_content"}`,
`cover_size: "small"`, `cover_aspect: "cover"`.

### Raw tables page (`_Data` → `🗄 Raw tables`)

- Page renamed with icon `🗄`.
- Intro callout (icon `🗄`, `gray_background`): *"Every mem record lives in one of these
  tables. Agents write them; browse and filter freely, but you normally work from
  Home."*
- The seven canonical databases are renamed from `mem · <category>` to human titles with
  icons, and each is preceded by a gray one-line caption. Order is by research meaning,
  not alphabet:

| Order | Database title | Icon | Caption |
| --- | --- | --- | --- |
| 1 | `Projects` | 🗂 | One page per research project; the narrative lives here. |
| 2 | `Experiments` | 🧪 | Runs, sweeps, and their outcomes. |
| 3 | `Hypotheses` | 💡 | Claims being tested, with support or refutation. |
| 4 | `Problems` | 🧱 | Obstacles and how they were resolved. |
| 5 | `Bugs` | 🐞 | Defects in the code or pipeline. |
| 6 | `Papers` | 📚 | Ingested literature with digests. |
| 7 | `Datasets` | 📦 | Data sources and their provenance. |

  Renaming is safe: `resource_prefix` titles are written once at provision
  (`backend.py:679`) and never read back for lookup — all resolution is by ID.
  Databases cannot be reordered (blocks cannot move), so captions are inserted
  `after_block` their existing database block; the order above is the target for newly
  provisioned workspaces and the caption text carries the meaning in existing ones.
- Each canonical table's default view gains `quick_filters` for `Status` and `Projects`
  (`Project Key` for the projects table), so filtering needs no menu.

### `Explore` page

Retired. The block is deleted (`DELETE /blocks/{id}`, which trashes the child page) and
its `page.explore` state entry removed. Its stated purpose — browse everything with
filters — is served by quick filters on the canonical tables.

### Project pages

The `mem:project-narrative` Markdown region is unchanged; it is user-editable prose and
already reads well. Below it, the six `⠀` containers are replaced by the same
heading → caption → titled container pattern:

| # | Heading | Caption | Container title | Source · filter | View | Visible properties |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | `⚡ Needs your decision` | Waiting on you before work can continue. | `🧪 Experiments · need-input` | experiment, project + `Status = need-input` | table | Title, Est. impact, Updated |
| 2 | `🔬 Current work` | Everything not yet finished, grouped by status. | `🧪 Experiments · in progress` | experiment, project + `Status ≠ done` | table grouped by `Status` | Title, Est. impact, Updated |
| 3 | `💡 Hypotheses` | Claims this project is actively testing. | `💡 Hypotheses · open` | hypothesis, project + `Status ∈ {untested, testing}` | table | Title, Status, Updated |
| 4 | `🧱 Open problems` | Blockers scoped to this project. | `🧱 Problems · open` | problem, project + `Status = open` | table | Title, Updated |
| 5 | `✅ Results` | Finished experiments and what they showed. | `🧪 Experiments · done` | experiment, project + `Status = done` | table | Title, Outcome, Est. GPU hours, Updated |
| 6 | `📚 Key references` | Papers linked to this project. | `📚 Papers · linked` | paper, project | table | Title, Authors, Updated |

Section 2 uses a **table grouped by `Status`** rather than a board: it gives group
headers *and* column headers, where a board gives only group headers with unlabelled
card properties.

### Record page icons

Every synced record page gets an icon by category, applied on create and on update:

| Category | Icon |
| --- | --- |
| project | 🗂 |
| experiment | 🧪 |
| hypothesis | 💡 |
| problem | 🧱 |
| bug | 🐞 |
| paper | 📚 |
| dataset | 📦 |
| any other declared category | 📄 |

Icons propagate into relations, search results, the sidebar, and every table row, which
is where most of the undifferentiated feel comes from.

### Select option colors

Options are currently created without colors, so every pill is gray. Colors become part
of the managed schema:

| Property | Option → color |
| --- | --- |
| experiment `Status` | open → gray, thinking → yellow, running → blue, need-input → red, done → green |
| project `Status` | active → green, paused → yellow, archived → gray |
| problem `Status` | open → red, resolved → green |
| bug `Status` | open → red, fixed → green |
| hypothesis `Status` | untested → gray, testing → blue, supported → green, refuted → red |
| `Outcome` | promising → green, negative → red, inconclusive → yellow |
| `Est. impact` | high → red, medium → yellow, low → gray |

Colors are applied to newly created options, and to existing options by ID on schema
apply. Categories declared in user config without a color mapping keep Notion defaults.

## Mechanism

`mem notion init` (`schema_cmds.apply` → `MemService.schema_apply` →
`NotionStorageBackend.reconcile_presentation`) is the setup script. It changes from
incremental per-resource reconciliation to **sweep and rebuild**.

### Why rebuild rather than migrate

Views cannot change type in place, so every Home view has to be recreated regardless.
More decisively, **provider state cannot be trusted to know what is on the page**: the
`notion-provider.json` that created the current seven Home containers belonged to a
temp-directory vault from an acceptance run and no longer exists. Every retained state
under `mem-integration/.acceptance/retained/` predates them. An incremental reconciler
starting from empty state would silently leave seven orphaned containers on the page and
add new ones beside them.

### Sweep

Presentation containers are always plugin-owned, which makes an inspection-based sweep
safe: on the Home page and on every project page, **every `child_database` block is a
linked-view container**. The canonical category tables live on the `_Data` page and are
never touched by the sweep.

Teardown, per managed page:

1. `DELETE /blocks/{id}` for every `child_database` block on the page — this trashes the
   container database and removes the block.
2. Delete every tracked presentation block recorded in
   `workspace.presentation.blocks`.
3. Remove the `mem:home-navigation` Markdown region via the existing
   `_remove_home_navigation`, which clears the visible marker paragraphs and the
   `Quick navigation` list.
4. Delete the `Explore` child-page block (which trashes the empty page) and drop its
   `page.explore` state entry.
5. Drop all `homepage.*` and `project.*.view.*` entries from `workspace.resources`.

Blocks the plugin did not create — the `_Data` child-page link, and anything the user
wrote — are left alone. Record pages are never touched.

### Build

The layout is an ordered list of frame blocks and views. The builder walks it once,
threading the ID it just created as the next anchor:

1. First item: `position: {type: "start"}`.
2. Every later item: `position: {type: "after_block", after_block: {id: <previous>}}`,
   and for views the same anchor feeds `create_database.position.after_block`.

Inline database block IDs equal their database IDs, so a view container is a valid
anchor for the next item. Frame blocks are created with
`PATCH /blocks/{page}/children` and container titles/icons applied with
`PATCH /databases/{id}` immediately after creation.

Because the first block goes in at `start`, the whole managed layout lands **above** the
pre-existing `_Data` child-page block, which cannot be moved. That is the desired
outcome: `🗄 Raw tables` ends up at the bottom under the divider, exactly where a footer
link belongs.

Every created ID is appended to `workspace.presentation` and state is saved as it goes,
so an interrupted run leaves a state file the next run can sweep cleanly.

### Idempotence

`workspace.presentation.fingerprint` holds a hash of the desired layout (section order,
titles, icons, captions, filters, sorts, view configuration). `reconcile_presentation`
computes the fingerprint first and returns a no-op when it matches, so re-running
`mem notion init` is cheap and does not churn the sidebar. Any change to the layout
definition changes the fingerprint and triggers a full sweep and rebuild.

`ManagedResource.kind` still gains `"block"` so frame blocks travel through the same
typed structure, but blocks and views in the presentation layer are no longer
version-gated — the fingerprint governs the whole layout at once.

### Code organization

`workspace_views.py` is 311 lines and currently mixes view construction with page
layout. It splits into:

- `workspace_blocks.py` — pure builders for frame blocks (callout, heading, caption,
  divider) as `ManagedResource`s.
- `workspace_layout.py` — the ordered Home and project layouts (the tables above,
  as data) and the anchor-chain planner.
- `workspace_views.py` — retains view construction only: `_linked_view`, table/gallery
  configuration defaults, property visibility.
- `schema.py` — gains the option-color and category-icon maps.

Each stays independently testable with no Notion client involvement.

## Testing

All presentation logic is pure functions over dicts, so the bulk is unit-tested with no
network:

- `workspace_blocks`: each builder emits the expected Notion block payload, including
  callout icon/color and gray caption annotations.
- `workspace_layout`: the Home layout emits sections in the specified order; the first
  item positions at `start` and every later item anchors `after_block` the previous
  one; property visibility never exceeds four columns per view; every table carries the
  shared table defaults.
- `workspace_views`: filters, sorts, view types, grouped-table config for project
  `Current work`, gallery config for Projects, `quick_filters` on canonical tables.
- `workspace`: `kind="block"` round-trips through `ManagedResource`; the layout
  fingerprint is stable across runs and changes when any layout field changes.
- `backend`: the sweep deletes exactly the `child_database` blocks on managed pages and
  the tracked presentation blocks, never the `_Data` child page or user blocks; the
  build threads `start` then `after_block` anchors in order; a matching fingerprint
  short-circuits to a no-op; an interrupted build leaves sweepable state.
- `schema`: option colors on create and on existing-option apply; category icon
  resolution including the `📄` fallback.
- Record icons: create and update paths set `icon` per category.

The opt-in live test (`MEM_NOTION_LIVE=1`) gains one case that runs `init` twice against
a scratch page and asserts the second run creates nothing, then archives only what it
created.

## PR breakdown

The 200-changed-code-line cap (excluding lockfiles and Markdown) requires splitting:

1. `block` resource kind plus `workspace_blocks.py` frame builders and tests.
2. Select option colors and category icons in `schema.py` plus tests.
3. Record page icons on create/update plus tests.
4. `workspace_layout.py` — Home layout data, anchor chain, fingerprint, plus tests.
5. View construction: table defaults, gallery config, property visibility, container
   titles and icons.
6. Sweep and build in `backend.reconcile_presentation`, plus `Explore` retirement.
7. Project page layout, including the grouped `Current work` table.
8. Raw tables page: renames, icons, captions, quick filters.
9. Live idempotence test (`MEM_NOTION_LIVE=1`) and README refresh.

## Out of scope

- Dashboard views, chart widgets, and live count tiles (Business plan only).
- Reordering the canonical databases on the Raw tables page (blocks cannot be moved).
- Any change to canonical content, frontmatter round-tripping, or sync semantics.
- The Obsidian vault presentation, which mirrors this design in a separate spec.
