"""Hybrid search: RRF-fuse the keyword and (optional) vector legs, filter on
entities/relations via SQL, recency-weight dated categories, and rank entities --
each result carrying its best block's evidence locator. ``dated_categories`` and
``log_fn`` are supplied by the service layer; this module stays self-contained.
"""
import re
import sqlite3
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel

from mem.embed import Embedder
from mem.entity import format_ts
from mem.errors import MemError
from mem.fts import search_keyword
from mem.fusion import recency_multiplier, rrf
from mem.index_db import get_entity
from mem.vectors import search_vector

_SINCE_RE = re.compile(r"^(\d+)([dwmy])$")
_UNIT_DAYS = {"d": 1, "w": 7, "m": 30, "y": 365}


class SearchFilters(BaseModel):
    categories: list[str] = []
    tags: list[str] = []
    project: str | None = None
    all_projects: bool = False
    status: str | None = None
    linked_to: str | None = None
    rel: str | None = None
    since: str | None = None


class Locator(BaseModel):
    entity_id: str
    artifact_id: str
    artifact_revision: str
    blocks_revision: str
    block_id: str


class SearchResult(BaseModel):
    entity_id: str
    slug: str
    title: str
    category: str
    score: float
    snippet: str
    locator: Locator


def parse_since(value: str, now: datetime) -> datetime:
    """``<n>d|w|m|y`` window (30-day months, 365-day years) counted back from ``now``,
    or an ISO date/datetime (naive taken as UTC); anything else raises ``MemError``."""
    m = _SINCE_RE.match(value.strip())
    if m:
        return now - timedelta(days=int(m[1]) * _UNIT_DAYS[m[2]])
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        raise MemError(f"invalid --since value: {value!r}") from None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _filter_clause(conn, f: SearchFilters, now: datetime) -> tuple[str, list]:
    """An AND-joined SQL fragment over ``entities`` (+ a ``relations`` subquery for
    ``linked_to``) and its positional params -- empty string when nothing is filtered."""
    where: list[str] = []
    p: list = []
    if f.categories:
        where.append(f"category IN ({','.join('?' * len(f.categories))})")
        p += f.categories
    for tag in f.tags:  # AND: every named tag must be present in the JSON array
        where.append("EXISTS (SELECT 1 FROM json_each(tags) WHERE value = ?)")
        p.append(tag)
    if not f.all_projects and f.project is not None:  # any membership; project-less stays visible
        where.append(
            "(EXISTS (SELECT 1 FROM json_each(projects) WHERE value = ?) "
            "OR json_array_length(projects) = 0)")
        p.append(f.project)
    if f.status is not None:
        where.append("status = ?")
        p.append(f.status)
    if f.since is not None:
        where.append("created >= ?")
        p.append(format_ts(parse_since(f.since, now)))
    if f.linked_to is not None:  # entities linked to X in either direction, optionally by rel type
        ent = get_entity(conn, f.linked_to)
        x = ent.id if ent else f.linked_to
        rt = " AND type = ?" if f.rel else ""
        where.append(f"id IN (SELECT target FROM relations WHERE source = ? AND target IS NOT NULL"
                     f"{rt} UNION SELECT source FROM relations WHERE target = ?{rt})")
        p += [x, f.rel, x, f.rel] if f.rel else [x, x]
    return " AND ".join(where), p


def search(conn, query: str, filters: SearchFilters | None = None,
           embedder: Embedder | None = None, limit: int = 20,
           now: datetime | None = None, dated_categories: frozenset[str] = frozenset(),
           log_fn: Callable[[dict], None] | None = None) -> list[SearchResult]:
    """Fuse + filter + recency-rank entities; each result carries an evidence locator."""
    filters = filters or SearchFilters()
    now = now or datetime.now(UTC)
    kw = search_keyword(conn, query, limit=50)
    vec, vec_error = [], None
    if embedder is not None:  # a model/dims swap before resync makes the vec leg raise; spec says
        try:                  # degrade to keyword-only rather than lose the whole query
            vec = search_vector(conn, embedder, query, limit=50)
        except sqlite3.OperationalError as e:
            vec_error = str(e)
    fused = rrf([[h.block_rowid for h in kw], [h.block_rowid for h in vec]])
    snippets = {h.block_rowid: h.snippet for h in kw}
    results: list[SearchResult] = []
    if fused:
        best: dict[str, tuple[float, object]] = {}  # entity_id -> (best raw block score, row)
        for r in _candidate_rows(conn, fused, filters, now):  # fused blocks whose entity passed
            score, eid = fused[r["rowid"]], r["id"]           # filters, joined to entity metadata
            if eid not in best or score > best[eid][0]:
                best[eid] = (score, r)
        for eid, (score, r) in best.items():
            score *= recency_multiplier(r["created"], r["category"] in dated_categories, now)
            results.append(SearchResult(
                entity_id=eid, slug=r["slug"], title=r["title"], category=r["category"],
                score=score, snippet=snippets.get(r["rowid"]) or r["text"],
                locator=Locator(entity_id=eid, artifact_id=r["artifact_id"],
                                artifact_revision=r["artifact_revision"],
                                blocks_revision=r["blocks_revision"], block_id=r["block_id"])))
        results.sort(key=lambda x: x.score, reverse=True)
        results = results[:limit]
    if log_fn is not None:
        payload = {"query": query, "filters": filters.model_dump(),
                   "keyword": len(kw), "vector": len(vec),
                   "fused": list(fused), "returned": [r.entity_id for r in results]}
        if vec_error is not None:  # note the degraded leg so the service layer can surface it
            payload["vector_leg_error"] = vec_error
        log_fn(payload)
    return results


def _candidate_rows(conn, rowids: Iterable[int], f: SearchFilters, now: datetime) -> list:
    """The fused ``blocks`` rows joined to their entity's metadata, keeping only those
    whose entity satisfies the filters -- locator columns and scoring fields in one pass."""
    where, p = _filter_clause(conn, f, now)
    ids = list(rowids)
    ph = ",".join("?" * len(ids))
    sql = ("SELECT b.rowid AS rowid, b.artifact_id, b.artifact_revision, b.blocks_revision, "
           "b.block_id, b.text, e.id AS id, e.category, e.slug, e.title, e.created "
           f"FROM blocks b JOIN entities e ON e.id = b.entity_id WHERE b.rowid IN ({ph})")
    return conn.execute(f"{sql} AND {where}" if where else sql, ids + p).fetchall()
