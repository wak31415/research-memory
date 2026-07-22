"""Hybrid search: RRF-fuse the keyword and (optional) vector legs, recency-weight
dated categories, and rank entities -- each result carrying its best block's evidence
locator. ``dated_categories`` and ``log_fn`` are supplied by the service layer; this
module stays self-contained.
"""
import re
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel

from mem.embed import Embedder
from mem.errors import MemError
from mem.fts import search_keyword
from mem.fusion import recency_multiplier, rrf
from mem.vectors import search_vector

_SINCE_RE = re.compile(r"^(\d+)([dwmy])$")
_UNIT_DAYS = {"d": 1, "w": 7, "m": 30, "y": 365}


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


def search(conn, query: str, embedder: Embedder | None = None, limit: int = 20,
           now: datetime | None = None, dated_categories: frozenset[str] = frozenset(),
           log_fn: Callable[[dict], None] | None = None) -> list[SearchResult]:
    """Fuse + recency-rank entities; each result carries an evidence locator."""
    now = now or datetime.now(UTC)
    kw = search_keyword(conn, query, limit=50)
    vec = search_vector(conn, embedder, query, limit=50) if embedder is not None else []
    fused = rrf([[h.block_rowid for h in kw], [h.block_rowid for h in vec]])
    snippets = {h.block_rowid: h.snippet for h in kw}
    results: list[SearchResult] = []
    if fused:
        best: dict[str, tuple[float, object]] = {}  # entity_id -> (best raw block score, row)
        for r in _candidate_rows(conn, fused):  # fused blocks joined to entity metadata
            score, eid = fused[r["rowid"]], r["id"]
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
        log_fn({"query": query, "keyword": len(kw), "vector": len(vec),
                "fused": list(fused), "returned": [r.entity_id for r in results]})
    return results


def _candidate_rows(conn, rowids: Iterable[int]) -> list:
    """The fused ``blocks`` rows joined to their entity's metadata -- locator columns
    and scoring fields in one pass."""
    ids = list(rowids)
    ph = ",".join("?" * len(ids))
    sql = ("SELECT b.rowid AS rowid, b.artifact_id, b.artifact_revision, b.blocks_revision, "
           "b.block_id, b.text, e.id AS id, e.category, e.slug, e.title, e.created "
           f"FROM blocks b JOIN entities e ON e.id = b.entity_id WHERE b.rowid IN ({ph})")
    return conn.execute(sql, ids).fetchall()
