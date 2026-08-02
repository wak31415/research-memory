# How File Editing Works for LLM Agents — Mechanics, Formats, and Failure Modes

*Research report (Opus 4.8 agent, compiled 2026-07-21). Primary input for mem's
v1.1 "patch ops" slot; see §7 for the concrete recommendation.*

Two architectural families dominate. **Structured edit tools** give the model a constrained operation (search/replace, line-range, or windowed editor) and let a deterministic harness apply it. **Model-merged edits** let a big model emit a sloppy sketch and a second small "apply" model reconstruct the file. A recurring finding across every primary source below: the formats that work are the ones the model was *trained on*, they avoid line numbers in favor of content-anchored context, and they succeed or fail on exact-string matching — which is why every serious implementation adds whitespace/Unicode-tolerant fallback matching plus a retry loop.

---

## 1. Anthropic's editing tools — exact semantics

Anthropic ships two distinct, frequently-conflated families:

- **Claude Code's built-in `Edit` tool** — a CLI-client tool with parameters `old_string` / `new_string` / `replace_all`.
- **The API `text_editor` tool and `memory` tool** — Anthropic-schema client tools enabled via the Messages API `tools` array, using `old_str` / `new_str` / `file_text` / `insert_line`. Both are *schema-less* (the input schema is baked into the model) and both are executed by *your* application, not on Anthropic servers.

Docs note: `docs.anthropic.com` / `docs.claude.com` now redirect to `platform.claude.com`; Claude Code docs live at `code.claude.com`.

### 1a. Claude Code `Edit` tool

Primary source: https://code.claude.com/docs/en/tools-reference

Parameters: `file_path`, `old_string`, `new_string`, `replace_all` (boolean).

Exact-match semantics (verbatim): *"The Edit tool performs exact string replacement. It takes an `old_string` and a `new_string` and replaces the first with the second. It doesn't use regex or fuzzy matching."*

**Three checks must pass**:
1. **Read-before-edit** — Claude must have read the file in the current conversation; a partial read (`PARTIAL view` notice) doesn't count. Newer models can edit an unread file only when reading it wouldn't trigger a permission prompt. A Bash view also satisfies this *only* for `cat`, `head`, `tail`, `sed -n 'X,Yp'`, `grep`, `egrep`, `fgrep` on a single file with no pipes/redirects.
2. **Match** — `old_string` must appear in the file exactly as written. *"A single character of whitespace or indentation difference is enough to miss."*
3. **Uniqueness** — `old_string` must appear exactly once; otherwise supply more surrounding context or set `replace_all: true`.

**Line-number-prefix stripping**: the `Read` tool returns content in `cat -n` style (6-char right-aligned line number + tab). Because `Edit` matching is against file *content*, the model must strip that display prefix before building `old_string`.

**Stale/changed-on-disk handling** (Claude Code v2.1.208+): a file changed on disk after the last read can still be edited if `old_string` still matches uniquely and the file is re-readable without a prompt; otherwise Claude is forced to re-read first.

**Error strings** — runtime-observed (not doc-quoted):
- Edit without read: *"File has not been read yet. Read it first before writing to it."*
- No match: *"String to replace not found in file."*
- Non-unique: *"Found N matches of the string to replace, but replace_all is false. To replace all occurrences, set replace_all to true. To replace only one occurrence, please provide more context to uniquely identify the instance."*
- Modified since read: *"File has been modified since read, either by the user or by a linter. Read it again before attempting to write it."*

**`Write`** overwrites/creates whole files ("doesn't append or merge"); overwriting an existing file requires a prior read. **`NotebookEdit`** targets cells by `cell_id` with modes `replace`/`insert`/`delete`.

**`MultiEdit` no longer exists** in Claude Code — removed ~October 2025 (https://github.com/anthropics/claude-code/issues/11125). It formerly batched multiple edits atomically to one file but had reliability problems.

### 1b. API `text_editor` tool

Primary sources: https://platform.claude.com/docs/en/agents-and-tools/tool-use/text-editor-tool and https://platform.claude.com/docs/en/agents-and-tools/tool-use/tool-reference

| Date | `type` | Tool `name` | Model | `undo_edit`? |
|---|---|---|---|---|
| 2024-10-22 | `text_editor_20241022` | `str_replace_editor` | Claude 3.5 Sonnet | Yes |
| 2025-01-24 | `text_editor_20250124` | `str_replace_editor` | Claude 3.7 Sonnet | Yes |
| 2025-04-29 | `text_editor_20250429` | `str_replace_based_edit_tool` | Claude 4 (Opus/Sonnet) | No |
| 2025-07-28 | `text_editor_20250728` | `str_replace_based_edit_tool` | Claude 4 family incl. Sonnet 4.5+ | No |

Key facts: **`undo_edit` was removed for Claude 4 models**; the April 2025 rename was explicitly *"to reflect its str_replace-based architecture."* `max_characters` (view-truncation control) is only in `text_editor_20250728`+. The tool is schema-less. `text_editor_20250429` adds ~700 input tokens of overhead.

Command set:

- **`view`** — `command`, `path`, optional `view_range` `[start, end]` (1-indexed, `-1` = to end; files only). Returns line-numbered content.
- **`str_replace`** — `command`, `path`, `old_str` (*"must match exactly, including whitespace and indentation"*), `new_str`. Must match **exactly once**. Success string: `"Successfully replaced text at exactly one location."`
- **`create`** — `command`, `path`, `file_text`. Creates or overwrites.
- **`insert`** — `command`, `path`, `insert_line` (*"the line number after which to insert; 0 for beginning"*), `insert_text`.
- **`undo_edit`** — `command`, `path` (only pre-Claude-4 versions).

Example declaration and call:
```json
{ "type": "text_editor_20250728", "name": "str_replace_based_edit_tool", "max_characters": 10000 }
```
```json
{ "command": "str_replace", "path": "primes.py",
  "old_str": "    for num in range(2, limit + 1)",
  "new_str": "    for num in range(2, limit + 1):" }
```

**Error strings** — client-executed, so *you* return them. Docs' examples (with `"is_error": true`): `"Error: File not found"`, `"Error: Found 3 matches for replacement text. Please provide more context to make a unique match."`, `"Error: No match found for replacement. Please check your text and try again."`, `"Error: Permission denied. Cannot write to file."` The *canonical* strings baked into training (re-documented on the memory-tool page):
- Not found: `` "No replacement was performed, old_str `{old_str}` did not appear verbatim in {path}." ``
- Duplicate: `` "No replacement was performed. Multiple occurrences of old_str `{old_str}` in lines: {line_numbers}. Please ensure it is unique" ``

Corroboration: https://simonwillison.net/2025/Mar/13/anthropic-api-text-editor-tool/

### 1c. `memory` tool (`memory_20250818`)

Primary source: https://platform.claude.com/docs/en/agents-and-tools/tool-use/memory-tool

Declaration: `{ "type": "memory_20250818", "name": "memory" }` — no beta header, GA on all Claude 4+ models. **Client-side**: *"Claude requests file operations, and your application executes them. The `/memories` path is a prefix that your handler maps onto real storage, such as a per-user directory or keys in a database."* The API auto-injects a system prompt beginning *"IMPORTANT: ALWAYS VIEW YOUR MEMORY DIRECTORY BEFORE DOING ANYTHING ELSE"*.

**Six commands** — a superset of `text_editor`:
- **`view`** — `path`, optional `view_range`. Directory listing 2 levels deep, excludes dotfiles/`node_modules`.
- **`create`** — `path`, `file_text`.
- **`str_replace`** — `path`, `old_str`, optional `new_str` (**omitting `new_str` deletes `old_str`**). Unique-match rule; duplicate error reports colliding line numbers.
- **`insert`** — `path`, `insert_line`, `insert_text` (after the given line; 0 = top).
- **`delete`** — `path`. Recursive; must reject deleting the `/memories` root.
- **`rename`** — `old_path` / `new_path`. Refuses to overwrite an existing destination.

Differences vs `text_editor`: adds `delete`/`rename`; hard-scoped to `/memories` with mandatory path-traversal validation; designed for persistent cross-conversation storage. Pairs with context editing and compaction. SDK helpers: `BetaAbstractMemoryTool`, `BetaLocalFilesystemMemoryTool`.

### 1d. How the harness verifies/applies edits

- **API tools (client-side)**: Claude emits `tool_use`; your app executes (for `str_replace`: confirm exactly one match — 0 → not-found, >1 → duplicate), then returns a `tool_result`. **The model verifies nothing itself** — its behavior depends entirely on the string you return.
- **Claude Code `Edit` (built-in)**: the CLI harness enforces the three checks *before* mutating the file; on failure the edit is not applied and the model gets an error to re-read or add context.

---

## 2. OpenAI — `apply_patch` and the V4A diff format

Primary sources: openai/codex Rust source (`codex-rs/apply-patch/`), https://cookbook.openai.com/examples/gpt4-1_prompting_guide, https://developers.openai.com/api/docs/guides/tools-apply-patch.

### 2a. The V4A envelope (exact tokens)

Literal marker constants (from `codex-rs/apply-patch/src/parser.rs`):
```
*** Begin Patch        *** End Patch
*** Add File: <path>    *** Delete File: <path>    *** Update File: <path>
*** Move to: <newpath>  *** End of File
@@ [optional scope header]
```

Grammar (verbatim BNF):
```
Patch      := Begin { FileOp } End
AddFile    := "*** Add File: " path NEWLINE { "+" line NEWLINE }
DeleteFile := "*** Delete File: " path NEWLINE
UpdateFile := "*** Update File: " path NEWLINE [ MoveTo ] { Hunk }
MoveTo     := "*** Move to: " newPath NEWLINE
Hunk       := "@@" [ header ] NEWLINE { HunkLine } [ "*** End of File" NEWLINE ]
HunkLine   := (" " | "-" | "+") text NEWLINE
```

Worked example (verbatim from the Codex prompt):
```
*** Begin Patch
*** Add File: hello.txt
+Hello world
*** Update File: src/app.py
*** Move to: src/main.py
@@ def greet():
-print("Hi")
+print("Hello, world!")
*** Delete File: obsolete.txt
*** End Patch
```

### 2b. The `@@` markers and the rules

`@@` is **not** a line-number marker; it optionally carries a *scope header* naming the enclosing class/function. Rules, verbatim:
- *"we do not use line numbers in this diff format, as the context is enough to uniquely identify code."*
- *"By default, show 3 lines of code immediately above and 3 lines immediately below each change."*
- Escalate with `@@` scope headers, nested when needed. Paths relative, never absolute.

### 2c. How Codex CLI applies it

`apply_patch` is a **shell command Codex intercepts** — no subprocess by default; `invocation.rs::maybe_parse_apply_patch` recognizes it, and via a tree-sitter bash parser unwraps `bash -lc "apply_patch <<'EOF' … EOF"` heredocs. Parsing is lenient (`PARSE_IN_STRICT_MODE = false`).

**Fuzzy/normalization matching** (`seek_sequence.rs`), decreasing strictness:
1. Exact line-slice equality
2. `trim_end()` — ignore trailing whitespace
3. `trim()` — ignore leading + trailing whitespace
4. **Unicode normalization** — typographic dashes (U+2010–2015, U+2212) → `-`, curly quotes → `'`/`"`, exotic spaces → regular space (*"mirrors the fuzzy behaviour of `git apply`"*).

Replacements applied in **descending index order** so earlier edits don't shift later positions.

**Errors returned to the model**: `"Failed to find context '{ctx_line}' in {path}"`, `"Failed to find expected lines in {path}:\n{old_lines}"`, `"Invalid patch: {message}"`.

**Native Responses-API tool**: first-class `{"type": "apply_patch"}`; GPT-5.1 made this a freeform function call — *"the named function decreased apply_patch failure rates by 35%."*

### 2d. Why freeform diff over line numbers

GPT-4.1 guide: V4A is *"one recommended diff format, on which the model has been extensively trained."* GPT-5 guide: *"we highly recommend using `apply_patch` for file edits to match the training distribution."* Design principle for any good format: *"(1) they do not use line numbers, and (2) they provide both the exact code to be replaced, and the exact code with which to replace it, with clear delimiters between the two."* SEARCH/REPLACE and pseudo-XML `<edit>` formats "both had high success rates" too.

---

## 3. Aider's edit formats — the richest public benchmark data

Primary sources: https://aider.chat/2023/12/21/unified-diffs.html, https://aider.chat/docs/more/edit-formats.html, https://aider.chat/docs/leaderboards/, `aider/coders/` source.

### 3a. Formats + exact syntax

**`whole`** — full file in a fence, filename on the line before the opening fence.

**`diff` (SEARCH/REPLACE blocks)** — most-used:
````
mathweb/flask/app.py
```
<<<<<<< SEARCH
from flask import Flask
=======
import math
from flask import Flask
>>>>>>> REPLACE
```
````
Rules (verbatim from `editblock_prompts.py`): *"Every SEARCH section must EXACTLY MATCH the existing file content, character for character"*; *"SEARCH/REPLACE blocks will only replace the first match occurrence."* Parser regex tolerates 5–9 marker characters.

**`diff-fenced`** (Gemini) — identical but filename goes *inside* the fence (Gemini mis-fences the plain form).

**`udiff`** — simplified unified diff, **line numbers omitted**, `@@ ... @@` as bare separator; each hunk treated as search-replace.

**`editor-diff` / `editor-whole`** — architect mode: an "architect" model describes the change in prose, a second "editor" model emits the edit.

### 3b. Published benchmark results

**"Unified diffs make GPT-4 Turbo 3X less lazy"** (Dec 2023), 89 refactoring tasks:
- GPT-4 Turbo: **20% with SEARCH/REPLACE → 61% with unified diffs**.
- Lazy placeholder comments: 12/89 → 4/89 tasks.
- Ablations: removing "high-level diff" prompting → 30–50% more editing errors; disabling flexible patching → **9× more editing errors**.

Current **Polyglot leaderboard** (225 hard exercises, 6 languages): top entries use `diff` (gpt-5-high ~88%) except Gemini (`diff-fenced`).

### 3c. Per-model defaults (verified against raw `model-settings.yml`)

| Model | `edit_format` |
|---|---|
| `gpt-3.5-turbo*` | (unset → `whole`) |
| `gpt-4-0314/0613` | `diff` |
| `gpt-4-turbo`, `gpt-4-1106/0125-preview` | `udiff` |
| `gpt-4o*`, `deepseek-*`, Claude 3 Opus → Sonnet 4, `o1`/`o3`, `gpt-5*` | `diff` |
| `gemini-1.5/2.5-pro*`, `gemini-2.5-flash` | `diff-fenced` |
| `grok-3-mini*` | `whole` |
| `o1-preview` + many reasoning models | `architect` + `editor-diff` |

Why: GPT-3.5 can't reliably produce diffs → `whole`; GPT-4 Turbo was uniquely lazy → `udiff`; Gemini mis-fences → `diff-fenced`; weak models fall back to `whole`.

### 3d. Why exact-match blocks fail + mitigations

Failures: whitespace/indentation mismatch, elided code (`...`), stale/hallucinated context, laziness. Aider's layered `replace_most_similar_chunk()`:
1. `perfect_or_whitespace()` — exact line-tuple match
2. `replace_part_with_missing_leading_whitespace()` — uniform outdent fix
3. `try_dotdotdots()` — handles `...` ellipsis
4. `replace_closest_edit_distance()` — `difflib.SequenceMatcher` at **0.8** threshold

On failure: *"# N SEARCH/REPLACE blocks failed to match!"* + `find_similar_lines()` (0.6 threshold) shows the model the closest actual lines; **reflection loop** resends as a new user turn, capped at `max_reflections = 3`.

---

## 4. Other agent scaffolds

| Scaffold | Mechanism | Key tool / params | Failure handling |
|---|---|---|---|
| SWE-agent | line-range `edit` (paper) + `str_replace_editor` (repo) | `edit start:end`; unique `old_str` | linter discards invalid edits; 100-line window |
| OpenHands | Anthropic-style `str_replace_editor` (`OHEditor`) | `view/create/str_replace/insert/undo_edit` | linter on diff; optional LLM draft editor |
| mini-SWE-agent | **bash only** | none — raw shell | none by design; >74% SWE-bench Verified |
| Cursor | frontier **sketch** + fine-tuned **apply model**, full-file rewrite | elision sketch → apply model | speculative edits; ~1000 tok/s |
| Windsurf | `edit_file` elision (`{{ ... }}`) → `replace_file_content` exact chunks | `TargetContent`/`AllowMultiple` | async diff-merge; exact match |
| Cline / Roo | SEARCH/REPLACE blocks | `replace_in_file` / `apply_diff` | exact → line-trimmed → block-anchor (+Levenshtein for Roo) |
| Gemini CLI | exact-string `replace` + `write_file` | `old_string`/`new_string`/`instruction`/`allow_multiple` | 3-line context rule; model refines strings |

Highlights:
- **SWE-agent** (https://arxiv.org/abs/2405.15793): ACI thesis. Ablations (SWE-bench Lite, GPT-4): linted `edit` 18.0 vs no-linting 15.0 vs forcing `sed` 10.3; 100-line window 18.0 vs full-file 12.7.
- **mini-SWE-agent**: ~100 lines, no edit tool, >74% SWE-bench Verified — 2025-era frontier models no longer strictly need a bespoke ACI; tradeoff is zero guardrails.
- **Cursor** (https://cursor.com/blog/instant-apply): chose full-file rewrite over diffs because *"Diffs force the model to think in fewer tokens"* and line numbers are unreliable; viable only via **speculative edits** (~1000 tok/s, ~13×).
- **Cline** production data (https://cline.bot/blog/improving-diff-edits-by-10): order-invariant apply algorithm improved `diffEditSuccess` >10% avg (Sonnet ~+25%); dominant failure was **hunks out of order**.
- **OpenHands LLM draft editor** motivation: *"Hand-crafted editing tools have been causing a lot of problems… weird escapes causing newline to not work."* Gain: 25.67% vs 21.00% resolved with Sonnet.

---

## 5. Why certain formats work

### 5a. Training-distribution statements (primary)

- **Anthropic**: *"these schemas are trained-in. Claude has been optimized on thousands of successful trajectories that use these exact tool signatures."* Named trained-in tools: `memory`, `bash`, `text_editor`, `computer`.
- **OpenAI**: GPT-4.1 *"extensively trained"* on V4A; GPT-5 *"match the training distribution"*; GPT-5.1 named tool → −35% failure rate.
- **Aider**: choose a format *"GPT is already familiar with"* — unified diff is the default `git diff` output, abundantly in training data.

### 5b. Ablations / benchmarks

- Aider unified-diff study: 20%→61%; disabling flexible patching → 9× more errors.
- **Diff-XYZ** (JetBrains, https://arxiv.org/abs/2510.12487): *"search-replace format performs best for larger models"*; apply-task exact match 0.90–0.97 (search-replace) vs 0.81–0.95 (udiff); small models (≤7B) collapse regardless.
- **"The Harness Problem"** (stencil.so, self-published): swapping only the edit tool moved 15 LLMs by 5–14pp; *"Patch is the worst format for nearly every model."*
- **SEC-bench** (https://arxiv.org/pdf/2506.11791): "Invalid/Incorrect Patch" = 62.18% of OpenHands failures.

### 5c. Failure-mode catalogue

| Failure mode | Evidence | Source |
|---|---|---|
| Non-unique match | agent stuck 2–3 min retrying | gemini-cli #2137 |
| Whitespace drift | ~15–20% first-attempt failures (unaudited) | claude-code #25775 |
| Tabs vs spaces | "Tab-indented files essentially uneditable" | claude-code #25775 |
| Unicode smart-quote corruption | silent `"`→`"` swaps, no warning | claude-code #31863 |
| CRLF vs LF | matcher normalizes LF, file is CRLF | claude-code #164, #13456 |
| Line-number hallucination | *"GPT is terrible at working with source code line numbers"* | aider |
| Laziness/elision | 12/89 → 4/89 switching to udiff | aider |
| Truncation on whole-file | gpt-4-0613 capped at 72% | aider |
| Out-of-order hunks | "models often return them out of sequence" | cline.bot |

**Synthesis**: formats work when they (1) match training distribution, (2) are **content-anchored, not line-numbered**, (3) present old+new with clear delimiters. They fail on exact-string brittleness — hence tolerant fallback matching, uniqueness enforcement with informative errors, and a reflection/retry loop everywhere.

---

## 6. Implications for a remote memory API

### 6a. Candidate wire formats

- **JSON Patch (RFC 6902)** — tree-addressed; no intra-string splice → whole-string retransmit for body edits. Good for metadata + `test` precondition; wrong for markdown bodies.
- **JSON Merge Patch (RFC 7386)** — degenerates to whole-value overwrite for text; arrays replaced wholesale.
- **Unified diff** — needs exact base + line numbers; Aider made it work only by *abandoning* line numbers.
- **str_replace as remote op** — Anthropic's vocabulary; storage-agnostic by construction; trained-in for Claude.
- **CRDT/OT** — exists for concurrent multi-writer; a single-agent memory API's only hazard is a stale read, covered by ETag/If-Match. Overkill.

### 6b. Existing remote/structured editing APIs

- **Anthropic memory tool, client-executed** — proof the vocabulary is storage-agnostic (*"maps onto real storage, such as a per-user directory or keys in a database"*).
- **MCP filesystem `edit_file`** — `edits` array of `{oldText, newText}` + `dryRun` (returns git-style diff); exact match → line-windowed whitespace-flexible fallback → re-apply original indentation → throw. Atomic temp+rename. Steal: **batched edits + dryRun preview + tolerant fallback**.
- **Notion API** — tree of typed blocks with stable IDs; block-addressed, never character-offset. Robust but coarse.
- **Google Docs API** — `batchUpdate` with UTF-16 code-unit indexes; *"write backwards."* Worst addressing mode for LLMs; its only content-addressed request (`ReplaceAllTextRequest`) is the only one LLMs use reliably.

### 6c. Convergent conclusion

Expose an **Anthropic-memory-tool-compatible, content-anchored, str_replace-based command set** — trained-in for Claude, matches OpenAI's stated principles, the convergent winner across independent scaffolds, proven storage-agnostic. Harden with MCP-filesystem lessons; return Anthropic-canonical errors so trained-in recovery fires.

---

## 7. Recommendation — exact v1.1 "patch ops" semantics for mem

### 7a. Operation set

| Op | Params | Semantics |
|---|---|---|
| `str_replace` | `old_str`, `new_str` (optional) | Replace the **unique** occurrence; omitting `new_str` deletes. **Primary op.** |
| `insert` | `insert_line`, `insert_text` | Insert after line `insert_line` (0 = top). |
| `append` | `text` | Append to end (already v1; keep as first-class — most robust op). |
| `str_replace_all` | `old_str`, `new_str` | Explicit opt-in non-unique replacement. |

Deliberately excluded for body edits: unified-diff hunks (line numbers), JSON Patch on the body, any integer character-offset addressing. JSON Merge Patch, if used at all, strictly for metadata.

### 7b. Matching contract (where robustness lives)

1. **Normalize first**: CRLF→LF (store canonical LF); fold typographic dashes/curly quotes to ASCII.
2. **Exact match** on normalized text.
3. **Whitespace-tolerant fallback**: per-line trim comparison, re-applying original indentation.
4. **Uniqueness**: exactly one match or no-op + error.

### 7c. Error contract

Anthropic-canonical, actionable strings (JSON-structured, human string identical to Anthropic's wording so trained-in recovery fires):
- 0 matches: `"No replacement was performed, old_str `{old_str}` did not appear verbatim in {path}."`
- >1: `"No replacement was performed. Multiple occurrences of old_str in lines: {line_numbers}. Please ensure it is unique."` — **include colliding line numbers**.
- Success: `"Successfully replaced text at exactly one location."`

### 7d. Safety rails

- `dry_run` flag on every patch op → resulting unified diff without applying.
- **Batched ops**: ordered array, atomic all-or-nothing; match against original text, splice in descending position order (sidesteps out-of-order-hunk failures).
- **Optimistic concurrency**: ETag + If-Match, not CRDT/OT. `str_replace` is already an implicit compare-and-swap.
- **Read-before-edit is implicit**: content-anchored ops fail naturally on stale reads with an error telling the agent to re-read.

### 7e. One-line summary

**v1.1 = `str_replace` (unique-match, `new_str` optional = delete) + `insert` + `append` + optional `str_replace_all`, with CRLF/Unicode normalization, whitespace-tolerant fallback, uniqueness errors with colliding line numbers, `dry_run` preview, atomic batched ops in descending-position order, and ETag/If-Match.** Frontier models emit this with zero coaching; degrades gracefully to v1 full-replace; no line numbers, no diff parsing, no CRDT.

---

### Source-confidence caveats

- Claude Code `Edit` UI error strings (§1a) are runtime-observed, not doc-quoted.
- API text_editor/memory "error strings" are handler conventions, not server-enforced.
- Windsurf apply-model behavior inferred from a leaked tool schema.
- "The Harness Problem," Cline's blog are vendor/self-published, not peer-reviewed.
- Aider per-model defaults verified against raw `model-settings.yml`.
