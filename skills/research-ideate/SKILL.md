---
name: research-ideate
description: Turn a research question, observation, or paper-exposed gap into a triaged set of hypotheses and proposed experiments in mem. Trigger when the user wants to brainstorm research directions, explore what methods or approaches could address a problem, generate and compare candidate hypotheses, decide what to try next, or extend an existing problem once its earlier directions are refuted or exhausted. Do NOT use once a concrete experiment is already chosen and just needs to be run (that is research-run-experiment), when the ask is only to find or add papers with no problem framing yet (research-find-papers, research-add-paper), or when scaffolding a new repository (research-init).
---

# Ideate research directions

Turns a research question into a `problem` entity, several independently
developed `hypothesis` entities, and — for the ones that survive scrutiny —
proposed `experiment` entities. See `../README.md` for the pipeline map and
`research-memory` for write safety.

**Delegation:** yes, three separate fan-outs — one per candidate field, one
per candidate direction, and one independent assessor. Delegate each to a
subagent if your harness supports it; otherwise run every branch inline, one
at a time, and still hold the fresh-eyes judgment for last.

## Search first

Before proposing anything, check whether this question already has memory:

```bash
mem search "<topic>" --category problem,hypothesis
mem list hypothesis --status refuted --project <key>
```

If an open `problem` already covers this question, read it (`mem read <id>
--with-links`) and extend it rather than creating a duplicate. If a candidate
direction already exists as a `refuted` hypothesis, do not re-propose it
unchanged — read why it was refuted and let that shape the new directions.

## Frame the problem

Save one `problem` entity for the research question, status `open`. The body
carries the framing, the status quo, and the concrete sub-questions — enough
that a subagent with no other context can work from it alone.

```bash
mem save --category problem --status open --title "<research question>" \
  -m "<framing, status quo, concrete sub-questions>"
```

## Survey the fields

Identify the fields or method areas plausibly relevant. **Fan-out 1:** one
subagent per candidate field, each surveying that area and returning a
compact summary of the methods worth considering — not the papers
themselves. Literature is pulled through `research-find-papers` and
`research-add-paper`, so it lands in mem as `paper` entities; the surveying
agent returns only its summary and the paper ids it drew on.

Mem-native, no local files: do not create `./background/`,
`./method-ideas/`, or any scratch directory. Background material lives in
`paper` entities and the problem body — this is a deliberate break from
older, file-based ideation workflows.

## Develop each direction independently

**Fan-out 2:** one subagent per candidate direction, each developing one
complete, coherent methodology on its own, with no shared drafting. This is
the fan-out that pays off most, because a single thread converges on its
first workable idea and stops looking for a better one.

Each subagent's brief: the claim, a falsifiable prediction, a methodology
sketch (pseudocode where it clarifies), and the known weaknesses. Each agent
saves its own hypothesis and links outward from it:

```bash
mem save --category hypothesis --status untested --title "<direction>" \
  --link <problem-id>:addresses \
  -m "<claim, falsifiable prediction, methodology, weaknesses>"
mem link <new-hypothesis-id> <paper-id> --type based-on
```

Per the write-safety rule this is conflict-free: `mem link` writes only the
source entity's frontmatter, and here the hypothesis is always the source.
Every parallel agent writes its own new entity and only ever links outward
from it — none of them writes the shared `problem`. Do not "optimize" this
into one agent collecting every direction and writing a single shared
update; that turns a conflict-free fan-out into a contended one.

## Triage into experiments

Only the most promising directions earn a proposed `experiment` — this
triage is the point of the skill, not an afterthought. Do not create one
experiment per hypothesis. For each direction that clears the bar:

```bash
mem save --category experiment --title "<validation run>" \
  --link <hypothesis-id>:tests \
  --estimated-gpu-hours <n> --estimated-impact high|medium|low \
  -m "<metric, baseline, acceptance criterion, minimal protocol>"
```

New experiments default to status `open`; leave it there. Estimate GPU hours
from the protocol itself, not by reflex, and state in the body what the
estimate assumes (batch size, steps, hardware). This skill creates
experiments — it never advances their status. `research-run-experiment` is
the only skill that moves one to `thinking`, `running`, or `done`.

## Judge with fresh eyes

**Fan-out 3:** a subagent that developed none of the directions reads them
back from mem — the problem and every hypothesis linked `addresses` to it —
and judges whether at least one methodology is actually solid. Its judging
dimensions come from the problem itself (what would make an approach
convincing here), not a fixed rubric or a 1–10 score.

This must be a separate agent: whoever wrote a method is the worst judge of
it. If nothing clears the bar, the assessor says so plainly and ideation
loops back to developing or refining directions — it does not round up to
declare success.

Do not mandate a number of directions ahead of time. Two strong ones beat
five weak ones, and the field survey may turn up only one viable area.

## Record and report

Append the assessment and the recommended direction(s) to the `problem`
body. Report every entity id created — the problem, each hypothesis, and
each proposed experiment — plus which one the assessor favored.

## Before you finish

Confirm in mem:

- One `problem`, status `open`.
- Each direction is a `hypothesis`, status `untested`, linked `addresses` →
  problem and `based-on` → the papers it drew on.
- Promising directions have an `experiment`, status `open`, linked `tests` →
  hypothesis, with `estimated_gpu_hours` and `estimated_impact` set and
  metric/baseline/acceptance criterion/protocol in the body.
- The problem body carries the independent assessment and recommendation.
- No local scratch directory was created.
- Report the entity ids touched.
