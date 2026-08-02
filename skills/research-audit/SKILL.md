---
name: research-audit
description: Reconcile mem against reality and report drift before fixing anything. Use after crashed runs, manual vault edits, or interrupted sessions, and as the first step of research-auto before starting new work. Runs mem sync, then checks for experiments stuck in running with a dead job, done experiments missing an outcome or results, hypotheses whose experiments all finished without the hypothesis being resolved, papers with no project membership or no links, papers with an incomplete digest or a missing bibtex, and links to entities that no longer resolve. States the concrete remediation and owning skill for every finding, and applies a fix only when the user approves it.
---

# Audit research memory for drift

The exit-condition table in `../README.md` makes currency the intent of every
skill in this pack; this skill makes it checkable. Drift happens anyway —
crashed runs, manual vault edits, interrupted sessions — and nothing else in
the pack goes looking for it. See `research-memory` for the write mechanics
(revision guards, merge-not-replace) used below.

**Delegation:** no — a read-and-report sweep that must present to the user.

## Sync first

```bash
mem sync
```

Humans edit the Markdown vault directly. Run this before any of the checks
below, or you're judging entities against a stale index rather than the
current vault.

## What to check

For each category, the detection command, what marks it a finding, and who
fixes it.

### Experiments stuck in `running`

```bash
mem list experiment --status running
mem --json read <experiment-id>
```

The job id lives in the body (`research-run-experiment` records it in the same
save that sets `running`). If the body has no job id, or the job is no longer
alive, the status is stale.

**Owner: `research-run-experiment`.** Experiment `status` and `outcome` are
its exclusive writes — report the finding and hand off, never resolve it
here even with approval. It closes the record as `done` with `--outcome
inconclusive` and the failure noted, or moves it back to `thinking` if the
run is being re-planned.

### `done` experiments with no outcome or no results

```bash
mem list experiment --status done
mem --json read <experiment-id>
```

Finding: `outcome` is unset, or the body has no results, actual GPU hours, or
run/commit ids.

**Owner: `research-run-experiment`**, same reason as above.

### Hypotheses stuck behind finished experiments

```bash
mem list hypothesis --status untested
mem list hypothesis --status testing
mem read <hypothesis-id> --with-links
```

Finding: every experiment linked `tests` → this hypothesis is `done` with an
outcome recorded (confirmed by the previous check), yet the hypothesis is
still `untested` or `testing` — the propagation step was missed.

**Fixable directly, on approval.** Hypothesis status is not one of the fields
restricted to a single writer — only experiment `status`/`outcome` is. Read
the resolved experiment(s)' outcome and body, read the hypothesis, and save:

```bash
mem --json read <hypothesis-id>
mem save --id <hypothesis-id> --status supported|refuted --if-revision <rev>
```

If multiple linked experiments disagree, or the evidence doesn't clearly
support one direction, stop and report only — do not guess.

### Papers with no project membership, or linked to nothing

```bash
mem list paper --all-projects
mem read <paper-id> --with-links
```

Finding: `projects` is empty, or no relation of any type touches the paper.

**Membership is fixable directly, on approval**, when the intended project is
unambiguous (a single project in the vault, or the paper's own relevance
section already names it) — read `projects`, merge, save with
`--if-revision`, per the merge-not-replace rule.

**A paper linked to nothing needs a judgment call** about what it should
connect to — a problem, hypothesis, or experiment. When that isn't already
evident, don't guess a link: hand off to `research-add-paper`, which owns
establishing relevance.

### Papers with an incomplete digest or a missing bibtex

```bash
mem list paper --all-projects
mem --json read <paper-id>
```

Finding: `paper.digest_status` is not `complete`, or `paper.bibtex` is
missing.

**Owner: `research-digest-paper`** for the digest, **`research-add-paper`**
for the bibtex. Both require new work — reading the full text, resolving the
publication venue — so report and hand off; never fabricate either here.

### Entities referencing IDs that no longer resolve

```bash
mem read <entity-id> --with-links
mem read <linked-id>
```

Finding: a linked id that no longer reads.

**Fixable directly, on approval**, when the correct target is evident (an
entity was merged or renamed) — re-point with `mem link <entity-id>
<correct-id> --type <same-type>`. Otherwise remove the stale relation. If the
right target isn't obvious, report only.

## Report, then fix only what's approved

Present every finding before changing anything, grouped by the categories
above, each with its concrete remediation and owning skill or CLI command.
Say plainly which findings this skill can apply directly and which require
handing off to another skill. An auditor that silently rewrites state is
worse than the drift it's correcting — the whole value of this skill is that
its report is trustworthy enough to act on without re-checking.

Apply only what the user approves. Direct fixes go through the same
read-then-save-with-`--if-revision` discipline as everywhere else in the
pack, or `mem link`/`mem edit` for relations. Fixes that belong to another
skill are never applied here, regardless of approval — approval changes
whether the user wants the fix, not who is allowed to write it.

## Before you finish

- Every finding was reported before any fix was attempted.
- Only user-approved fixes were applied, each through the correct
  discipline — revision-guarded save, merge-not-replace, or a named handoff.
- Experiment `status` and `outcome` were never written here, approved or not.
- Report what was found, what was fixed, and what was handed off to which
  skill for the user to run next.
