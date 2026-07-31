---
name: research-run-experiment
description: Run and own the lifecycle of one experiment — the single writer of experiment status and outcome in mem. Use when planning, submitting, monitoring, or concluding an experiment; when a job finishes, fails, or crashes and the result needs recording; when an experiment is blocked on a human decision (need-input) or resuming from one; when reconciling an experiment left running from a prior session; or when a finished run's hypothesis should move to supported or refuted. Enforces preconditions — hypothesis link, metric, baseline, acceptance criterion, protocol, GPU-hour and impact estimates — before anything is submitted, and calls research-compute for scheduling mechanics.
---

# Run and own an experiment

The unit of work in the pipeline, and the single writer of experiment `status`
and `outcome` in mem — no other skill changes either field. See `../README.md`
for the pipeline map and `research-memory` for write-safety mechanics
(revision guards, merge-not-replace, idempotency).

**Delegation:** never for status transitions — this skill owns a strict
read-modify-write machine, and a concurrent writer would produce a revision
conflict on the exact record it exists to protect. Post-run log and metric
crunching may be delegated to a subagent if your harness supports it, but the
write back to mem always happens in the thread that owns the transition.

## CLI only

Every status change is `mem --json read <id>` immediately followed by
`mem save --id <id> --status <next> --if-revision <rev>`. Never change status
or outcome through any other path — not MCP, not raw HTTP, not Notion, not
Obsidian, not a direct frontmatter edit — even when those are connected and
convenient for reads. On a revision conflict, read again, reconcile the newer
content with what you were about to write, and retry with the new revision.

## Preconditions before anything runs

Before an experiment leaves `open`, its entity must carry:

- a `tests` link to a hypothesis
- a metric
- a baseline
- an acceptance criterion
- a protocol
- `estimated_gpu_hours`
- `estimated_impact`

Code lives on a `research/<slug>` branch, driven by configs and CLI args —
never hardcoded values. If any precondition is missing, fill it and save the
experiment before moving it to `running`; do not submit against an
underspecified record.

## The status machine

Every transition is the same shape: read, then save with the new status and
the revision just read.

| From | To | When |
|---|---|---|
| `open` | `thinking` | planning or protocol refinement starts |
| `thinking` | `running` | submission succeeded — the **same save** records the job id and run id in the body, so the record is never ahead of reality |
| `running` | `need-input` | blocked on a human decision — the question is written into the body |
| `need-input` | `running` | resumed |
| `running` | `done` | results are in — always with `--outcome` |

The `thinking` → `running` save is the one to get right: submit the job
first, confirm it was accepted, then make one call that sets
`--status running` and appends the job id and run id to the body in the same
command. Two separate calls leave a window where the record claims `running`
with nothing to reconcile it against if the session ends in between.

## Invariants

- **Never leave an experiment in `running` with nothing to reconcile against.**
  A session may legitimately end with a job still in flight, but only if the
  body carries the job id so the next session (or `research-audit`) can
  resolve it.
- **A failed or crashed run is still knowledge.** Resolve it explicitly: move
  to `done` with `--outcome inconclusive` and the failure mode recorded in the
  body, or back to `thinking` if it is being re-planned. Never leave it
  abandoned in `running` or `need-input`.
- **Record actual GPU hours against the estimate**, in the body, next to the
  original `estimated_gpu_hours`. That comparison is what makes the next
  estimate better; it is the only place the actual figure is recorded, since
  the schema only tracks the estimate as a structured field.
- **Propagate before finishing.** After `done`, move the tested hypothesis to
  `supported` or `refuted` and link the experiment to the papers and datasets
  it used. Refutations are the cheapest result to lose and the most expensive
  to rediscover — do not skip this because the run "didn't work."

## Calling research-compute

Hand submission mechanics to `research-compute`: local smoke test, interactive
verification, batch submission, queue monitoring. It reports back job id,
state, and log locations; it never touches mem. Fold what it reports into the
same save that advances status — see the `thinking` → `running` row above.

## Reconciling an experiment found already running

At the start of work on an experiment, if it is already `running`, do not
assume the prior session's job is still alive. Read the job id from the body,
ask `research-compute` to check its current state, and resolve accordingly:
completed with usable results → `done` with `--outcome`; still legitimately in
flight → leave it, nothing to do; dead with no result → `done` with
`--outcome inconclusive` and the failure recorded, or `thinking` if it needs
re-planning. Never leave a stale `running` status standing once you know it no
longer matches reality.

## Before you finish

- The experiment is `done` with an `--outcome` (or `need-input` with the
  blocking question recorded in the body).
- Results, actual GPU hours, and run/commit ids are in the body.
- The tested hypothesis has moved to `supported` or `refuted` when the
  evidence supports it.
- The experiment is linked to the papers and datasets it used.
- Report the entity IDs touched and the final status/outcome.
