# Design memo: tasks, backlogs, and mem — reconsidering the v1 cut

*Subagent design exploration, 2026-07-21. Outcome: backlog recipe in spec §5; `backlog.review` deferred as issue #8.*

**Context:** mem v1 cut `task` as a preset category ("task managers exist; stale todos pollute memory"). The user keeps ideas/backlog/task lists in Obsidian and Notion and wants this reconsidered, at least for idea/backlog lists.

## 0. TL;DR recommendation

- **Keep `task` out of the core presets.** The original rationale holds *for execution tasks* (due dates, recurrence, reminders — honoring any of them drags mem toward being a task manager, needing the scheduler v1 deliberately doesn't have).
- **Bless a `backlog` pattern instead: one declared `backlog` entity per project whose body is a checkbox list**, edited freely in Obsidian, appended via `mem save --append`, curated and selectively **promoted to real entities by a review subagent**. Zero core code in v1 — a documented recipe using existing verbs and the declared-category mechanism.
- **For Obsidian: don't sync — colocate.** When the vault is a subfolder of the Obsidian vault, the backlog entity *is* an Obsidian note; the existing rescanner already absorbs human edits. The only real sync problem is Notion (and notes outside mem's subfolder), and it should be a **guardrailed subagent action, pull-biased and append-only**, not a sync engine.
- If a user wants tasks-as-files, they can declare a `task` category today — recommend **TaskNotes-compatible frontmatter** so an existing Obsidian plugin becomes the UI for free. mem should not ship it.

## 1. Ground truth: how Obsidian people actually hold tasks

**Tasks are lines, not files, in mainstream Obsidian culture.** The dominant [Tasks plugin](https://publish.obsidian.md/tasks/Getting+Started/Dates) treats every `- [ ]` checkbox line anywhere in the vault as a record, decorated inline with emoji tokens (`📅` due, `⏳` scheduled, `🛫` start, `🔁` recurrence, `✅` done-date, priority markers) or the equivalent [Dataview bracket fields](https://publish.obsidian.md/tasks/Other+Plugins/Dataview) (`[due:: 2026-07-25]`); both formats can coexist. Queries re-scan the vault at render time. Crucially, **lines have no persistent identity by default** — the plugin's `🆔` field ([added for dependencies](https://github.com/obsidian-tasks-group/obsidian-tasks/blob/main/docs/Getting%20Started/Task%20Dependencies.md), vault-unique) is opt-in; auto-generating IDs for every task is an [open feature request](https://github.com/obsidian-tasks-group/obsidian-tasks/issues/3347). The [Kanban plugin](https://deepwiki.com/obsidian-community/obsidian-kanban/1.1-getting-started) is the same shape: a board is one markdown file, `##` headings are lanes, cards are checkbox list items.

**How sync tools solve line identity:** they embed a marker in the line. Todoist sync plugins append `[todoist_id:: 12345]` inline fields or hidden `%%…%%` comments; new tasks carry a temporary local ID until the remote create succeeds ([obsidoist](https://github.com/0ximst1ll/obsidoist-plugin), [Sync Todoist](https://www.obsidianstats.com/plugins/sync-todoist)). Obsidian's native block IDs (`^ab12cd`) are the other anchoring primitive. **Lesson: nobody syncs unanchored lines; everyone converges on write-a-stable-ID-into-the-line.**

**The counterexample that matters:** [TaskNotes](https://tasknotes.dev/) is a growing one-note-per-task plugin — each task is a markdown file with YAML frontmatter (`status`, `priority`, `due`, `contexts`, `projects`), plus a command converting a checkbox line into a task file. It proves tasks-as-files is viable in Obsidian *when a plugin supplies the views*. It is almost exactly mem's entity model; mem should be format-compatible rather than compete.

## 2. Ground truth: Notion

Tasks in Notion are pages in a database with a [Status property](https://www.notion.com/help/guides/status-property-gives-clarity-on-tasks). The API does CRUD fine, but: option names/colors [can't be renamed via API](https://developers.notion.com/reference/update-property-schema-object), live validation bugs exist around the in-progress group ([notion-mcp-server #232](https://github.com/makenotion/notion-mcp-server/issues/232)), rate limits average [~3 req/s with 429 + Retry-After](https://onetwothreesend.com/notion-api-rate-limits-what-breaks-how-to-route-around/), children are paginated, and markdown round-trips are lossy — unsupported blocks degrade, payloads chunk at 100 blocks, and [concurrent writers corrupt pages](https://zenn.dev/ot43jp/articles/github-actions-notion-docs-sync?locale=en) (see also [altf4's post-mortem](https://altf4.blog/blog/2024-02-25-building-a-notion-to-markdown-tool-is-annoying-actually/)). **Lesson: Notion sync must be low-frequency, serialized, ID-anchored (`mem_id` property on the page), and tolerant of lossy content mapping — sync titles/status/links, never full bodies.**

## 3. The options, honestly

| Option | For | Against |
|---|---|---|
| **(a) `task` preset category** — one file per task | Agent-friendly; searchable/linkable; provenance for free; TaskNotes could render it | Capture friction; floods vault with tiny stale files — the *exact* pollution the cut targeted; schema gravity (due → recurrence → reminders → scheduler); duplicates better tools |
| **(b) one `backlog` entity per project, body = checkbox list** | Matches Obsidian culture; quick capture (`--append` or type in Obsidian); pollution bounded; body blocks indexed so items are searchable; `mem edit --replace` checks off a line, unique-match fails safely on duplicates | Items aren't entities: no per-item typed links/status/provenance; long bodies erode "human-scale"; concurrent human+agent edits (mitigated by str_replace no-match + rescan) |
| **(c) hybrid: lines capture, subagent promotes weighty items** | Exactly mem's curation-over-harvesting principle; promotion targets existing categories; `^blockid` gives a cheap intermediate (linkable without entity-fying) | Needs a subagent run; promotion criteria fuzzy — but errors low-stakes (line becomes wikilink, text preserved) |
| **(d) no core support; community plugin** | Purest scope discipline | Category half needs no plugin (declared categories exist); undocumented workflow = every user reinvents it badly. Plugin is right only for Notion transport |

**Recommendation: (b) as the documented v1 recipe, (c) as the v1.x subagent action, (d)'s plugin slot reserved for Notion transport. Never (a) as a preset.** Reframe: what's wanted back is not *tasks* but the **research backlog** — candidate directions. Those age gracefully (a stale idea is still an idea; a stale todo is a lie) and belong in semantic memory, linked to problems and papers. Execution tasks with deadlines stay in the task manager.

## 4. Exact shape

**v1 (zero code — docs/skill recipe):** `mem category add backlog` (no traits); one entity per project (`backlog-<project>`, `project:` set); body = checkbox list under a few headings; Tasks-plugin decorations welcome as opaque, indexed, round-tripped body text; the file can even *be* a Kanban board (the `kanban-plugin` frontmatter key round-trips as an unknown field).

Capture paths: type in Obsidian (rescan absorbs it); `mem save --id backlog-castle --append -m "- [ ] …"`; check off via `mem edit backlog-castle --replace "- [ ] try cosine…" "- [x] try cosine… ✅ 2026-07-21"`.

**v1.x (`backlog.review` — start as a documented `claude -p` recipe, extract to a plugin after real use):** one action, execution mode `job`, running the configured subagent command (same config pattern as `[plugin.paper] summary_agent`). Per project: sweep capture surfaces (configured daily-notes glob; the Notion database) → append new items with anchors → propose promotions → move `- [x]` lines to Done → write a review-report diff. **Trigger: on-demand only**; users bring their own cron — consistent with no-scheduling-in-v1. Baseline snapshot lives in the plugin blob dir.

## 5. Subagent-driven sync: honest assessment

**Where it shines:** no schema-mapping code (the agent reads Tasks-emoji, Dataview-bracket, Kanban, and Notion property formats natively, survives format drift); fuzzy dedupe ("fix NaN loss" ≈ "NaN loss at high lr") — what deterministic engines are worst at; semantic work in the same pass (promotion, linking, pruning). At personal scale the economics work: ~100 items ≈ a few thousand tokens; weekly runs cost cents.

**Where it's risky, plainly:** (1) **the baseline problem is not solved by intelligence** — without last-synced state, no reconciler can distinguish "added on A" from "deleted on B"; an agent will *guess*, confidently. (2) **Nondeterminism**: same divergence, different diffs on different runs. (3) **Silent loss** is the catastrophic mode (agent judges an item duplicate/done and drops it). (4) Partial failure mid-run. (5) Never a hot path — cost and Notion's ~3 rps forbid per-event syncing.

**Guardrails (each removes a failure class):**

1. **ID anchoring** — `%%notion:<page-id>%%` / `[mem:: 01JD…]` in lines; `mem_id` property on Notion pages. After first contact, matching is exact; fuzzy judgment applies only to new, unanchored items — precisely where judgment is wanted.
2. **Baseline snapshot** in the plugin blob dir; mem's side comes free from revisions + oplog. Three-way view, not two-way guess.
3. **Append-only bias, asymmetric by recoverability** — may add on either side; may update status on anchored pairs; **never deletes/rewrites on the Notion side** (no oplog, no undo); destructive mem-side edits allowed only because oplog/git recover them. Proposed removals go to the review report, not into effect.
4. **Dry-run default** — emit proposed diff; `--apply` executes; abort above a destructive-change cap.
5. **mem's write discipline** — idempotency keys, `--if-revision`, provenance `agent:backlog-review`, unique-match patching: every agent write auditable, retry-safe, fails closed on stale content. Notion side: anchor-check-before-create as the idempotency substitute.

Position as **"import/export with judgment", not bidirectional sync** — no convergence guarantee claimed or needed: mem is the curation home, Notion/daily-notes are capture surfaces, pull dominates.

## 6. Prior art

Thin, informatively so. Production task sync (Todoist plugins) is uniformly deterministic — embedded IDs, cursors, no LLM in the transport. LLMs appear only (i) at the capture edge ([Semantic Todoist Sync](https://community.obsidian.md/plugins/semantic-todoist-sync), one-directional); (ii) as human-invoked cross-system reviewers — the [Claude + Obsidian + Todoist weekly-review workflow](https://medium.com/@ehulse/connecting-the-dots-how-i-use-claude-to-run-weekly-reviews-across-obsidian-and-todoist-together-30069bea8198) via MCP is the closest match to `backlog.review`, notably periodic and human-in-the-loop; (iii) as vault organizers ([claude-obsidian](https://github.com/AgriciDaniel/claude-obsidian)). No system found uses an LLM as the merge engine of record for continuous bidirectional sync — consistent with the assessment: agents for matching and judgment, deterministic anchors for transport, humans for deletions.
