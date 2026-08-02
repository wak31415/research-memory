"""Canonical Notion storage backend using one managed data source per category."""
from __future__ import annotations

import fcntl
import functools
import hashlib
import json
import logging
import mimetypes
import os
import re
import threading
import time
from collections import Counter, deque
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from mem.errors import MemError, NotFoundError, RevisionMismatchError, StorageConflictError
from mem.frontmatter import new_document, parse_document, render_document
from mem.storage import InlineAsset, ScanBatch, StoredContent

from .client import NotionClient, notion_error
from .legacy_migration import mark_completed, plan_legacy_project_migration
from .markdown_regions import (
    PROJECT_NARRATIVE_END,
    PROJECT_NARRATIVE_START,
    plan_home_navigation_removal,
    plan_project_narrative_update,
    render_project_narrative,
)
from .project_mapping import project_page_maps
from .property_codecs import (
    decode_managed_fields,
    encode_managed_fields,
    property_text,
    rich_text,
)
from .schema import (
    BASE_PROPERTIES,
    HIDDEN_PROPERTIES,
    category_icon,
    desired_properties,
    missing_or_incompatible,
    select_option_additions,
    select_option_updates,
)
from .workspace import ManagedResource, plan_reconciliation, record_reconciled
from .workspace_layout import (
    category_database_title,
    home_layout,
    layout_fingerprint,
    project_layout,
    tables_layout,
)
from .workspace_views import page_resources

# Kept as a public compatibility alias for plugin consumers. New schema
# operations always use category-aware ``desired_properties``.
STANDARD_PROPERTIES = BASE_PROPERTIES
DEFAULT_HIDDEN_PROPERTIES = HIDDEN_PROPERTIES

logger = logging.getLogger(__name__)

_admissions: dict[str, _Admission] = {}
_admissions_lock = threading.Lock()


class _Admission:
    """Hand the provider lock to waiters in the order they asked for it.

    ``flock`` wakes an arbitrary waiter, so a thread releasing and immediately
    re-taking the lock can win it back indefinitely. Every Notion round trip
    happens under this lock, shared by one ``mem serve``'s requests, job worker
    and periodic sync -- so a migration's write stream starved interactive
    reads for minutes. Arrival order caps the wait at a turn per holder ahead.
    """

    def __init__(self) -> None:
        self._mutex = threading.Lock()
        self._waiting: deque[threading.Event] = deque()
        self._held = False

    def acquire(self) -> None:
        with self._mutex:
            if not self._held:
                self._held = True
                return
            waiter = threading.Event()
            self._waiting.append(waiter)
        waiter.wait()  # handed over directly: ``_held`` stays set for us

    def release(self) -> None:
        with self._mutex:
            if self._waiting:
                self._waiting.popleft().set()
            else:
                self._held = False


def _admission(lock_path: Path) -> _Admission:
    """The queue for one lock file, shared by every backend in this process."""
    with _admissions_lock:
        return _admissions.setdefault(str(lock_path), _Admission())


DIGEST_START = "<!-- mem:digest:start -->"
DIGEST_END = "<!-- mem:digest:end -->"
FULL_TEXT_START = "<!-- mem:full-text:start -->"
FULL_TEXT_END = "<!-- mem:full-text:end -->"
FIGURES_START = "<!-- mem:figures:start -->"
FIGURES_END = "<!-- mem:figures:end -->"


def locked(method):
    """Run a public entry point under the vault's provider-state lock, and --
    being the one seam every entry point crosses -- log at debug level how long
    it queued for that lock, how long its own work took, and how many Notion
    calls (and how much rate-budget wait) that work was."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        queued = time.monotonic()
        with self._state_lock():
            held = time.monotonic()
            calls, waited = self.client.counters
            try:
                return method(self, *args, **kwargs)
            finally:
                if logger.isEnabledFor(logging.DEBUG):
                    now_calls, now_waited = self.client.counters
                    logger.debug(
                        "notion %s: %.3fs lock wait + %.3fs work (%d calls, %.3fs throttled)",
                        method.__name__, held - queued, time.monotonic() - held,
                        now_calls - calls, now_waited - waited)

    return wrapper


def revision(content: str | bytes) -> str:
    data = content.encode() if isinstance(content, str) else content
    return hashlib.sha256(data).hexdigest()


_FENCED = re.compile(r"(?ms)^(?P<fence>```|~~~).*?^(?P=fence)[ \t]*$")
_HTML_TABLE = re.compile(r"(?ms)^<table\b(?P<attrs>[^>]*)>\n(?P<rows>.*?)^</table>[ \t]*$")
_HTML_ROW = re.compile(r"(?ms)^<tr>\n(?P<cells>.*?)^</tr>[ \t]*$")
_HTML_CELL = re.compile(r"(?ms)^<t[dh]>(?P<text>.*?)</t[dh]>[ \t]*$")


def _pipe_row(cells: Sequence[str], width: int) -> str:
    return "| " + " | ".join([*cells, *[""] * (width - len(cells))]) + " |"


def _pipe_table(match: re.Match[str]) -> str:
    """Rewrite Notion's HTML table serialisation as the GFM table mem sent it."""
    rows = [
        [cell.group("text").replace("\n", " ").replace("|", r"\|")
         for cell in _HTML_CELL.finditer(row.group("cells"))]
        for row in _HTML_ROW.finditer(match.group("rows"))
    ]
    if not rows:
        return match.group(0)
    width = max(len(row) for row in rows)
    headed = 'header-row="true"' in match.group("attrs")
    head = [rows[0] if headed else [""] * width, ["---"] * width]
    body = rows[1:] if headed else rows
    return "\n".join(_pipe_row(row, width) for row in [*head, *body])


def restore_tables(content: str) -> str:
    """Undo the HTML table round trip everywhere except inside fenced code."""
    parts, cursor = [], 0
    for fence in _FENCED.finditer(content):
        parts += [_HTML_TABLE.sub(_pipe_table, content[cursor : fence.start()]), fence.group(0)]
        cursor = fence.end()
    return "".join([*parts, _HTML_TABLE.sub(_pipe_table, content[cursor:])])


# Notion escapes Markdown punctuation on the way out whether or not the escape
# does anything: ``>=`` comes back as ``\>=`` and ``32->4`` as ``32-\>4``. mem
# adopts that echo as canonical, so the backslashes reach `mem read` and pile up
# on every write cycle (issue #141). An escape mem reads back was written by
# Notion and not by the author -- a backslash the author typed comes back
# doubled, and ``\\`` is never touched here -- so dropping it restores the
# source text, as long as dropping it cannot change the parse.
#
# Inert characters: ASCII punctuation with no *inline* meaning in the vault
# dialect (CommonMark, GFM tables and strikethrough, Obsidian). Left out are the
# inline openers (`` ` `` * _ [ ] ! < & ~ | and \ itself), the link destination
# and title delimiters (( ) " '), and every character that pairs with itself to
# delimit a span in the wider dialect ($ math, %% comments, == highlights, ^^,
# {} attributes) -- restoring one of those could swallow the text between them.
_INERT_ESCAPES = "#+-.,:;?/@>"
_ESCAPE = re.compile(r"\\(?P<char>.)")
# What a line may carry before its first content column. At that column an inert
# character opens a block instead (heading, bullet, quote), which is the one
# place its escape is load-bearing, so escapes there are kept.
_BLOCK_PREFIX = re.compile(r"(?:[ \t]*(?:>|[-+*][ \t]|\d{1,9}[.)][ \t]))*[ \t]*")
_CODE_SPAN = re.compile(r"(?<!`)(?P<ticks>`+)(?!`).+?(?<!`)(?P=ticks)(?!`)")
_FENCE = re.compile(r"^[ \t]{0,3}(?P<fence>`{3,}|~{3,})")


def _unescape_line(line: str) -> str:
    """Drop one line's inert escapes, outside its code spans."""
    # A same-length mask, so offsets survive: an escaped backtick opens no code
    # span, and an escaped ``<`` opens no tag for a later ``>`` to close.
    masked = _ESCAPE.sub("\0\0", line)
    content = _BLOCK_PREFIX.match(masked).end()
    spans = [span.span() for span in _CODE_SPAN.finditer(masked)]

    def resolve(match: re.Match[str]) -> str:
        char, at = match.group("char"), match.start()
        head, after = masked[content:at], line[match.end() : match.end() + 1]
        if char not in _INERT_ESCAPES or at == content:
            return match.group(0)
        if any(begin <= at < end for begin, end in spans):
            return match.group(0)  # code spans are verbatim
        if char == "." and len(head) < 10 and head.isdigit() and after in ("", " ", "\t"):
            return match.group(0)  # ``1\.`` holds off an ordered list marker
        if char == ">" and "<" in head:
            return match.group(0)  # may close an autolink or an HTML tag
        return char

    return _ESCAPE.sub(resolve, line)


# A Notion page is a list of annotated runs, and its Markdown echo closes and
# reopens the emphasis markers around every run it writes. An emphasised span
# holding inline code is therefore split at each code boundary: ``**a `x` b**``
# comes back as ``**a ****`x`**** b**``. The seam renders as literal asterisks
# in every other Markdown viewer, and re-sending it earns another round of
# Notion's escaping, so the shape compounds on each write cycle (issue #145).
# A seam is a marker run exactly twice as wide as the emphasis it sits inside,
# hard against a code span; dropping it restores the span the author wrote.
_EMPHASIS = re.compile(
    r"(?P<code>(?<!`)(?P<ticks>`+)(?!`).+?(?<!`)(?P=ticks)(?!`))"
    r"|(?P<mark>(?P<char>[*_])(?P=char)*)"
)


def _abuts_code(tokens: Sequence[re.Match[str]], index: int) -> bool:
    """Is this marker run hard against a code span on either side?"""
    run = tokens[index]
    before = tokens[index - 1] if index else None
    after = tokens[index + 1] if index + 1 < len(tokens) else None
    return bool(
        (before is not None and before.group("code") and before.end() == run.start())
        or (after is not None and after.group("code") and after.start() == run.end())
    )


def _rejoin_emphasis(line: str) -> str:
    """Drop the run seams Notion leaves around code spans inside emphasis."""
    tokens = list(_EMPHASIS.finditer(line))
    open_spans: list[tuple[str, int]] = []
    seams: list[tuple[int, int]] = []
    for index, run in enumerate(tokens):
        if run.group("code") is not None:
            continue
        char, width = run.group("char"), len(run.group("mark"))
        before = line[run.start() - 1 : run.start()] if run.start() else ""
        # ``a_b_c`` is not emphasis in CommonMark, so it opens nothing here.
        if char == "_" and before.isalnum() and line[run.end() : run.end() + 1].isalnum():
            continue
        top = open_spans[-1] if open_spans else None
        if width % 2 == 0 and top == (char, width // 2) and _abuts_code(tokens, index):
            seams.append(run.span())
        elif top == (char, width):
            open_spans.pop()
        else:
            open_spans.append((char, width))
    if open_spans or not seams:
        return line  # emphasis Notion did not write: leave the line exactly as is
    kept, cursor = [], 0
    for start, end in seams:
        kept.append(line[cursor:start])
        cursor = end
    return "".join([*kept, line[cursor:]])


def restore_body(content: str) -> str:
    """Undo Notion's line-level body rewrites: the backslashes it adds where the
    Markdown ignores them, and the emphasis it splits at code spans. Fenced code
    is skipped -- inside a fence every byte is the author's, verbatim."""
    lines: list[str] = []
    fence: str | None = None
    for line in content.split("\n"):
        marker = _FENCE.match(line)
        run = marker.group("fence") if marker else ""
        if fence is None and run:
            fence = run
        elif fence is not None and run.startswith(fence):  # same char, long enough
            fence = None
        elif fence is None:
            line = _rejoin_emphasis(_unescape_line(line))
        lines.append(line)
    return "\n".join(lines)


_SECTION = re.compile(r"(?m)^(?:#{1,6}[ \t]+|<summary>)(?P<text>.+?)(?:</summary>)?[ \t]*$")
_TABLE_ROW = re.compile(r"(?m)^\|.*\|[ \t]*$")


def _landmark(text: str) -> str:
    """A section title stripped of the emphasis and attributes Notion rewrites."""
    return re.sub(r"[\\`*_\s]+|\{[^}]*\}", "", text).lower()


def assert_persisted(sent: str, stored: str) -> None:
    """Refuse to record a body Notion kept only part of.

    Notion answers 200 whether or not its Markdown parser kept everything, and
    every revision mem compares afterwards derives from Notion's own echo, so a
    partial write looks exactly like a clean one. Compare the echo with what went
    out and name what vanished instead of storing the remains (issue #120).
    """
    kept = {_landmark(match.group("text")) for match in _SECTION.finditer(stored)}
    lost = [
        match.group("text") for match in _SECTION.finditer(sent)
        if _landmark(match.group("text")) not in kept
    ]
    rows = len(_TABLE_ROW.findall(sent)) - len(_TABLE_ROW.findall(stored))
    if lost or rows > 0:
        raise MemError(
            f"Notion did not persist the Markdown mem sent: {max(rows, 0)} table row(s) "
            f"and section(s) {lost} are missing from the page it stored. Tables are the "
            "known trigger; rewriting them as bullet lists avoids the loss."
        )


def normalize_markdown(content: str) -> str:
    """Undo the Notion Markdown transformations mem must not adopt as canonical.

    Escapes are stripped from the body only: inside the YAML fence a backslash
    is part of the scalar, and the loop below already restores what Notion
    escaped there.
    """
    content = restore_tables(content)
    content = re.sub(
        r"\\<!--(?P<body>[^\n]*?)--\\>",
        lambda match: "<!--" + match.group("body").replace("\\:", ":") + "-->",
        content,
    )
    if not content.startswith("---\n"):
        return restore_body(content)
    end = content.find("\n---", 4)
    if end < 0:
        return restore_body(content)
    frontmatter = content[4:end]
    lines = []
    for line in frontmatter.splitlines():
        line = line.replace("\t", "  ", 1) if line.startswith("\t") else line
        flow_item = re.match(r"^(\s*-\s+)\\\{(.*)\\\}$", line)
        if flow_item:
            line = f"{flow_item.group(1)}{{{flow_item.group(2)}}}"
        # Notion linkifies URL scalars even inside the YAML fence. An unquoted
        # Markdown link starts with ``[`` and is parsed as a malformed YAML flow
        # sequence. JSON string quoting is also valid YAML and preserves the value.
        linked_scalar = re.match(
            r"^(?P<prefix>\s*[^:#][^:]*:\s*)"
            r"(?P<value>.*\[[^\]\n]+\]\([^)]+\).*)\s*$",
            line,
        )
        if linked_scalar:
            # Notion autolinks URL-like YAML scalars. It either repeats the
            # scalar as both label and target, or prepends a web scheme to a
            # hostname-looking logical ref such as ``seed-paper.md``.
            # Non-equivalent links may be intentional metadata and are kept.
            value = linked_scalar.group("value")
            def restore(match: re.Match[str]) -> str:
                label, target = match.group("label"), match.group("target")
                if target == label or target in {f"http://{label}", f"https://{label}"}:
                    return label
                return match.group(0)

            value = re.sub(
                r"\[(?P<label>[^\]\n]+)\]\((?P<target>[^)\n]+)\)",
                restore,
                value,
            )
            line = (
                f"{linked_scalar.group('prefix')}"
                f"{json.dumps(value)}"
            )
        lines.append(line)
    normalized = "\n".join(lines)
    return f"---\n{normalized}{restore_body(content[end:])}"


def _region(body: str, start: str, end: str) -> str | None:
    begin = body.find(start)
    finish = body.find(end, begin + len(start))
    if begin < 0 or finish < 0:
        return None
    return body[begin + len(start) : finish].strip()


def _expired_upload(exc: httpx.HTTPStatusError) -> bool:
    """Did Notion refuse this over a file upload it no longer holds? They live an
    hour, and a failed ingest leaves their ids in this vault's state for good."""
    return exc.response.status_code == 400 and bool(
        re.search(r"file[ _-]?upload", notion_error(exc.response) or "", re.IGNORECASE)
    )


_UPLOAD_IMAGE = re.compile(r"!\[[^\]]*\]\(notion-upload://[^)\s]+\)")
_UPLOAD_IMAGE_ALT = re.compile(
    r"!\[(?P<alt>[^\]]*)\]\(notion-upload://(?P<upload>[^)\s]+)\)"
)


def _isolate_upload_images(markdown: str) -> str:
    """Give every upload image reference a line of its own.

    Notion only turns a Markdown image into an image block when the image is
    the entire line; anything else on the line makes it a paragraph and the
    image is dropped. Marker prefixes most figures with a ``<span id=...>``
    anchor on the same line, so those uploads were silently discarded and left
    fewer empty slots than ``_append_inline_images`` had uploads to place.
    """
    if not _UPLOAD_IMAGE.search(markdown):
        return markdown
    lines: list[str] = []
    for line in markdown.splitlines():
        cursor, parts = 0, []
        for match in _UPLOAD_IMAGE.finditer(line):
            parts.append(line[cursor : match.start()])
            parts.append(match.group(0))
            cursor = match.end()
        if not parts:
            lines.append(line)
            continue
        parts.append(line[cursor:])
        lines.extend(part for part in (piece.strip() for piece in parts) if part)
    return "\n".join(lines) + ("\n" if markdown.endswith("\n") else "")


_STANDALONE_IMAGE = re.compile(r"^!\[[^\]]*\]\([^)\s]+\)$")
# One-line constructs: heading, table row, thematic break, blockquote, and any
# line opening with raw HTML -- which includes our own `<!-- mem:... -->` region
# markers, so they keep their own lines.
_ONE_LINE_BLOCK = re.compile(r"^(?:#{1,6}\s|\||>|<|-{3,}$|\*{3,}$|_{3,}$)")
_LIST_ITEM = re.compile(r"^(?:[-*+]\s|\d+[.)]\s)")
_HARD_BREAK = re.compile(r"(?:  +|\\)$")


def _unwrap_paragraphs(markdown: str) -> str:
    """Rejoin the wrapped lines of a paragraph onto a single line.

    Notion's Markdown import creates one block per line: it has no concept of a
    soft break, so a hard-wrapped paragraph -- the shape most writers and models
    produce -- arrives as one paragraph block per source line and the prose
    reads as disconnected fragments. Everything whose meaning depends on line
    boundaries (fenced and indented code, tables, headings, thematic breaks,
    standalone images, raw HTML) is emitted untouched; list items absorb their
    own continuation lines.
    """
    out: list[str] = []
    run: list[str] = []
    fence: str | None = None

    def flush() -> None:
        if run:
            out.append(" ".join(run))
            run.clear()

    for line in markdown.splitlines():
        stripped = line.strip()
        if fence is not None:  # inside a code fence nothing is reflowed
            out.append(line)
            if stripped.startswith(fence):
                fence = None
            continue
        if stripped.startswith(("```", "~~~")):
            flush()
            fence, _ = stripped[:3], out.append(line)
            continue
        if (
            not stripped
            or line.startswith(("    ", "\t"))  # indented code
            or _STANDALONE_IMAGE.match(stripped)
            or _ONE_LINE_BLOCK.match(stripped)
        ):
            flush()
            out.append(line)
            continue
        if _LIST_ITEM.match(stripped):
            flush()  # a new item ends the previous one, then absorbs its own wrap
        hard = _HARD_BREAK.search(line)
        # Two trailing spaces or a trailing backslash are the only ways Markdown
        # spells a deliberate line break. Reflowing those would discard the one
        # thing the author was explicit about, so honour them and end the run.
        run.append(stripped + ("  " if hard and not stripped.endswith("\\") else ""))
        if hard:
            flush()
    flush()
    return "\n".join(out) + ("\n" if markdown.endswith("\n") else "")


def _toggle_heading(title: str, content: str) -> str:
    children = "\n".join(f"\t{line}" if line else "\t<empty-block/>"
                         for line in content.splitlines())
    return f"## {title} {{toggle=\"true\"}}" + (f"\n{children}" if children else "")


def _unwrap_toggle(content: str, title: str) -> str:
    prefix = f"<details>\n<summary>{title}</summary>\n"
    if not content.startswith(prefix) or not content.endswith("\n</details>"):
        return content
    inner = content[len(prefix) : -len("\n</details>")]
    return "\n".join(
        "" if line == "\t<empty-block/>" else line.removeprefix("\t")
        for line in inner.splitlines()
    ).strip()


def _split_paper_page(body: str) -> tuple[str, str | None, str | None] | None:
    matches = list(re.finditer(
        r'(?m)^## (?P<title>Full text|Figures)(?P<toggle> \{toggle="true"\})?\s*$',
        body,
    ))
    if not matches:
        return None
    digest = body[:matches[0].start()].strip()
    sections: dict[str, str] = {}
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(body)
        content = body[match.end():end].strip()
        if match.group("toggle"):
            content = "\n".join(
                "" if line == "\t<empty-block/>" else line.removeprefix("\t")
                for line in content.splitlines()
            ).strip()
        sections[match.group("title")] = content
    return digest, sections.get("Full text"), sections.get("Figures")


def date_value(value: object) -> dict[str, Any]:
    return {"date": {"start": str(value)} if value is not None else None}


def convert_property(prop: Mapping[str, Any], desired: Mapping[str, Any]) -> dict | None:
    """Convert representable values while repairing a managed property's type."""
    target = next(iter(desired))
    if prop.get("type") == target:
        return {target: prop.get(target)}
    text = property_text(prop)
    if target == "rich_text":
        return rich_text(text)
    if target == "title" and text:
        return {"title": [{"text": {"content": text[:2000]}}]}
    if target == "select":
        return {"select": {"name": text[:100]} if text else None}
    if target == "date":
        return date_value(text or None)
    if target == "multi_select" and prop.get("type") == "select":
        return {"multi_select": [prop["select"]] if prop.get("select") else []}
    if target == "files" and prop.get("type") == "files":
        return {"files": prop.get("files", [])}
    return None


class NotionStorageBackend:
    def __init__(
        self,
        vault,
        *,
        client: NotionClient | None = None,
        event_source: bool | None = None,
    ):
        section = vault.config.storage.notion
        token = os.environ.get(section.token_env)
        parent = os.environ.get(section.parent_page_id_env)
        if not token or not parent:
            raise MemError("Notion storage requires configured token and parent page environment")
        self.vault, self.parent_page_id = vault, parent
        self.client = client or NotionClient(token)
        self.resource_prefix = os.environ.get("MEM_NOTION_RESOURCE_PREFIX", "mem")
        self.state_path = Path(vault.root) / ".mem" / "notion-provider.json"
        self.lock_path = self.state_path.with_suffix(".lock")
        self._nesting = threading.local()
        self.state = self._load_state()
        self._state_stamp = self._stamp()
        self._scan_content: dict[str, str] = {}
        configured = os.environ.get("MEM_NOTION_EVENT_MODE", "").lower() in {
            "1", "true", "yes",
        }
        if event_source is not None or configured:
            self.configure_event_source(configured if event_source is None else event_source)

    def _load_state(self) -> dict[str, Any]:
        try:
            return json.loads(self.state_path.read_text())
        except FileNotFoundError:
            return {"categories": {}, "databases": {}, "pages": {}}

    def _save_state(self) -> None:
        """Replace the state file atomically; a torn write loses every mapping."""
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_name(f"{self.state_path.name}.tmp")
        tmp.write_text(json.dumps(self.state, sort_keys=True))
        tmp.replace(self.state_path)
        self._state_stamp = self._stamp()

    def _stamp(self) -> tuple[int, int] | None:
        """Identity of the state file as last read or written by this instance."""
        try:
            info = self.state_path.stat()
        except FileNotFoundError:
            return None
        return (info.st_mtime_ns, info.st_size)

    @contextmanager
    def _state_lock(self) -> Iterator[None]:
        """Serialise state-mutating operations across instances and processes.

        State is one JSON document rewritten wholesale, and a single
        ``mem serve`` already runs two backends against one vault — one for
        requests, one for the job worker — each holding its own snapshot. An
        advisory lock plus a reload under it stops them discarding each other's
        writes. ``flock`` is per open file description, so it serialises threads
        in one process as well as separate processes -- but it wakes an
        arbitrary waiter, so threads queue through ``_Admission`` for it first.
        """
        if getattr(self._nesting, "depth", 0):
            yield  # already held further up this call chain
            return
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        admission = _admission(self.lock_path)
        admission.acquire()
        try:
            with self.lock_path.open("a+") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                if self._stamp() != self._state_stamp:
                    # Someone else committed since we last read or wrote; adopt it.
                    self.state = self._load_state()
                    self._state_stamp = self._stamp()
                self._nesting.depth = 1
                try:
                    yield
                finally:
                    self._nesting.depth = 0
                    fcntl.flock(handle, fcntl.LOCK_UN)
        finally:
            admission.release()

    @locked
    def configure_event_source(self, active: bool = True) -> None:
        """Select webhook-backed scans; disabling restores full snapshot scans."""
        events = self.state.setdefault("events", {})
        events["active"] = active
        events.setdefault("dirty_pages", {})
        self._save_state()

    @locked
    def ingest_events(
        self, events: list[Mapping[str, object]], *, cursor: str
    ) -> None:
        """Durably mark Notion pages dirty from an authenticated event receiver.

        The caller owns webhook authentication and normalization. Only opaque
        page IDs, cursor values, event hashes, and deletion flags are persisted.
        Repeated page events coalesce to the newest state.
        """
        state = self.state.setdefault("events", {})
        state["active"] = True
        state["source_cursor"] = cursor
        dirty = state.setdefault("dirty_pages", {})
        for event in events:
            page_id = event.get("page_id")
            if not isinstance(page_id, str) or not page_id:
                raise ValueError("Notion event requires a non-empty page_id")
            deleted = bool(event.get("deleted", False))
            token = revision(
                json.dumps(
                    {"cursor": cursor, "page_id": page_id, "deleted": deleted},
                    sort_keys=True,
                )
            )
            dirty[page_id] = {"hash": token, "deleted": deleted}
        self._save_state()

    def _ack_event_batch(self, cursor: str | None) -> None:
        events = self.state["events"]
        if cursor is None or cursor != events.get("emitted_cursor"):
            return
        dirty = events.get("dirty_pages", {})
        for page_id, emitted in events.pop("emitted_pages", {}).items():
            if dirty.get(page_id, {}).get("hash") != emitted["hash"]:
                continue
            dirty.pop(page_id, None)
            if emitted["deleted"]:
                ref = self._ref_for_page(page_id)
                if ref is not None:
                    self.state["pages"].pop(ref, None)
        events.pop("emitted_cursor", None)
        self._save_state()

    def _ref_for_page(self, page_id: str) -> str | None:
        return next(
            (
                ref for ref, page in self.state["pages"].items()
                if page.get("page_id") == page_id
            ),
            None,
        )

    def _register_event_page(self, page_id: str) -> str | None:
        page = self.client.request("GET", f"pages/{page_id}").json()
        if page.get("in_trash") or page.get("archived"):
            return None
        props = page.get("properties", {})
        try:
            manifest = json.loads(property_text(props.get("Mem Manifest", {})))
            ref = manifest["_mem_ref"]
        except (KeyError, json.JSONDecodeError):
            return None
        source_id = page.get("parent", {}).get("data_source_id")
        category = next(
            (name for name, value in self.state["categories"].items() if value == source_id),
            None,
        )
        if category is None:
            return None
        self.state["pages"][ref] = {
            "page_id": page_id,
            "revision": property_text(props.get("Revision", {})),
            "category": category,
            "entity_id": manifest.get("id"),
            "properties": props,
        }
        return ref

    def _category_config(self) -> Mapping[str, Mapping[str, Any]]:
        configured = self.state.get("portable_categories")
        if isinstance(configured, Mapping):
            return configured
        registry = getattr(self.vault, "registry", None)
        if registry is None:
            return {}
        return {spec.name: spec.model_dump() for spec in registry.all()}

    def _desired_properties(
        self,
        category: str,
        categories: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> dict[str, dict[str, Any]]:
        project_source = self.state["categories"].get("project")
        return desired_properties(
            category,
            categories=categories or self._category_config(),
            project_source_id=project_source,
        )

    def _project_enabled(self) -> bool:
        configured = self.state.get("portable_categories")
        return not isinstance(configured, Mapping) or "project" in configured

    def _project_page_maps(self) -> tuple[dict[str, str], dict[str, str]]:
        pages = [
            {"id": page["page_id"], "properties": page.get("properties", {})}
            for page in self.state["pages"].values()
            if page.get("category") == "project"
        ]
        try:
            return project_page_maps(pages)
        except ValueError as exc:
            raise MemError(str(exc)) from exc

    def _execute_resources(
        self, resources: list[ManagedResource]
    ) -> dict[str, list[str]]:
        created, updated = [], []
        for action in plan_reconciliation(self.state, resources):
            resource = action.resource
            if action.operation == "create":
                endpoint = {
                    "page": "pages", "database": "databases", "view": "views"
                }[resource.kind]
                data = self.client.request(
                    "POST", endpoint, json=action.payload
                ).json()
                resource_id = str(data["id"])
                created.append(resource.key)
            else:
                resource_id = str(action.resource_id)
                endpoint = {
                    "page": f"pages/{resource_id}",
                    "database": f"databases/{resource_id}",
                    "view": f"views/{resource_id}",
                }[resource.kind]
                data = self.client.request(
                    "PATCH", endpoint, json=action.payload
                ).json()
                updated.append(resource.key)
            record_reconciled(self.state, resource, resource_id)
            if resource.kind == "view":
                self._format_linked_view_container(resource, data)
            self._save_state()
        for resource in resources:
            if resource.kind == "view":
                self._format_linked_view_container(resource, {})
        self._save_state()
        return {"created": created, "updated": updated}

    def _format_linked_view_container(
        self, resource: ManagedResource, view: Mapping[str, Any]
    ) -> None:
        """Visually hide the otherwise repeated ``Untitled`` database heading."""
        container = ManagedResource(
            key=f"{resource.key}.container",
            kind="database",
            version=2,
            create_payload={},
            update_payload={
                "title": [{"type": "text", "text": {"content": "\u2800"}}]
            },
        )
        tracked = (
            self.state.get("workspace", {})
            .get("resources", {})
            .get(container.key, {})
        )
        if int(tracked.get("version", 0)) >= container.version:
            return
        parent = view.get("parent") or {}
        database_id = parent.get("database_id") or tracked.get("id")
        if not isinstance(database_id, str) or not database_id:
            view_id = (
                self.state.get("workspace", {})
                .get("resources", {})
                .get(resource.key, {})
                .get("id")
            )
            if not isinstance(view_id, str) or not view_id:
                return
            current = self.client.request("GET", f"views/{view_id}").json()
            database_id = (current.get("parent") or {}).get("database_id")
        if not isinstance(database_id, str) or not database_id:
            return
        self.client.request(
            "PATCH", f"databases/{database_id}", json=container.update_payload
        )
        record_reconciled(self.state, container, database_id)

    def _property_id(self, category: str, name: str) -> str:
        cache = self.state.setdefault("workspace", {}).setdefault("property_ids", {})
        cache_key = f"{category}.{name}"
        if isinstance(cache.get(cache_key), str):
            return cache[cache_key]
        source_id = self.state["categories"][category]
        source = self.client.request("GET", f"data_sources/{source_id}").json()
        prop = source.get("properties", {}).get(name, {})
        property_id = prop.get("id")
        if not isinstance(property_id, str) or not property_id:
            raise MemError(f"Notion {category} data source has no '{name}' property")
        cache[cache_key] = property_id
        self._save_state()
        return property_id

    def _remove_home_navigation(self) -> None:
        current = self.client.request(
            "GET", f"pages/{self.parent_page_id}/markdown"
        ).json()
        update = plan_home_navigation_removal(
            current["markdown"],
            truncated=bool(current.get("truncated")),
        )
        if update:
            self.client.request(
                "PATCH",
                f"pages/{self.parent_page_id}/markdown",
                json=update.payload(),
            )

    def _retire_managed_dashboards(self) -> None:
        workspace = self.state.get("workspace", {})
        tracked = workspace.get("resources", {})
        dashboards = [
            key for key in tracked
            if key == "homepage.dashboard"
            or (key.startswith("project.") and key.endswith(".dashboard"))
        ]
        if not dashboards:
            return
        if "homepage.dashboard" in dashboards:
            self._remove_home_navigation()
            workspace.pop("home_navigation", None)
        prefixes = []
        for key in dashboards:
            view_id = tracked[key]["id"]
            view = self.client.request("GET", f"views/{view_id}").json()
            database_id = (view.get("parent") or {}).get("database_id")
            if not isinstance(database_id, str):
                raise MemError(f"managed dashboard '{key}' has no parent database")
            self.client.request(
                "PATCH", f"databases/{database_id}", json={"in_trash": True}
            )
            prefixes.append(
                "homepage."
                if key == "homepage.dashboard"
                else key.removesuffix("dashboard")
            )
        for key in list(tracked):
            if any(key.startswith(prefix) for prefix in prefixes):
                del tracked[key]
        self._save_state()

    def _delete_block(self, block_id: str) -> None:
        """Trash a block, tolerating one already removed by a previous run."""
        try:
            self.client.request("DELETE", f"blocks/{block_id}")
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in {400, 404}:
                raise

    def _live_project_pages(self) -> dict[str, str]:
        """Project pages read from Notion, so a lost state file still sweeps clean."""
        source_id = self.state["categories"].get("project")
        if not source_id:
            return {}
        pages = {}
        for page in self.client.paginate("POST", f"data_sources/{source_id}/query"):
            key = property_text(page.get("properties", {}).get("Project Key", {}))
            if key:
                pages[key] = str(page["id"])
        return pages

    def _sweep_presentation(self, page_ids: Sequence[str]) -> None:
        """Remove managed presentation, by inspection rather than by trusting state.

        Every ``child_database`` block on Home and on a project page is a
        linked-view container this plugin created; the canonical category
        tables live on the Raw tables page and are never touched.
        """
        workspace = self.state.setdefault("workspace", {})
        presentation = workspace.setdefault("presentation", {})
        for item in presentation.get("items", []):
            self._delete_block(str(item["id"]))
        presentation["items"] = []
        presentation.pop("fingerprint", None)
        self._save_state()
        for page_id in page_ids:
            containers = [
                str(block["id"])
                for block in self.client.paginate("GET", f"blocks/{page_id}/children")
                if block.get("type") == "child_database"
            ]
            for container in containers:
                self._delete_block(container)
        self._remove_home_navigation()
        workspace.pop("home_navigation", None)
        self._retire_explore()
        tracked = workspace.get("resources", {})
        stale = [
            key for key in tracked
            if key.startswith(("homepage.", "home.", "project.", "tables."))
        ]
        for key in stale:
            del tracked[key]
        self._save_state()

    def _retire_explore(self) -> None:
        explore = (
            self.state.get("workspace", {}).get("resources", {}).pop("page.explore", None)
        )
        if isinstance(explore, Mapping) and isinstance(explore.get("id"), str):
            self._delete_block(explore["id"])
            self._save_state()

    def _build_layout(
        self, resources: Sequence[ManagedResource], *, at_start: bool
    ) -> list[str]:
        """Create blocks and views in visual order, threading positioning anchors."""
        workspace = self.state.setdefault("workspace", {})
        items = workspace.setdefault("presentation", {}).setdefault("items", [])
        created, anchor = [], None
        containers: dict[str, str] = {}
        for resource in resources:
            if resource.kind == "block":
                position = (
                    {"type": "after_block", "after_block": {"id": anchor}}
                    if anchor
                    else {"type": "start" if at_start else "end"}
                )
                data = self.client.request(
                    "PATCH",
                    f"blocks/{resource.parent_id}/children",
                    json={"children": [dict(resource.create_payload)], "position": position},
                ).json()
                anchor = str(data["results"][0]["id"])
                items.append({"key": resource.key, "id": anchor})
            elif resource.container_key:
                # An extra tab on a container an earlier view already created.
                self._create_view_tab(resource, containers[resource.container_key])
            else:
                anchor = self._create_positioned_view(resource, anchor)
                containers[resource.key] = anchor
                items.append({"key": resource.key, "id": anchor})
            created.append(resource.key)
            self._save_state()
        return created

    def _create_view_tab(self, resource: ManagedResource, container_id: str) -> None:
        """Add a tab, skipping one already present.

        ``POST /views`` is not idempotent and the client retries rate-limited and
        server-error responses, so a retry whose original call actually succeeded
        would otherwise leave a duplicate tab on the container.
        """
        payload = {**dict(resource.create_payload), "database_id": container_id}
        wanted = payload.get("name")
        existing = self.client.request(
            "GET", "views", params={"database_id": container_id, "page_size": 100}
        ).json()
        for view in existing.get("results", []):
            current = self.client.request("GET", f"views/{view['id']}").json()
            if current.get("name") == wanted:
                return
        self.client.request("POST", "views", json=payload)

    def _create_positioned_view(
        self, resource: ManagedResource, anchor: str | None
    ) -> str:
        """Create a linked view, then title, describe, and iconify its container."""
        payload = dict(resource.create_payload)
        create_database = dict(payload["create_database"])
        if anchor:
            create_database["position"] = {"type": "after_block", "block_id": anchor}
        payload["create_database"] = create_database
        data = self.client.request("POST", "views", json=payload).json()
        database_id = (data.get("parent") or {}).get("database_id")
        if not isinstance(database_id, str) or not database_id:
            raise MemError(f"managed view '{resource.key}' has no container database")
        if resource.container:
            self.client.request(
                "PATCH", f"databases/{database_id}", json=dict(resource.container)
            )
        # The inline container's block ID is its database ID, so it anchors the
        # next item in the layout.
        return database_id

    @locked
    def reconcile_presentation(self) -> dict[str, list[str]]:
        """Sweep managed presentation and rebuild it in the designed order.

        Views cannot change type in place and provider state can be lost, so the
        layout is rebuilt wholesale whenever its fingerprint changes and skipped
        entirely when it has not.
        """
        self._retire_managed_dashboards()
        report = self._execute_resources(page_resources(self.parent_page_id))
        sources = self.state["categories"]
        data_page = (
            self.state.get("workspace", {})
            .get("resources", {})
            .get("page.data", {})
            .get("id")
        )
        project_pages = self._live_project_pages()
        status_id = (
            self._property_id("experiment", "Status")
            if project_pages and "experiment" in sources
            else ""
        )
        layouts = [
            (self.parent_page_id, home_layout(self.parent_page_id, sources), True)
        ]
        if data_page:
            layouts.append((data_page, tables_layout(data_page), True))
        for key, page_id in sorted(project_pages.items()):
            layouts.append((
                page_id,
                project_layout(key, page_id, sources, status_property_id=status_id),
                False,
            ))
        desired = [resource for _, resources, _ in layouts for resource in resources]
        fingerprint = layout_fingerprint(desired)
        presentation = self.state.setdefault("workspace", {}).setdefault(
            "presentation", {}
        )
        if presentation.get("fingerprint") == fingerprint:
            return {**report, "unchanged": True}
        self._reconcile_category_databases()
        self._sweep_presentation([self.parent_page_id, *project_pages.values()])
        for _, resources, at_start in layouts:
            report["created"].extend(self._build_layout(resources, at_start=at_start))
        self.state["workspace"]["presentation"]["fingerprint"] = fingerprint
        self.state.pop("pending_presentation", None)
        self._save_state()
        return report

    def _reconcile_category_databases(self) -> None:
        """Give each canonical table a human title and an icon, once."""
        workspace = self.state.setdefault("workspace", {})
        titled = workspace.setdefault("category_titles", {})
        for category, database_id in sorted(self.state.get("databases", {}).items()):
            payload = category_database_title(category)
            if titled.get(category) == database_id:
                continue
            self.client.request("PATCH", f"databases/{database_id}", json=payload)
            titled[category] = database_id
            self._save_state()

    def _reconcile_project_or_defer(self, ref: str, project_key: str) -> None:
        source_id = self.state["categories"].get("experiment")
        page_id = self.state["pages"][ref]["page_id"]
        if source_id is None:
            self.state.setdefault("pending_presentation", {})[ref] = {
                "project_key": project_key,
                "reason": "experiment source is not provisioned",
            }
            self._save_state()
            return
        try:
            self._build_layout(
                project_layout(
                    project_key,
                    page_id,
                    self.state["categories"],
                    status_property_id=self._property_id("experiment", "Status"),
                ),
                at_start=False,
            )
            self.state["workspace"]["presentation"].pop("fingerprint", None)
            self._save_state()
        except Exception as exc:
            self.state.setdefault("pending_presentation", {})[ref] = {
                "project_key": project_key,
                "reason": str(exc),
            }
            self._save_state()

    def _scan_events(self, cursor: str | None) -> ScanBatch:
        self._ack_event_batch(cursor)
        events = self.state["events"]
        emitted = {}
        items = []
        for page_id, event in sorted(events.get("dirty_pages", {}).items()):
            ref = self._ref_for_page(page_id)
            deleted = bool(event["deleted"])
            if ref is None and not deleted:
                ref = self._register_event_page(page_id)
            emitted[page_id] = {"hash": event["hash"], "deleted": deleted}
            if ref is None:
                continue
            if deleted:
                items.append(
                    StoredContent(ref, self.state["pages"][ref].get("revision", ""), deleted=True)
                )
                continue
            markdown = self._remote_markdown(page_id)
            properties = self.state["pages"][ref].get("properties", {})
            canonical = self._canonical_content(markdown, properties, ref=ref)
            self._scan_content[ref] = canonical
            items.append(StoredContent(ref, revision(canonical)))
        digest = revision(
            json.dumps(
                {"source": events.get("source_cursor"), "pages": emitted},
                sort_keys=True,
            )
        )
        next_cursor = f"notion-events:{digest}"
        events["emitted_cursor"] = next_cursor
        events["emitted_pages"] = emitted
        self._save_state()
        return ScanBatch(items=items, cursor=next_cursor, complete_snapshot=False)

    @locked
    def provision(self, category: str) -> str:
        if (
            category != "project"
            and self._project_enabled()
            and "project" not in self.state["categories"]
        ):
            self.provision("project")
        if category in self.state["categories"]:
            database_id = self.state.get("databases", {}).get(category)
            if (
                database_id is not None
                and category not in self.state.get("configured_views", {})
            ):
                self._configure_default_view(category, database_id)
            return self.state["categories"][category]
        data_page = (
            self.state.get("workspace", {})
            .get("resources", {})
            .get("page.data", {})
            .get("id")
        )
        payload = {
            "parent": {"type": "page_id", "page_id": data_page or self.parent_page_id},
            "title": [{"text": {"content": f"{self.resource_prefix} · {category}"}}],
            "is_inline": True,
            "initial_data_source": {"properties": self._desired_properties(category)},
        }
        data = self.client.request("POST", "databases", json=payload).json()
        source_id = data["data_sources"][0]["id"]
        self.state["categories"][category] = source_id
        self.state.setdefault("databases", {})[category] = data["id"]
        if data_page:
            self.state.setdefault("workspace", {}).setdefault(
                "database_parents", {}
            )[category] = data_page
        self._save_state()
        self._configure_default_view(category, data["id"])
        return source_id

    def _configure_default_view(self, category: str, database_id: str) -> str:
        """Hide synchronization-only properties in the database's initial view."""
        response = self.client.request(
            "GET", "views", params={"database_id": database_id, "page_size": 100}
        ).json()
        views = response.get("results", [])
        if not views:
            raise MemError(f"Notion database {database_id} has no configurable view")
        view_id = views[0]["id"]
        properties = [
            {
                "property_id": name,
                "visible": name not in DEFAULT_HIDDEN_PROPERTIES,
            }
            for name in self._desired_properties(category)
        ]
        self.client.request(
            "PATCH",
            f"views/{view_id}",
            json={
                "configuration": {
                    "type": "table",
                    "properties": properties,
                }
            },
        )
        self.state.setdefault("configured_views", {})[category] = view_id
        self._save_state()
        return view_id

    def schema(self) -> Mapping[str, object]:
        actual = {}
        for category, source_id in self.state["categories"].items():
            actual[category] = self.client.request("GET", f"data_sources/{source_id}").json()
        return {"categories": actual}

    def schema_diff(self, portable_schema: Mapping[str, object] | None = None) -> dict[str, Any]:
        configured = (
            portable_schema.get("categories", {})
            if portable_schema is not None else self._category_config()
        )
        configured = configured if isinstance(configured, Mapping) else {}
        missing, incompatible, option_additions = {}, {}, {}
        for category, source in self.schema()["categories"].items():
            desired = self._desired_properties(category, configured)
            actual = source.get("properties", {})
            absent, wrong = missing_or_incompatible(actual, desired)
            if absent:
                missing[category] = absent
            if wrong:
                incompatible[category] = wrong
            additions = {
                name: [item["name"] for item in select_option_additions(actual[name], shape)]
                for name, shape in desired.items()
                if name in actual and select_option_additions(actual[name], shape)
            }
            if additions:
                option_additions[category] = additions
        return {
            "missing_properties": missing,
            "incompatible_properties": incompatible,
            "select_option_additions": option_additions,
            "missing_relations": self._missing_relations(portable_schema),
        }

    def _missing_relations(
        self, portable_schema: Mapping[str, object] | None
    ) -> dict[str, list[str]]:
        """Portable relation shapes this workspace has no property for yet, by source
        category. Until ``mem schema apply`` creates them, writing one of these links
        fails -- so a diff that omitted them called an unusable workspace clean."""
        held = {tuple(shape) for shape in self.state.get("relations", [])}
        missing: dict[str, set[str]] = {}
        shapes = (portable_schema or {}).get("relations", [])
        for shape in shapes if isinstance(shapes, list) else []:
            kind, origin = str(shape["type"]), str(shape["source"])
            target = str(shape["target"])
            if (kind, origin, target) not in held:
                missing.setdefault(origin, set()).add(f"{kind} · {target}")
        return {category: sorted(names) for category, names in missing.items()}

    @locked
    def apply_schema(self) -> dict[str, list[str]]:
        """Create missing managed properties; never remove or rename user properties."""
        applied = {}
        for category, source_id in self.state["categories"].items():
            source = self.client.request("GET", f"data_sources/{source_id}").json()
            actual = source.get("properties", {})
            desired_schema = self._desired_properties(category)
            missing, _ = missing_or_incompatible(actual, desired_schema)
            relation_props = {
                f"{kind} · {target}": {
                    "relation": {
                        "data_source_id": self.state["categories"][target],
                        "single_property": {},
                    }
                }
                for kind, origin, target in self.state.get("relations", [])
                if origin == category
            }
            desired = {name: desired_schema[name] for name in missing}
            for name, shape in desired_schema.items():
                if name not in actual:
                    continue
                options = select_option_updates(actual[name], shape)
                if options:
                    desired[name] = {"select": {"options": options}}
            desired.update(relation_props)
            if desired:
                self.client.request(
                    "PATCH", f"data_sources/{source_id}", json={"properties": desired}
                )
                applied[category] = sorted(desired)
        return applied

    @locked
    def schema_apply(self, portable_schema: Mapping[str, object]) -> dict[str, list[str]]:
        categories = portable_schema.get("categories", {})
        self.state["portable_categories"] = categories
        self._save_state()
        self._execute_resources(page_resources(self.parent_page_id))
        names = categories if isinstance(categories, list) else categories.keys()
        ordered = sorted((str(category) for category in names), key=lambda item: item != "project")
        for category in ordered:
            self.provision(str(category))
        for relation in portable_schema.get("relations", []):
            if isinstance(relation, Mapping):
                shape = [
                    str(relation["type"]),
                    str(relation.get("source", relation.get("from"))),
                    str(relation.get("target", relation.get("to"))),
                ]
                if shape not in self.state.setdefault("relations", []):
                    self.state["relations"].append(shape)
        self._save_state()
        return self.apply_schema()

    @locked
    def schema_import(
        self, portable_schema: Mapping[str, object]
    ) -> dict[str, object]:
        """Adopt only structures representable by mem's portable schema."""
        result = dict(portable_schema)
        categories = dict(result.get("categories", {}))
        for category in self.state["categories"]:
            categories.setdefault(category, {})
        result["categories"] = categories
        result["relations"] = [
            {"type": kind, "source": origin, "target": target}
            for kind, origin, target in self.state.get("relations", [])
        ]
        return result

    def _legacy_project_inputs(
        self, sources: Mapping[str, Mapping[str, Any]]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        legacy_categories = {
            category
            for category, source in sources.items()
            if source.get("properties", {}).get("Project")
        }
        pages = []
        for category in sorted(legacy_categories):
            source_id = self.state["categories"][category]
            for page in self.client.paginate(
                "POST", f"data_sources/{source_id}/query"
            ):
                pages.append({**page, "category": category})
        project_pages = []
        source_id = self.state["categories"].get("project")
        if source_id:
            project_pages = list(
                self.client.paginate("POST", f"data_sources/{source_id}/query")
            )
        return pages, project_pages

    def _create_migrated_project(self, key: str) -> None:
        source_id = self.provision("project")
        timestamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        ref = f"projects/{key}.md"
        fields = {
            "id": f"legacy-project-{key}",
            "category": "project",
            "title": key,
            "project_key": key,
            "status": "active",
            "created": timestamp,
            "updated": timestamp,
        }
        content = render_document(new_document(fields, "Migrated from legacy Project metadata."))
        rev = revision(content)
        _, properties = self._properties(content, rev, ref=ref)
        page = self.client.request(
            "POST",
            "pages",
            json={
                "parent": {"type": "data_source_id", "data_source_id": source_id},
                "properties": properties,
                "markdown": self._page_markdown(content, ref=ref),
            },
        ).json()
        self.state["pages"][ref] = {
            "page_id": page["id"],
            "revision": rev,
            "category": "project",
            "entity_id": fields["id"],
            "properties": properties,
        }
        self._save_state()

    def _apply_legacy_project_migration(
        self,
        sources: Mapping[str, Mapping[str, Any]],
        pages: list[dict[str, Any]],
        project_pages: list[dict[str, Any]],
    ) -> list[str]:
        checkpoint = self.state.get("legacy_project_migration", {})
        plan = plan_legacy_project_migration(
            sources=sources,
            pages=pages,
            project_pages=project_pages,
            state=checkpoint,
        )
        for key in plan.missing_project_keys:
            self._create_migrated_project(key)
        if plan.missing_project_keys:
            project_pages = [
                {"id": page["page_id"], "properties": page.get("properties", {})}
                for page in self.state["pages"].values()
                if page.get("category") == "project"
            ]
            plan = plan_legacy_project_migration(
                sources=sources,
                pages=pages,
                project_pages=project_pages,
                state=checkpoint,
            )
        projects_by_key, _ = project_page_maps(project_pages)
        migrated = []
        for item in plan.backfills:
            managed = encode_managed_fields(
                item.category,
                {"projects": [item.project_key]},
                project_page_ids=projects_by_key,
            )
            self.client.request(
                "PATCH", f"pages/{item.page_id}", json={"properties": managed}
            )
            checkpoint = mark_completed(checkpoint, item.page_id)
            self.state["legacy_project_migration"] = checkpoint
            self._save_state()
            migrated.append(item.page_id)
        final = plan_legacy_project_migration(
            sources=sources,
            pages=pages,
            project_pages=project_pages,
            state=checkpoint,
        )
        for rename in final.renames:
            self.client.request(
                "PATCH",
                f"data_sources/{self.state['categories'][rename.category]}",
                json={
                    "properties": {
                        rename.property_id: {"name": rename.new_name}
                    }
                },
            )
        return migrated

    def _relocate_managed_databases(self) -> list[str]:
        if not self.state.get("databases"):
            return []
        self._execute_resources(page_resources(self.parent_page_id))
        data_page = self.state["workspace"]["resources"]["page.data"]["id"]
        parents = self.state["workspace"].setdefault("database_parents", {})
        moved = []
        for category, database_id in sorted(self.state.get("databases", {}).items()):
            if parents.get(category) == data_page:
                continue
            self.client.request(
                "PATCH",
                f"databases/{database_id}",
                json={"parent": {"type": "page_id", "page_id": data_page}},
            )
            parents[category] = data_page
            self._save_state()
            moved.append(category)
        return moved

    @locked
    def schema_repair(
        self, portable_schema: Mapping[str, object], confirmed: bool = False
    ) -> dict[str, list[str]]:
        if not confirmed:
            raise MemError("schema repair requires explicit confirmation")
        self.state["portable_categories"] = portable_schema.get("categories", {})
        sources = self.schema()["categories"]
        legacy_pages, project_pages = self._legacy_project_inputs(sources)
        # Full migration preflight occurs before any repair write.
        plan_legacy_project_migration(
            sources=sources,
            pages=legacy_pages,
            project_pages=project_pages,
            state=self.state.get("legacy_project_migration", {}),
        )
        repaired = {}
        for category, source in sources.items():
            desired_schema = self._desired_properties(category)
            wrong = {
                name: prop
                for name, prop in source.get("properties", {}).items()
                if name in desired_schema
                and prop.get("type")
                and prop.get("type") not in desired_schema[name]
            }
            if not wrong:
                continue
            source_id = self.state["categories"][category]
            pages = list(self.client.paginate("POST", f"data_sources/{source_id}/query"))
            migrated = {
                page["id"]: {
                    name: converted
                    for name, prop in wrong.items()
                    if (
                        converted := convert_property(
                            page.get("properties", {}).get(name, {}), desired_schema[name]
                        )
                    )
                    is not None
                }
                for page in pages
            }
            properties = {}
            for name, prop in wrong.items():
                properties[prop["id"]] = {"name": f"Legacy {name}"}
                properties[name] = desired_schema[name]
            self.client.request(
                "PATCH", f"data_sources/{source_id}", json={"properties": properties}
            )
            for page_id, values in migrated.items():
                if values:
                    self.client.request(
                        "PATCH", f"pages/{page_id}", json={"properties": values}
                    )
            repaired[category] = sorted(wrong)
        migrated = self._apply_legacy_project_migration(
            sources, legacy_pages, project_pages
        )
        if migrated:
            repaired["legacy_project_pages"] = migrated
        moved = self._relocate_managed_databases()
        if moved:
            repaired["relocated_databases"] = moved
        self.apply_schema()
        return repaired

    @locked
    def declare_relation(self, kind: str, origin: str, target: str) -> None:
        self.provision(origin)
        self.provision(target)
        shape = [kind, origin, target]
        relations = self.state.setdefault("relations", [])
        if shape not in relations:
            relations.append(shape)
            self._save_state()
        self.apply_schema()

    def _properties(
        self, content: str, rev: str, *, ref: str | None = None
    ) -> tuple[str, dict[str, Any]]:
        document = parse_document(content)
        fields = document.frontmatter
        category = str(fields["category"])
        promoted = {
            "title", "project", "projects", "project_key", "tags", "outcome",
            "estimated_gpu_hours", "estimated_impact",
        }
        manifest = {k: v for k, v in fields.items() if k not in promoted}
        if ref is not None:
            manifest["_mem_ref"] = ref
        props = {
            "Title": {"title": [{"text": {"content": str(fields["title"])[:2000]}}]},
            "Authors": rich_text("\n".join(str(author) for author in fields.get("authors", []))),
            "Mem ID": rich_text(fields["id"]),
            "Tags": {"multi_select": [{"name": str(tag)[:100]} for tag in fields.get("tags", [])]},
            "Status": {
                "select": {"name": str(fields["status"])} if fields.get("status") else None
            },
            "Created": date_value(fields.get("created")),
            "Updated": date_value(fields.get("updated")),
            "Writer": rich_text((fields.get("provenance") or {}).get("writer")),
            "Source": rich_text((fields.get("provenance") or {}).get("source")),
            "Revision": rich_text(rev),
            "Mem Manifest": rich_text(
                json.dumps(manifest, default=str, separators=(",", ":"), ensure_ascii=False)
            ),
        }
        projects_by_key, _ = self._project_page_maps()
        try:
            managed = encode_managed_fields(
                category, fields, project_page_ids=projects_by_key
            )
        except ValueError as exc:
            raise MemError(str(exc)) from exc
        if category != "project" and "project" not in self.state["categories"]:
            managed.pop("Projects", None)
        props.update(managed)
        for relation in fields.get("relations", []):
            target_id = str(relation["target"])
            target = next(
                (
                    page
                    for page in self.state["pages"].values()
                    if page.get("entity_id") == target_id
                ),
                None,
            )
            if target is None:
                raise NotFoundError(target_id)
            kind = str(relation["type"])
            shape = [kind, category, target["category"]]
            if shape not in self.state.get("relations", []):
                raise MemError(
                    f"undeclared relation {kind}: {category} -> {target['category']}; "
                    "run 'mem schema apply' to provision the vault's relation shapes"
                )
            prop = f"{kind} · {target['category']}"
            props.setdefault(prop, {"relation": []})["relation"].append(
                {"id": target["page_id"]}
            )
        return category, props

    def _full_text_mode(self) -> str:
        paper = self.vault.config.plugin.get("paper", {})
        page = paper.get("page", {}) if isinstance(paper, dict) else {}
        mode = page.get("full_text", "collapsed") if isinstance(page, dict) else "collapsed"
        if mode not in {"collapsed", "expanded", "omit"}:
            raise MemError("paper page full_text must be collapsed, expanded, or omit")
        return mode

    def _page_markdown(self, content: str, *, ref: str | None = None) -> str:
        document = parse_document(content)
        category = document.frontmatter.get("category")
        if category == "project":
            return render_project_narrative(document.body)
        if category != "paper":
            body = _unwrap_paragraphs(document.body)
            if ref is not None and self.state.get("pages", {}).get(ref, {}).get("inline_images"):
                body = re.sub(
                    r"(?m)^!\[[^\]]*\]\(notion-upload://[^)]+\)\s*$", "", body
                )
            return body
        body = _unwrap_paragraphs(_isolate_upload_images(document.body))
        digest = _region(body, DIGEST_START, DIGEST_END)
        full_text = _region(body, FULL_TEXT_START, FULL_TEXT_END)
        figures = _region(body, FIGURES_START, FIGURES_END)
        if digest is None and full_text is None and figures is None:
            return body
        sections = []
        if digest:
            sections.append(digest)
        mode = self._full_text_mode()
        if full_text is not None and mode != "omit":
            rendered = (
                _toggle_heading("Full text", full_text)
                if mode == "collapsed"
                else f"## Full text\n\n{full_text}"
            )
            sections.append(rendered)
        native_figures = (
            self.state.get("pages", {}).get(ref, {}).get("inline_images", [])
            if ref is not None else []
        )
        if figures or native_figures:
            sections.append(_toggle_heading("Figures", "" if native_figures else figures or ""))
        return "\n\n".join(sections) + ("\n" if sections else "")

    @staticmethod
    def _image_payload(image: Mapping[str, str]) -> dict[str, Any]:
        return {
            "caption": [{
                "type": "text",
                "text": {"content": image["caption"][:2000]},
            }] if image.get("caption") else [],
            "type": "file_upload",
            "file_upload": {"id": image["upload_id"]},
        }

    @staticmethod
    def _upload_ids(markdown: str) -> list[str]:
        pattern = re.compile(
            r"!\[[^\]]*\]\(notion-upload://(?P<markdown>[^)\s]+)\)"
            r"|<img\b[^>]*?\bsrc=[\"']notion-upload://(?P<html>[^\"']+)[\"'][^>]*>",
            re.IGNORECASE,
        )
        return [
            match.group("markdown") or match.group("html")
            for match in pattern.finditer(markdown)
        ]

    @staticmethod
    def _block_text(block: Mapping[str, Any]) -> str:
        """Every string Notion shows for a block, wherever the type parks it.

        ``rich_text`` for prose, ``cells`` for a table row -- collecting
        ``plain_text`` wherever it appears keeps this independent of the shape.
        """
        parts: list[str] = []

        def collect(value: object) -> None:
            if isinstance(value, Mapping):
                if "plain_text" in value:
                    parts.append(str(value["plain_text"]))
                    return
                for item in value.values():
                    collect(item)
            elif isinstance(value, list):
                for item in value:
                    collect(item)

        collect(block.get(str(block.get("type")), {}))
        return "\n".join(parts)

    def _inline_figure_plan(
        self,
        parent_id: str,
        blocks: list[Mapping[str, Any]],
    ) -> list[tuple[str | None, tuple[str, Mapping[str, Any]] | None]]:
        """Where each upload reference of the sent Markdown landed, in page order.

        ``(None, slot)`` is the empty image block Notion leaves where it turned
        ``![](notion-upload://...)`` into a block. ``(upload_id, None)`` is a
        reference the import kept as literal text: Notion stores some runs of a
        long body verbatim in one paragraph, and a reference inside such a run
        never becomes a block (issue #142). Both are references the page still
        accounts for, and only counting the slots made a figure-heavy paper look
        like a partial write -- while pairing slots positionally against every
        reference would hand each slot an upload belonging further up the page.
        """
        found: list[tuple[str | None, tuple[str, Mapping[str, Any]] | None]] = []
        for block in blocks:
            if block.get("type") == "image":
                image = block.get("image", {})
                external = (image.get("external") or {}).get("url")
                if image.get("type") == "external" and not external:
                    found.append((None, (parent_id, block)))
            else:
                found.extend(
                    (upload_id, None)
                    for upload_id in self._upload_ids(self._block_text(block))
                )
            if block.get("has_children"):
                children = list(
                    self.client.paginate("GET", f"blocks/{block['id']}/children")
                )
                found.extend(self._inline_figure_plan(str(block["id"]), children))
        return found

    def _adopt_inline_alt_text(self, ref: str, content: str) -> None:
        """Carry the alt text an author wrote onto the uploaded image blocks.

        Rendering drops each ``![alt](notion-upload://...)`` line -- an image
        block stands in for it -- and Notion serves that block's caption back
        as the alt text. The caption is therefore the only place a round trip
        can keep what the author wrote; captioning with the upload's filename
        instead rewrote every ``![alt]`` to ``![file.png]`` on the next read.
        """
        images = self.state.get("pages", {}).get(ref, {}).get("inline_images", [])
        if not images:
            return
        alts = {
            match.group("upload"): match.group("alt").strip()
            for match in _UPLOAD_IMAGE_ALT.finditer(content)
        }
        proposed = {
            image["upload_id"]: alts.get(image["upload_id"]) or image["name"]
            for image in images
        }
        # A read maps a caption back to its upload, so two images may never
        # share one. Filenames are unique per page; repeated alt text is not.
        repeated = {
            caption for caption, count in Counter(proposed.values()).items() if count > 1
        }
        changed = False
        for image in images:
            caption = proposed[image["upload_id"]]
            caption = image["name"] if caption in repeated else caption
            if image.get("caption") != caption:
                image["caption"] = caption
                changed = True
        if changed:
            self._save_state()

    def _restore_upload_refs(self, markdown: str, ref: str) -> str:
        """Replace expiring Notion file URLs with stable backend upload references."""
        images = self.state.get("pages", {}).get(ref, {}).get("inline_images", [])
        uploads = {
            image.get("caption") or image["name"]: image["upload_id"]
            for image in images
        }

        def restore(match: re.Match[str]) -> str:
            upload_id = uploads.get(match.group("alt"))
            if upload_id is None:
                return match.group(0)
            return f"![{match.group('alt')}](notion-upload://{upload_id})"

        return re.sub(
            r"!\[(?P<alt>[^\]]*)\]\((?P<url>[^)\s]+)\)",
            restore,
            markdown,
        )

    def _renew_upload(self, ref: str, image: dict[str, Any]) -> bool:
        """Re-upload a figure from the bytes still attached to its entity: the
        upload expires, the artifact attached beside the page does not."""
        from .artifacts import NotionArtifactStore, notion_filename, upload_file

        name = str(image["name"])
        artifacts = NotionArtifactStore(self.vault, client=self.client)
        for artifact in (f"{ref}::figures/{name}", f"{ref}::{name}"):
            try:
                image["upload_id"] = upload_file(
                    self.client, notion_filename(name), artifacts.open(artifact).read(),
                    mimetypes.guess_type(name)[0] or "application/octet-stream")
            except (MemError, KeyError):
                continue
            self._save_state()
            return True
        return False

    def _place_images(self, ref: str, parent_id: str, images: Sequence[dict[str, Any]],
                      *, after: str | None = None) -> None:
        """Place this page's figures, surviving the uploads Notion has expired.
        A refused append is applied atomically, so nothing landed: replay it one
        figure at a time, renewing refused uploads from the entity's artifacts and
        dropping what cannot be renewed -- never locking the entity (issue #148)."""
        def send(batch: Sequence[Mapping[str, Any]]) -> bool:
            payload: dict[str, Any] = {"children": [
                {"type": "image", "image": self._image_payload(item)} for item in batch]}
            if after is not None:
                payload["position"] = {"type": "after_block", "after_block": {"id": after}}
            try:
                self.client.request("PATCH", f"blocks/{parent_id}/children", json=payload)
            except httpx.HTTPStatusError as exc:
                if not _expired_upload(exc):
                    raise
                return False
            return True

        if send(images):
            return
        for image in images:
            # A one-image batch was refused on its own; a larger one named no id.
            if (len(images) > 1 and send([image])) or (
                    self._renew_upload(ref, image) and send([image])):
                continue
            logger.warning("dropping figure %s from %s: its Notion upload expired and no "
                           "attached artifact still holds its bytes", image["name"], ref)

    def _append_inline_images(self, ref: str, rendered_markdown: str) -> bool:
        """Place this page's uploads, reporting whether the page now differs."""
        page = self.state["pages"][ref]
        images = page.get("inline_images", [])
        if not images:
            return False
        blocks = list(self.client.paginate("GET", f"blocks/{page['page_id']}/children"))
        full_text_index = next(
            (
                index for index, block in enumerate(blocks)
                if block.get("type") == "heading_2"
                and "".join(
                    item.get("plain_text", "")
                    for item in block.get("heading_2", {}).get("rich_text", [])
                ) == "Full text"
            ),
            None,
        )
        figures = next(
            (
                block for block in blocks
                if block.get("type") == "heading_2"
                and "".join(
                    item.get("plain_text", "")
                    for item in block.get("heading_2", {}).get("rich_text", [])
                ) == "Figures"
            ),
            None,
        )
        upload_ids = self._upload_ids(rendered_markdown)
        if upload_ids and full_text_index is not None:
            full_text = blocks[full_text_index]
            if full_text.get("has_children"):
                inline_parent_id = str(full_text["id"])
                inline_scope = list(
                    self.client.paginate(
                        "GET", f"blocks/{full_text['id']}/children"
                    )
                )
            else:
                inline_parent_id = str(page["page_id"])
                figures_index = blocks.index(figures) if figures is not None else len(blocks)
                inline_scope = blocks[full_text_index + 1 : figures_index]
            plan = self._inline_figure_plan(inline_parent_id, inline_scope)
            if len(plan) != len(upload_ids):
                raise MemError(
                    "Notion accounted for "
                    f"{len(plan)} of {len(upload_ids)} inline figure references"
                )
            images_by_upload = {image["upload_id"]: image for image in images}
            for (rendered_id, slot), upload_id in zip(plan, upload_ids, strict=True):
                if rendered_id is not None and rendered_id != upload_id:
                    raise MemError(
                        "Notion reordered the inline figure references: "
                        f"expected {upload_id}, found {rendered_id}"
                    )
                if slot is None:
                    # Kept as text, so its Markdown reference is still on the
                    # page and the Figures gallery below still shows the image.
                    continue
                parent_id, block = slot
                try:
                    image = images_by_upload[upload_id]
                except KeyError as exc:
                    raise MemError(
                        f"Notion inline figure references unknown upload {upload_id}"
                    ) from exc
                self._place_images(ref, str(parent_id), [image], after=str(block["id"]))
                self.client.request("DELETE", f"blocks/{block['id']}")
        target_id = figures["id"] if figures is not None else page["page_id"]
        for index in range(0, len(images), 100):
            self._place_images(ref, str(target_id), images[index:index + 100])
        return True

    def _canonical_content(
        self,
        markdown: str,
        properties: Mapping[str, Any],
        *,
        ref: str | None = None,
    ) -> str:
        if ref is not None:
            markdown = self._restore_upload_refs(markdown, ref)
        manifest_text = property_text(properties.get("Mem Manifest", {}))
        legacy = parse_document(markdown) if markdown.startswith(("---\n", "---\r\n")) else None
        if not manifest_text:
            if legacy is not None:
                return markdown
            raise MemError("Notion page is missing its Mem Manifest")
        try:
            fields = json.loads(manifest_text)
        except json.JSONDecodeError as exc:
            raise MemError("Notion page has an invalid Mem Manifest") from exc
        if legacy is not None:
            fields = {**dict(legacy.frontmatter), **fields}
        fields.pop("_mem_ref", None)
        fields["id"] = property_text(properties.get("Mem ID", {})) or fields.get("id")
        fields["title"] = property_text(properties.get("Title", {})) or fields.get("title")
        category = str(fields.get("category", ""))
        _, project_keys_by_page = self._project_page_maps()
        try:
            managed = decode_managed_fields(
                category,
                properties,
                project_keys_by_page=project_keys_by_page,
            )
        except ValueError as exc:
            raise MemError(str(exc)) from exc
        for field in (
            "project", "projects", "project_key", "outcome",
            "estimated_gpu_hours", "estimated_impact",
        ):
            fields.pop(field, None)
        fields.update(managed)
        tags_prop = properties.get("Tags", {})
        tags = [
            item.get("name", "") for item in tags_prop.get("multi_select", [])
            if item.get("name")
        ]
        if tags:
            fields["tags"] = tags
        else:
            fields.pop("tags", None)
        authors = property_text(properties.get("Authors", {}))
        if authors:
            fields["authors"] = [item.strip() for item in authors.splitlines() if item.strip()]
        else:
            fields.pop("authors", None)
        for field, prop_name in (("status", "Status"), ("created", "Created"),
                                 ("updated", "Updated")):
            value = property_text(properties.get(prop_name, {}))
            if value:
                fields[field] = value
        writer = property_text(properties.get("Writer", {}))
        source = property_text(properties.get("Source", {}))
        if writer or source:
            fields["provenance"] = {
                key: value for key, value in (("writer", writer), ("source", source)) if value
            }

        body = legacy.body if legacy is not None else markdown
        if category == "project":
            narrative = _region(
                body, PROJECT_NARRATIVE_START, PROJECT_NARRATIVE_END
            )
            if narrative is None:
                raise MemError("project page is missing its managed narrative region")
            body = narrative
        full_text = _region(body, FULL_TEXT_START, FULL_TEXT_END)
        figures = _region(body, FIGURES_START, FIGURES_END)
        digest = _region(body, DIGEST_START, DIGEST_END)
        if any(value is not None for value in (digest, full_text, figures)):
            if full_text is not None:
                full_text = _unwrap_toggle(full_text, "Full text")
                full_text = full_text.removeprefix("## Full text").strip()
            if figures is not None:
                figures = _unwrap_toggle(figures, "Figures")
        elif (presentation := _split_paper_page(body)) is not None:
            digest, full_text, figures = presentation
        if any(value is not None for value in (digest, full_text, figures)):
            body = "\n\n".join(
                (
                    f"{DIGEST_START}\n{digest or ''}\n{DIGEST_END}",
                    f"{FULL_TEXT_START}\n{full_text or ''}\n{FULL_TEXT_END}",
                    f"{FIGURES_START}\n{figures or ''}\n{FIGURES_END}",
                )
            ) + "\n"
        return render_document(new_document(fields, body))

    def _remote_markdown(self, page_id: str) -> str:
        """Whole-page Markdown, refusing the partial answer Notion may return."""
        data = self.client.request("GET", f"pages/{page_id}/markdown").json()
        if data.get("truncated"):
            raise MemError(
                f"Notion returned truncated Markdown for page {page_id}; "
                "storing it would drop the rest of the body"
            )
        return normalize_markdown(data["markdown"])

    def _page_id(self, ref: str) -> str:
        try:
            return self.state["pages"][ref]["page_id"]
        except KeyError as exc:
            raise NotFoundError(ref) from exc

    @locked
    def scan(self, cursor: str | None = None) -> ScanBatch:
        """Return a complete hash snapshot.

        Notion currently provides no cursor that reliably includes direct
        enhanced-Markdown edits: page timestamps can remain unchanged. We
        therefore ignore the prior cursor, hash remote Markdown, and return a
        complete snapshot. Content is retained only in this process until
        ``read`` consumes it.
        """
        if self.state.get("events", {}).get("active"):
            return self._scan_events(cursor)
        del cursor
        seen = set()
        items = []
        for category, source_id in self.state["categories"].items():
            for page in self.client.paginate("POST", f"data_sources/{source_id}/query"):
                props = page.get("properties", {})
                manifest_text = property_text(props.get("Mem Manifest", {}))
                try:
                    manifest = json.loads(manifest_text)
                    ref = manifest["_mem_ref"]
                except (KeyError, json.JSONDecodeError):
                    continue
                rev = property_text(props.get("Revision", {}))
                known = self.state["pages"].get(ref, {})
                edited = page.get("last_edited_time", "")
                known.update(
                    page_id=page["id"],
                    revision=known.get("revision", rev),
                    category=category,
                    entity_id=manifest.get("id"),
                    pending_last_edited_time=edited,
                    properties=props,
                )
                self.state["pages"][ref] = known
                seen.add(ref)
                # Neither query nor retrieve-page last_edited_time reliably changes
                # after enhanced-Markdown edits. Hash remote Markdown for correctness;
                # cache it only in memory so sync does not fetch a changed page twice.
                markdown = self._remote_markdown(str(page["id"]))
                canonical = self._canonical_content(markdown, props, ref=ref)
                self._scan_content[ref] = canonical
                scan_revision = revision(canonical)
                items.append(StoredContent(ref, scan_revision))
        for ref in set(self.state["pages"]) - seen:
            del self.state["pages"][ref]
        self._save_state()
        fingerprint = revision(
            "\n".join(f"{item.ref}\0{item.revision}" for item in items)
        )
        return ScanBatch(items=items, cursor=f"snapshot:{fingerprint}", complete_snapshot=True)

    def _live_properties(self, ref: str, page_id: str) -> Mapping[str, Any]:
        """Re-read properties from Notion rather than trusting the local cache.

        Canonical frontmatter lives in properties, not in the page body, so a
        writer that changed only properties — every artifact attach and every
        namespaced ``set_fields`` save — leaves the Markdown untouched. Reading
        cached properties made the revision check blind to those changes, and
        the next writer silently overwrote them.
        """
        page = self.client.request("GET", f"pages/{page_id}").json()
        properties = page.get("properties")
        if not isinstance(properties, Mapping):
            return self.state["pages"][ref].get("properties", {})
        self.state["pages"][ref]["properties"] = dict(properties)
        return properties

    @locked
    def read(self, ref: str) -> StoredContent:
        page_id = self._page_id(ref)
        content = self._scan_content.pop(ref, None)
        if content is None:
            content = self._canonical_content(
                self._remote_markdown(page_id),
                self._live_properties(ref, page_id),
                ref=ref,
            )
        return self._record_revision(ref, content)

    def _record_revision(self, ref: str, content: str) -> StoredContent:
        """Register ``content`` as this page's canonical state and revision."""
        current = revision(content)
        page = self.state["pages"][ref]
        page["revision"] = current
        pending = page.pop("pending_last_edited_time", None)
        if pending is not None:
            page["last_edited_time"] = pending
        self._save_state()
        return StoredContent(ref, current, content)

    def _settled(
        self, ref: str, markdown: str, page: Mapping[str, Any]
    ) -> StoredContent:
        """The canonical state a write landed at, from what Notion already sent.

        ``markdown`` is the body this write has already read back and vetted,
        and the page object every page write answers with carries the
        properties exactly as a retrieve would report them, Notion's
        normalisation included. The provider lock is still held, so nothing
        can have touched the page since -- reading it back again would only
        re-fetch this thread's own write.
        """
        properties = page.get("properties")
        if not isinstance(properties, Mapping):  # a response without the page
            properties = self._live_properties(ref, self._page_id(ref))
        else:
            self.state["pages"][ref]["properties"] = dict(properties)
        # Any content a scan primed for this ref predates this write.
        self._scan_content.pop(ref, None)
        return self._record_revision(
            ref, self._canonical_content(markdown, properties, ref=ref)
        )

    @locked
    def create(self, ref: str, content: str) -> StoredContent:
        if ref in self.state["pages"]:
            raise MemError(f"content already exists: {ref}")
        rev = revision(content)
        document = parse_document(content)
        category = str(document.frontmatter["category"])
        source_id = self.provision(category)
        _, properties = self._properties(content, rev, ref=ref)
        payload = {
            "parent": {"type": "data_source_id", "data_source_id": source_id},
            "icon": category_icon(category),
            "properties": properties,
            "markdown": self._page_markdown(content, ref=ref),
        }
        page = self.client.request("POST", "pages", json=payload).json()
        self.state["pages"][ref] = {
            "page_id": page["id"],
            "revision": rev,
            "category": category,
            "entity_id": str(document.frontmatter["id"]),
            "last_edited_time": page.get("last_edited_time", ""),
            "properties": properties,
        }
        self._save_state()
        if category == "project":
            project_key = document.frontmatter.get("project_key")
            if project_key:
                self._reconcile_project_or_defer(ref, str(project_key))
        # Notion canonicalizes the Markdown it was sent, so the body has to be
        # read back -- and that one read is both what ``assert_persisted``
        # weighs and what the page settles at. The properties came back on the
        # create itself.
        markdown = self._remote_markdown(page["id"])
        assert_persisted(payload["markdown"], markdown)
        canonical = self._settled(ref, markdown, page)
        if canonical.revision != rev:
            _, canonical_props = self._properties(
                canonical.content or "", canonical.revision, ref=ref
            )
            self.client.request(
                "PATCH", f"pages/{page['id']}", json={"properties": canonical_props}
            )
        return canonical

    def _check(self, ref: str, expected: str) -> StoredContent:
        current = self.read(ref)
        if current.revision != expected:
            raise RevisionMismatchError(expected, current.revision)
        return current

    @locked
    def replace(self, ref: str, content: str, if_revision: str) -> StoredContent:
        self._check(ref, if_revision)
        return self._write(ref, content)

    def _write(self, ref: str, content: str) -> StoredContent:
        """Write ``content`` to a page whose revision the caller just checked."""
        page_id = self._page_id(ref)
        page_markdown = self._page_markdown(content, ref=ref)
        category = str(parse_document(content).frontmatter["category"])
        if category == "project":
            current = self.client.request("GET", f"pages/{page_id}/markdown").json()
            update = plan_project_narrative_update(
                current["markdown"], parse_document(content).body,
                truncated=bool(current.get("truncated")),
            )
            result = (
                current
                if update is None
                else self.client.request(
                    "PATCH", f"pages/{page_id}/markdown", json=update.payload()
                ).json()
            )
        else:
            result = self.client.request(
                "PATCH",
                f"pages/{page_id}/markdown",
                json={
                    "type": "replace_content",
                    "replace_content": {"new_str": page_markdown},
                },
            ).json()
        actual = normalize_markdown(result.get("markdown", page_markdown))
        # Notion canonicalizes Markdown. Verify replacement before appending
        # native uploaded image children, whose Markdown appears only afterward.
        immediate = self._remote_markdown(page_id)
        if revision(immediate) != revision(actual):
            raise StorageConflictError(revision(actual), revision(immediate))
        actual = immediate  # equal by the check above, and the later of the two
        self._adopt_inline_alt_text(ref, content)
        if self._append_inline_images(ref, page_markdown):
            # Uploaded images reach the page's Markdown only once appended, so
            # only then is there a newer page for ``assert_persisted`` to weigh.
            actual = self._remote_markdown(page_id)
        assert_persisted(page_markdown, actual)
        _, provisional = self._properties(content, revision(content), ref=ref)
        canonical = self._canonical_content(actual, provisional, ref=ref)
        _, properties = self._properties(canonical, revision(canonical), ref=ref)
        page = self.client.request(
            "PATCH", f"pages/{page_id}", json={"properties": properties}
        ).json()
        # ``canonical`` was built from the provisional properties, but the page
        # now stores the ones derived from ``canonical`` itself, so the revision
        # handed to a caller has to be the one those settle at -- callers chain
        # writes on this value, and an unreproducible one breaks them. This
        # PATCH answers with the page carrying exactly them.
        return self._settled(ref, actual, page)

    @locked
    def update(
        self, ref: str, fields: Mapping[str, object], if_revision: str
    ) -> StoredContent:
        current = self._check(ref, if_revision)
        document = parse_document(current.content or "")
        document.frontmatter.update(fields)
        # ``_check`` read the page under this same lock hold and nothing has
        # gone out to Notion since, so the revision ``replace`` would verify is
        # the one that read just produced.
        return self._write(ref, render_document(document))

    @locked
    def delete(self, ref: str, if_revision: str) -> None:
        self._check(ref, if_revision)
        self.client.request("PATCH", f"pages/{self._page_id(ref)}", json={"in_trash": True})
        del self.state["pages"][ref]
        self._save_state()

    @locked
    def put_inline_asset(
        self, ref: str, name: str, content: bytes, media_type: str
    ) -> InlineAsset:
        from .artifacts import notion_filename, upload_file

        self._page_id(ref)
        upload_id = upload_file(self.client, notion_filename(name), content, media_type)
        images = self.state["pages"][ref].setdefault("inline_images", [])
        images[:] = [image for image in images if image["name"] != name]
        images.append({"name": name, "caption": name, "upload_id": upload_id})
        self._save_state()
        return InlineAsset(f"notion-upload://{upload_id}", revision(content))
