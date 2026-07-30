# Research pipeline skills

A pack of agent skills that structure a research project — ideation, literature,
coding, experimentation, writing — on top of [`mem`](../README.md), so the
project's memory stays current as a step in the work rather than an afterthought.

The skills are agent-agnostic. Canonical files live here; `.claude/skills/` and
`.agents/skills/` are symlink farms pointing back at them.

## Install

```bash
npx skills add <owner>/research-memory --all      # any of ~27 agents
```

Or symlink by hand into whichever directory your agent reads:

| Agent | Project | Global |
|---|---|---|
| Claude Code | `.claude/skills/<name>` | `~/.claude/skills/<name>` |
| Codex | `.agents/skills/<name>` | `~/.agents/skills/<name>` |
| Gemini CLI | `.agents/skills/<name>` | `~/.agents/skills/<name>` |
| Antigravity | `.agents/skills/<name>` | `~/.gemini/config/skills/<name>` |

Claude Code does not read `.agents/skills/`, which is why both farms exist.

## Invoking

Skills are referred to by bare name throughout. Prefix per your agent: `/name`
in Claude Code, `$name` in Codex, `/name` in Gemini. Most trigger on their
description without being named.

## The pipeline

```
                    research-auto  ──────────── orchestrates everything below
                          │
  ideation      research-ideate ──────┐
                          │           │
  literature    research-find-papers ─┴─ research-add-paper ─ research-digest-paper
                          │
  coding        research-init
                          │
  experiment    research-run-experiment ─ research-compute
                          │
  writing       research-write-paper

  always        research-memory (how to write)   research-audit (is it current?)
```

| Skill | Does |
|---|---|
| `research-memory` | Reference: how to read and write mem safely |
| `research-ideate` | High-level idea → problem, hypotheses, triaged experiments |
| `research-find-papers` | Citation-graph expansion from a seed paper |
| `research-add-paper` | Ingest a paper, digest it, resolve BibTeX, link it |
| `research-digest-paper` | Turn ingested full text into a reimplementation digest |
| `research-init` | Bootstrap a new research repo wired to mem |
| `research-run-experiment` | Run one experiment; owns its status machine |
| `research-compute` | How to schedule jobs on your compute |
| `research-write-paper` | Set up the manuscript repo; generate every figure |
| `research-auto` | Drive the loop end to end |
| `research-audit` | Find and fix drift between memory and reality |

## The memory contract

Three rules hold across every skill.

**1. Single writer per field.** `research-run-experiment` is the only skill that
writes experiment `status` and `outcome`. `research-compute` reports job state
back to it and never writes status itself.

**2. Purposeful reads.** Search memory where it prevents a concrete failure — a
duplicate paper, a re-run of a finished experiment, a re-proposal of a refuted
hypothesis. Not as a ritual at the top of every skill.

**3. No dangling state.** Every skill ends with a "Before you finish" checklist
and reports the entity IDs it touched.

### Exit conditions

What must be true in mem when each skill finishes:

| Skill | Memory must be true |
|---|---|
| `research-ideate` | one `problem` (open); each direction a `hypothesis` (untested) linked `addresses`→problem and `based-on`→papers; promising ones have an `experiment` (open) linked `tests`→hypothesis, with GPU hours and impact set |
| `research-find-papers` | the seed paper carries a dated sweep note listing candidates considered *and rejected, with reasons* |
| `research-add-paper` | `paper` entity with a complete digest, `paper.bibtex` and `paper.citation_key`, project membership, a relevance section, and at least one typed link |
| `research-digest-paper` | the paper's `digest_status` is `complete` |
| `research-init` | a `project` entity exists and `.mem.yaml` names it |
| `research-run-experiment` | the experiment is `done` with an `outcome` (or `need-input` with the question recorded); results, actual GPU hours, and run/commit ids in the body; the tested hypothesis moved to `supported` or `refuted` |
| `research-compute` | nothing — it reports, it does not write |
| `research-write-paper` | the `project` carries a `manuscript` table; every `\cite{}` has a `paper` entity linked `references` |
| `research-auto` | reconciliation clean; no experiment stuck in `running` |
| `research-audit` | reported, and fixed whatever the user approved |

### Vocabulary

Categories `problem`, `bug`, `hypothesis`, `experiment`, `paper`, `dataset`,
`project`. Experiment status `open | thinking | running | need-input | done`;
outcome `promising | negative | inconclusive`; impact `high | medium | low`.
Relations `addresses`, `tests`, `resolves`, `based-on`, `references`,
`relates-to`. The pack adds no categories of its own.

## Subagent policy

**Delegate when** the work reads far more than it returns (a full paper, a large
log, a wide sweep); when N items are independent and each returns a
self-contained result; or when the judgment needs fresh eyes — a critic must be
a *separate* agent, since the one that built a thing is the worst judge of it.

**Do not delegate when** the step needs user approval, when the output needs
consistent voice across pieces, when it is mechanical and short, or when two
agents would write the same entity.

### The write-safety rule

A subagent may create and write entities it owns. It must never write an entity
another agent is also writing — concurrent read-modify-write under
`--if-revision` conflicts.

Fan-out is safe more often than it looks: `mem link` writes only the **source**
entity's frontmatter, and the target is stored as an immutable id that is never
touched. Five subagents can each save a `hypothesis` linked to one shared
`problem` and never collide.

So: **when fanning out, orient links so the newly created entity is the
source.** Link paper→problem, hypothesis→problem, experiment→hypothesis.
Reverse any of them and the shared endpoint becomes a contended write.

### Per skill

| Skill | Delegates? |
|---|---|
| `research-digest-paper` | Yes — one agent for the full text, returns only the digest |
| `research-ideate` | Yes — field survey, per-direction methodology, independent assessor |
| `research-find-papers` | Yes when the sweep is broad — one agent per branch |
| `research-add-paper` | Inherits the digest agent; the rest stays inline |
| `research-write-paper` | Only for bounded jobs (template hunt, section review). Never one agent per section |
| `research-run-experiment` | Never for status transitions. Post-run analysis may delegate |
| `research-compute` | No — submission needs the user in the loop |
| `research-init` | No — mechanical file writing |
| `research-audit` | No — it must present to the user |
| `research-auto` | No direct fan-out; it delegates by calling skills. Do not nest |

## Writing a skill for this pack

- Frontmatter is exactly `name` and `description`. Anything else breaks Codex or
  Gemini. `name` must equal the directory name and start with `research-`.
- No harness-specific vocabulary in the body: no slash-command syntax, no tool
  names, no model names. Say "delegate to a subagent if your harness supports
  it, otherwise do this inline".
- Optionally add `agents/openai.yaml` with `interface.display_name`,
  `short_description`, and `default_prompt` for Codex. Other agents ignore it.
- Include a **Delegation** line and a **Before you finish** section.
  `tests/test_skills_pack.py` enforces all of the above.
