# Agent skills

[`skills/`](../skills/README.md) ships a pack of agent skills that structure a
research project on top of mem — ideation, literature, coding, experimentation,
and writing — each carrying the memory contract its stage must satisfy. They are
agent-agnostic and work with Claude Code, Codex, and Gemini/Antigravity.

The skills belong in the research project you are working on, not in this
repository. Install them from that project's directory:

```bash
npx skills add wak31415/research-memory --all
```

`--all` takes every skill for every agent it detects; drop it to pick
interactively. `-g` installs once for every project rather than the current one,
which also avoids having to know each agent's global skills directory. Re-run
`npx skills update` to pull in later changes.

To follow this repository directly instead, clone it once and link the pack in.
A `git pull` then refreshes every project that points at it:

```bash
git clone https://github.com/wak31415/research-memory ~/src/research-memory
ln -s ~/src/research-memory/skills .agents/skills   # Codex, Gemini, Antigravity
ln -s ../.agents/skills .claude/skills              # Claude Code reads only this
```

Skills are referred to by bare name; prefix per your agent (`/name` in Claude
Code, `$name` in Codex, `/name` in Gemini). Most trigger on their description
without being named.

[`skills/README.md`](../skills/README.md) documents the pipeline, the
single-writer rule, the per-skill exit conditions, the subagent and write-safety
policy, and how to write a new skill for the pack.
