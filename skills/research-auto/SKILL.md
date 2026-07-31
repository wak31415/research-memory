---
name: research-auto
description: Drive the end-to-end research loop across many experiments — reconcile memory, pick the next experiment by impact against cost, implement it on a branch, run it to resolution, and hand off to writing. Use for hyperparameter sweeps, ablation studies, benchmark comparisons, or any multi-experiment research loop where the next step depends on the last result — "run a sweep", "try different configurations", "iterate until we know", "keep exploring this hypothesis". Do NOT trigger for a single one-off training run, an already-scoped experiment (use research-run-experiment directly), or simple script execution.
---

# Drive the research loop end to end

This skill sequences the rest of the pipeline; it does not do the work
itself. Every step below is a call to a sibling skill that owns its own
memory writes. See `../README.md` for the pipeline map and the full exit
condition for this skill: reconciliation clean, no experiment stuck in
`running`.

**Delegation:** no direct fan-out — it delegates by calling skills, which
decide for themselves whether to fan out internally. Do not nest subagents
around a skill call.

## The loop

0. **Reconcile first.** Run `research-audit`. Resolve or explicitly defer
   every finding before starting anything new — picking the next experiment
   against a stale record wastes the run.
1. **No viable hypothesis to test?** Hand off to `research-ideate` and resume
   once it returns a triaged set of experiments.
2. **Reimplementing prior work?** Run `research-add-paper` on the reference
   paper first, and locate its reference implementation before writing new
   code against it.
3. **Select the next experiment.** Weigh each open experiment's
   `estimated_impact` against its `estimated_gpu_hours`; prefer the
   highest-impact, lowest-cost candidate whose hypothesis isn't already
   `supported` or `refuted`.
4. **Implement on `research/<slug>`.** Configs and CLI args only — no
   hardcoded values, no one-off scripts. This is the branch convention
   `research-run-experiment` checks for at its own preconditions gate.
5. **Run it.** Loop `research-run-experiment` — open → thinking → running →
   done — until the hypothesis resolves. If it lands on `need-input`, surface
   the blocking question instead of starting a different experiment around
   it.
6. **Present, then decide.** Report the result against the hypothesis's
   acceptance criterion. Ask before merging `research/<slug>` — win or lose.
   On approval, loop back to step 3 for the next experiment, or hand off to
   `research-write-paper` once the problem has enough resolved hypotheses to
   write up.

## Guardrails

Each of these belongs to the skill that enforces it; this list exists so the
loop never routes around one of them by going a level lower.

- **No unapproved large jobs.** `research-compute`'s approval gate
  (GPU-hour threshold, node count) is not optional — don't ask
  `research-run-experiment` to submit around it.
- **No unapproved merges.** Step 6's approval is required every time,
  including negative results the user still wants recorded on the main
  branch.
- **Experiment tracking stays on.** Every run this loop starts should log to
  the project's tracker; don't let `research-run-experiment` submit a job
  that isn't instrumented.
- **Configs, not hardcoded values.** Enforced at step 4 and again by
  `research-run-experiment`'s own preconditions — catching it twice here is
  deliberate, not redundant.

## Before you finish

- `research-audit` reports clean, or every remaining finding was explicitly
  deferred with the user's knowledge.
- No experiment is left in `running` or `need-input` without enough context
  in the body for the next session to resume it.
- Report which hypotheses moved this loop, what's queued next, and whether
  the project handed off to `research-write-paper`.
