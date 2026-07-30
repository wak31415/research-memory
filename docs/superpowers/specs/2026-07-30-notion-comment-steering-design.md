# Notion comment steering

Feed human decisions made as Notion comments back to agents — steering a live
agent when one is listening, and launching a fresh one when none is.

## Problem

An agent blocked on a human decision has no return path. It records the
question (`experiment.status = need-input`, question in the body) and stops.
The human sees it in the "⚡ Needs your decision" view and replies — in a Notion
comment, because that is where they already are — and nothing happens.

The hard part is not ingesting the comment. It is that the agent that asked may
or may not still exist when the answer lands. A live session holds context worth
steering; a finished session is gone and its work must be re-derived from mem.
mem must tell these apart without becoming an agent supervisor.

## Principle: claims, not liveness

mem never asks whether an agent is alive. Direct liveness tracking is either
fragile (heartbeat leases misread a long tool call or a context compaction as
death) or couples mem to one runtime (`claude agents` knows which sessions are
blocked, but says nothing about a Managed Agents session, and mem is meant to be
runtime-portable).

The observable question is *"did anyone pick this up within a grace period?"*
That reduces to one atomic statement:

```sql
UPDATE questions SET state='claimed', claimed_by=?, claimed_at=?
 WHERE id=? AND state='answered'
```

A live agent claims and wins; the watchdog's later attempt no-ops. Nobody was
listening; the watchdog wins and escalates. Liveness is an emergent property of
who took the answer, not a fact anyone maintains. With no subscriber at all the
system degrades cleanly into scheduled cold pickup.

## Architecture: two hops, deliberately separate

```
Notion ──(hop 1: webhook or one poller)──> mem ops.db ──(hop 2: per agent)──> agent
```

**Hop 1 is workspace-wide.** One poller (or webhook receiver) for the whole
workspace. It is the single place the author allowlist is enforced and the
single place the integration's own replies are filtered out.

**Hop 2 is per-agent and hits local SQLite.** It is nearly free, so a 5s
interval is reasonable — where polling Notion at 5s per agent would exhaust the
rate limit, since `NotionClient` throttles per client instance and separate
agent processes do not share that throttle.

`mem question watch <id>` performs **both** hops when no server is running, and
only the cheap local hop when a server is already ingesting. Same semantics
either way; the server is an optimization, not a requirement.

The feed cursor is the monotonic `questions.id` of the last row the subscriber
saw in a terminal-for-it state, so `watch` is a plain
`WHERE id > ? AND state = 'answered'` scan with no extra bookkeeping. Each
emitted line is one event for `Monitor`; the command runs until stopped.

Defaults, all configurable: local feed poll **5s**; workspace Notion poll
**30s** (respecting the 3 req/s client throttle); watchdog grace **10 min**
after `answered`; ask TTL **7 days** before `orphaned`.

### Why polling, not WebSocket

`Monitor` supports a native `ws` source and would be lower latency. Polling wins
on two grounds. Operationally, an armed `Monitor` is visible in the agent view
and in `TaskList`, while a WebSocket connection is invisible — and this is a
system whose failure mode is "nobody was listening," which you need to be able
to see. Architecturally, a ws endpoint requires fan-out from the job worker
thread to loop-side connections, which collides with the existing invariant that
unlocked DB reads are safe only on the event-loop thread.

The feed's cursor semantics are kept transport-agnostic so a ws endpoint can be
added later without touching the state machine.

## State machine

```
┌────┐
│open│
└┬─┬─┘
 │┌▽──────────┐
 ││ answered  │
 │└┬─────────┬┘
 │┌▽────────┐│
 ││escalated││
 │└┬────────┘│
 │┌▽─────────▽─┐
 ││  claimed   │
 │└┬───────────┘
 │┌▽───────┐
 ││resolved│
 │└────────┘
┌▽───────┐
│orphaned│
└────────┘
```

| Transition | Trigger |
|---|---|
| `open` → `answered` | allowlisted comment lands in the question's `discussion_id` |
| `answered` → `claimed` | a subscriber wins the claim |
| `answered` → `escalated` | grace elapsed; the watchdog won the claim instead |
| `escalated` → `claimed` | a fresh agent takes the escalated question |
| `claimed` → `resolved` | the agent replies in-thread and reports what it did |
| `open` → `orphaned` | ask TTL elapsed with no answer |

## Components

### 1. Question state (core, ops.db)

`questions` is an **ops.db table, not a mem category and not a frontmatter
field.** A pending question is workflow state with a lifecycle — it belongs
beside `jobs`, `events`, and `oplog`. The question *text* stays in the entity
body, where `research-run-experiment` already requires it, and in the Notion
comment. ops.db holds only correlation and state.

```sql
CREATE TABLE IF NOT EXISTS questions (
  id INTEGER PRIMARY KEY,
  entity_id TEXT NOT NULL,
  discussion_id TEXT NOT NULL UNIQUE,
  state TEXT NOT NULL,              -- open|answered|claimed|escalated|resolved|orphaned
  asked_at TEXT NOT NULL,
  question_text TEXT NOT NULL,
  answered_at TEXT, answer_comment_id TEXT, answer_text TEXT,
  claimed_at TEXT, claimed_by TEXT,
  resolved_at TEXT, escalate_job_id INTEGER
);
```

Added to `_SCHEMA` as `CREATE TABLE IF NOT EXISTS`, which is additive and needs
no `OPS_SCHEMA_VERSION` bump — the version gate exists to trigger a destructive
wipe, and this change does not warrant one. Any later column addition follows
the `_migrate_jobs_last_error` precedent.

The `discussion_id` UNIQUE constraint makes ingest replay-safe.

### 2. Backend comment capability

Two new optional capabilities on the storage backend, alongside the existing
presentation assets seam:

- `post_comment(ref, text) -> discussion_id`
- `poll_comments(ref, since) -> list[Comment]`

Notion implements both over `/v1/comments`. The file/Obsidian backend
implements them over a marker region or sidecar. A backend implementing
neither raises, and `question.ask` degrades to recording the question in the
body only.

The agent-facing verb stays backend-neutral (`mem question ask`, `mem question
watch`) — an agent must never know which backend it is on. Notion-specific
plumbing stays namespaced, matching the existing `notion.events.ingest` split.

### 3. Comment ingest lane (Notion plugin)

New `ActionSpec`, mirroring `notion.events.ingest`'s contract — the receiver
owns authentication and normalization; mem takes normalized records:

```
notion.comments.ingest  {cursor, comments: [
    {comment_id, discussion_id, page_id, author_id, created_time, text}]}
```

Resolves `page_id → ref → entity_id` through the existing `state["pages"]`
reverse map (`_ref_for_page`), dedupes on `comment_id`, and emits
`notion.comment.received` on the EventBus.

**This must not reuse the `dirty_pages` lane.** A comment does not change page
revision, so the dirty-page rescan would find nothing changed and silently drop
the event. Separate lane, separate state.

A **poll fallback** over `GET /v1/comments?block_id=` feeds the same action.
This is deliberate insurance: it is not yet confirmed that Notion emits
`comment.created` for thread replies (see Open questions), and the poll path
means the design survives if webhooks disappoint.

### 4. Question actions (core)

| Action | Does |
|---|---|
| `question.ask` | writes the row, calls `post_comment`, returns `question_id` + `discussion_id`, schedules the TTL job |
| `question.claim` | the atomic UPDATE above; returns whether the claim won |
| `question.resolve` | replies into the same `discussion_id` so the human sees closure where they commented |
| `question.list` | open/answered/escalated questions, for cold pickup and `research-audit` |

All four are `ActionSpec`s, so they reach CLI, MCP, and HTTP through the single
existing registry with no per-transport work.

### 5. Watchdog and cold launch

On `answered`, enqueue a job with `run_after = answered_at + grace`. `JobQueue`
already supports `run_after` for backoff, so this is nearly free. The handler
attempts the claim; losing means a live agent got there first and the job
no-ops.

Winning marks the question `escalated`. **Auto-launch is built but defaults
off**, gated on both the author allowlist and an explicit config key. When
enabled it fires `POST /v1/code/triggers/{id}/run` with the question id, and a
templated routine re-derives from mem. When disabled, `escalated` questions
surface through `question.list`, `research-audit`, and the "⚡ Needs your
decision" view for manual pickup.

### 6. `need-input` across categories

Only `experiment` currently carries `need-input`. A blocked `problem` or
`hypothesis` has no status to sit in, and Notion views filter on properties.

**Decision: add `need-input` to every category's status vocabulary** in
`PRESETS`. `schema.py` already handles this additively via
`select_option_additions` / `select_option_updates`, so the change is
`PRESETS` plus `mem schema apply`, plus a `STATUS_COLORS` entry per category.

*Recorded tradeoff:* this overloads `status`, which carries lifecycle meaning —
an experiment that is `running` **and** blocked can only be one of the two, so
the blocked state erases the lifecycle state until it is restored. The
alternative considered was a derived managed property maintained from the
`questions` table, decoupling the two facts at the cost of one managed property
in the Notion schema. The vocabulary approach was chosen for its far smaller
footprint. If the lost lifecycle state proves painful, the derived property is
the migration path.

*Known gap:* `paper` and `dataset` are `external=True` with no status trait at
all, so they cannot carry the marker. Questions on those entities are
discoverable only via `question.list` and `research-audit`, not from a Notion
view. Accepted for v1.

### 7. Agent contract (skills)

Slots into `research-run-experiment`'s existing `running → need-input →
running` transition. `research-run-experiment` remains the **only** writer of
experiment `status` and `outcome`; mem writes only `questions` rows, so the
single-writer rule is intact.

- Setting `need-input` also calls `question.ask` and arms a persistent
  `Monitor` on `mem question watch <id>`.
- A feed event triggers `question.claim`. Won: incorporate the answer and
  continue. Lost: stand down, another agent has it.
- "Before you finish" grows one line: every question asked is `resolved` or
  explicitly handed off. This extends the existing **no dangling state** rule.

`Monitor`'s documented semantics — events "are not replies from the user, even
if one lands while you're waiting for the user to answer a question" — align
with the security posture below: an arriving comment is data, not the
operator's voice.

## Error handling and guardrails

**Author allowlist at ingest.** Non-allowlisted comments are recorded but never
flip a question to `answered`. Without this, anyone with comment access to the
workspace can steer an autonomous agent. This is the primary prompt-injection
control and it gates auto-launch.

**Filter the integration's own author id.** Otherwise `resolve` → bot reply →
ingest → `answered` is an infinite loop.

**Untrusted text.** Comment text reaching an agent is quoted as untrusted input,
never interpolated as instruction.

**Unresolvable pages.** A comment on a page with no `_mem_ref` is recorded as
unattached rather than failing the batch — matching how `sync_backend` contains
a single bad entity without aborting the scan.

**TTL.** A question with no answer inside its TTL becomes `orphaned` so it
cannot pin a subscriber forever.

## Testing

- **Claim atomicity** is the load-bearing test: concurrent claim attempts
  against one `answered` row, exactly one winner. Also the watchdog-loses and
  watchdog-wins paths.
- **Ingest replay:** the same `comment_id` twice is a no-op; the `discussion_id`
  UNIQUE constraint holds.
- **Bot-reply loop:** a comment authored by the integration never produces
  `answered`.
- **Allowlist:** a non-allowlisted comment records but does not answer.
- **Backend capability:** Notion posts and polls against a fake client; the file
  backend degrades without raising through `question.ask`.
- **State machine:** every transition in the table above, plus TTL → `orphaned`.
- Live Notion tests follow the existing prefix-and-archive fixture policy and
  stay skipped unless explicitly enabled.

## PR split

Each stays inside the 200-line cap (skill Markdown is exempt).

1. `questions` table, state machine, `question.claim` atomicity
2. `question.ask` / `resolve` / `list` actions + backend comment capability
3. `notion.comments.ingest` + page→ref resolution + dedupe + allowlist + bot filter
4. Notion comment poll fallback and cursor
5. `mem question watch` CLI and the local feed cursor
6. Watchdog job, `escalated` state, opt-in auto-launch behind config
7. `need-input` in `PRESETS` + `STATUS_COLORS` + schema apply path
8. Skill updates to `research-run-experiment` and `research-audit`

## Open questions

To verify against a scratch workspace before building past PR 3 — each could
change the ingest design:

- Does Notion emit `comment.created` webhooks for **replies** in an existing
  discussion, or only for new top-level comments?
- Do **resolved** comment threads remain retrievable via
  `GET /v1/comments?block_id=`? If they drop out, human-side resolution cannot
  be detected and the poll fallback needs a different completion signal.
- Can a discussion be resolved programmatically? If not, `question.resolve`
  replies in-thread and the human closes it manually.
- Which integration capabilities are required (read comments, insert comments),
  and must the integration be explicitly shared to each page?
