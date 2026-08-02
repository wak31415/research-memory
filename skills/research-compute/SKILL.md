---
name: research-compute
description: Scheduling discipline for submitting compute jobs to a batch scheduler — debug locally, verify with a small interactive job, then submit at scale. Use when submitting jobs, requesting GPUs or nodes, writing or reviewing batch/submission scripts, checking a job queue, monitoring a running job, or deciding whether a script is ready to scale up. Resolves site-specific details (partitions, accounts, module loads, storage paths, fairshare tooling) from a project override, a bundled placeholder, or by asking the user. Reports job state back to the caller — it never writes experiment status or outcome in mem; that belongs to research-run-experiment.
---

# Compute submission discipline

Generic scheduling discipline for any batch scheduler, plus a site-specific
placeholder resolved per project. Called by `research-run-experiment` for
submission mechanics; see `../README.md` for the pipeline map.

**Delegation:** no — submission needs the user in the loop.

## Resolve site details, in order

1. A project-local override — `docs/cluster.md`, or a path named for this
   purpose in the project's CLAUDE.md or AGENTS.md.
2. `references/cluster.md` in this skill's directory.
3. If both are still the unfilled placeholder, ask the user for partitions or
   queues, the account or project code, GPU types, module loads or
   environment activation, storage paths, and fairshare or quota tooling —
   then offer to write the project-local override so future runs skip the
   question.

Do not invent scheduler flags, account names, or paths that aren't in one of
these three places.

## Discipline

1. **Debug locally first.** No scheduler involved for the first pass — catch
   trivial bugs where iteration is instant and cheap.
2. **Interactive smoke test.** A small allocation (1-2 GPUs, or the smallest
   resource unit that exercises the real code path) with a short walltime.
   Confirm the script runs end to end, resources are actually used, and any
   distributed communication works before trusting it with a real budget.
3. **Only then submit at scale.** Never scale an unverified script directly to
   a large batch job — the smoke test is what makes the batch submission safe
   to leave unattended.
4. **Conservative wall time.** Request only what the job plausibly needs.
   Under-requesting kills a job mid-run; over-requesting blocks the queue for
   others and wastes fairshare/priority even when cancelled early.
5. **Monitor the queue.** Check job state regularly once submitted. Cancel
   failing or stalled jobs promptly rather than letting them burn quota.
6. **Approval gate before large jobs.** Get explicit user approval before
   submitting anything estimated over a GPU-hour threshold (site-defined in
   the resolved cluster reference, or ask) or spanning more than two nodes.
   Do not infer approval from context — ask explicitly and wait for a reply.

## Reporting back

Report job id, current state (queued, running, completed, failed), resource
footprint actually used, and log locations to the caller — normally
`research-run-experiment`, which folds this into the same save that advances
the experiment's status. Never write experiment status or outcome to mem from
this skill; that write belongs to `research-run-experiment` alone, even when
the job just submitted or just finished.

## Before you finish

Nothing — it reports, it does not write.
