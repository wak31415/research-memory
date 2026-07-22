"""Body block splitting: an entity body becomes ``blocks`` rows, the retrieval unit
later PRs feed into FTS and vectors, under the reserved artifact id ``body`` with the
entity revision in both revision fields.

Split (deterministic; empty body -> []) on ATX headings ``#``..``######`` recognized
only at line start and outside ``` / ~~~ fenced code; pre-heading text is the ``body``
section. Within a section blank-line paragraphs pack toward TARGET_CHARS under a hard
MAX_CHARS ceiling, and a lone over-ceiling paragraph splits at line boundaries.
``block_id = f"{slug}-{n}"`` (n = 0-based section ordinal; slug = slugify(last heading)
or ``body``). Since ``blocks`` is UNIQUE(entity_id, artifact_id, block_id), a heading slug
repeated in one body suffixes its section slug with that heading's 0-based occurrence
index (two ``Results`` -> ``results-0``/``results-1`` -> ids ``results-0-0``/``results-1-0``).
"""
import re
import sqlite3

from pydantic import BaseModel

from mem.fts import fts_replace
from mem.index_db import EntityRow
from mem.slugs import slugify

TARGET_CHARS, MAX_CHARS = 2400, 3200
_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_BLANK_LINE_RE = re.compile(r"\n[ \t]*\n")


class Block(BaseModel):
    block_id: str
    ordinal: int
    text: str
    section_path: str | None = None
    page: int | None = None


def _sections(body: str) -> list[tuple[str, str | None, str]]:
    """Ordered (content, section_path, base_slug), split on out-of-fence headings."""
    in_fence, stack, out = False, [], [[[], None, "body"]]
    for line in body.split("\n"):
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
        m = None if in_fence else _HEADING_RE.match(line)
        if m is None:
            out[-1][0].append(line)
            continue
        level, heading = len(m.group(1)), m.group(2)
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, heading))
        out.append([[], " > ".join(t for _, t in stack), slugify(heading)])
    return [("\n".join(ls), path, slug) for ls, path, slug in out]


def _pack(units: list[str], sep: str) -> list[str]:
    chunks, cur = [], ""
    for u in units:
        cand = f"{cur}{sep}{u}" if cur else u
        if cur and len(cand) > TARGET_CHARS:
            chunks.append(cur)
            cur = u
        else:
            cur = cand
    if cur:
        chunks.append(cur)
    return chunks


def split_body(body: str) -> list[Block]:
    """Split ``body`` into deterministic retrieval blocks (empty body -> [])."""
    sections = _sections(body)
    slugs = [s[2] for s in sections]
    repeated = {s for s in slugs if slugs.count(s) > 1}
    seen: dict[str, int] = {}
    blocks: list[Block] = []
    for content, path, base in sections:
        if base in repeated:
            section_slug, seen[base] = f"{base}-{seen.get(base, 0)}", seen.get(base, 0) + 1
        else:
            section_slug = base
        units: list[str] = []  # over-ceiling paragraphs line-split, then paragraphs pack
        for para in (p.strip() for p in _BLANK_LINE_RE.split(content)):
            if para:
                units += _pack(para.split("\n"), "\n") if len(para) > MAX_CHARS else [para]
        for ordinal, text in enumerate(_pack(units, "\n\n")):
            blocks.append(Block(block_id=f"{section_slug}-{ordinal}", ordinal=ordinal,
                                text=text, section_path=path))
    seen_ids: dict[str, int] = {}  # final pass: a literal heading can still collide with
    for b in blocks:               # the occurrence-index scheme (e.g. "Results 0"); suffix it
        n = seen_ids.get(b.block_id, 0)
        seen_ids[b.block_id] = n + 1
        if n:
            b.block_id = f"{b.block_id}-dup{n}"
    return blocks


def context_header(title: str, category: str, artifact_role: str, section_path: str | None) -> str:
    header = f"{title} · {category} · {artifact_role}"
    return f"{header} · {section_path}" if section_path else header


def replace_body_blocks(conn: sqlite3.Connection, row: EntityRow, body: str) -> None:
    """Rebuild ``row``'s ``body`` blocks (seam after relations); both revisions = row.revision.
    FTS stays in step in the same transaction: old rows' index entries are cleared while
    their content is still readable (before the rows disappear and rowids may be reused),
    then the freshly inserted blocks are (re)indexed via ``fts_replace``."""
    old = conn.execute(
        "SELECT rowid FROM blocks WHERE entity_id = ? AND artifact_id = 'body'", (row.id,)
    ).fetchall()
    for r in old:
        conn.execute("DELETE FROM blocks_fts WHERE rowid = ?", (r["rowid"],))
    conn.execute("DELETE FROM blocks WHERE entity_id = ? AND artifact_id = 'body'", (row.id,))
    for b in split_body(body):
        conn.execute(
            "INSERT INTO blocks (entity_id, artifact_id, artifact_revision, blocks_revision, "
            "block_id, ordinal, text, context, section_path, page) "
            "VALUES (?, 'body', ?, ?, ?, ?, ?, ?, ?, ?)",
            (row.id, row.revision, row.revision, b.block_id, b.ordinal, b.text,
             context_header(row.title, row.category, "body", b.section_path),
             b.section_path, b.page),
        )
    fts_replace(conn, row.id, "body")
    conn.commit()
