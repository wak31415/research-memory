"""Bounded relation traversal: a single recursive CTE walks resolved edges
(``target IS NOT NULL``) outward and/or inward from a start entity, capping depth
and suppressing cycles by tracking the visited path. Edges reachable by more than
one route are deduped to their shortest (then lexicographically first) path.
"""
import json
import sqlite3
from typing import Literal

from pydantic import BaseModel

# Two recursive terms under one CTE: the OUT term follows source->target, the IN
# term follows target->source. ``both`` runs both; a term is switched off by a
# 0 guard. Cycle check: the far node must not already appear in the '/'-delimited
# path (wrapped in '/' so ids match only on whole segments).
_SQL = """
WITH RECURSIVE walk(node, source, target, type, direction, depth, path) AS (
  SELECT :start, NULL, NULL, NULL, NULL, 0, :start
  UNION ALL
  SELECT r.target, r.source, r.target, r.type, 'out', w.depth + 1, w.path || '/' || r.target
    FROM walk w JOIN relations r ON r.source = w.node
   WHERE :want_out AND w.depth < :max_depth AND r.target IS NOT NULL
     AND (:all_types OR r.type IN (SELECT value FROM json_each(:types)))
     AND instr('/' || w.path || '/', '/' || r.target || '/') = 0
  UNION ALL
  SELECT r.source, r.source, r.target, r.type, 'in', w.depth + 1, w.path || '/' || r.source
    FROM walk w JOIN relations r ON r.target = w.node
   WHERE :want_in AND w.depth < :max_depth
     AND (:all_types OR r.type IN (SELECT value FROM json_each(:types)))
     AND instr('/' || w.path || '/', '/' || r.source || '/') = 0
)
SELECT source, target, type, direction, depth, path
  FROM walk WHERE depth > 0 ORDER BY depth, path
"""


class Edge(BaseModel):
    source: str                        # relation's stored source id
    target: str                        # relation's stored target id (always resolved)
    type: str
    direction: Literal["out", "in"]    # how this hop was walked, relative to the near node
    depth: int                         # 1 = adjacent to start
    path: list[str]                    # entity ids from start to far node, inclusive


def traverse(conn: sqlite3.Connection, start_id: str,
             direction: Literal["in", "out", "both"] = "both",
             rel_types: list[str] | None = None, max_depth: int = 5) -> list[Edge]:
    """Resolved edges reachable from ``start_id`` within ``max_depth`` hops, in
    ``depth, path`` order with each edge (source, target, type) reported once at
    its shortest path."""
    params = {
        "start": start_id,
        "max_depth": max_depth,
        "want_out": int(direction in ("out", "both")),
        "want_in": int(direction in ("in", "both")),
        "all_types": int(rel_types is None),
        "types": json.dumps(rel_types or []),
    }
    edges: list[Edge] = []
    seen: set[tuple[str, str, str]] = set()
    for r in conn.execute(_SQL, params):
        key = (r["source"], r["target"], r["type"])
        if key in seen:
            continue
        seen.add(key)
        edges.append(Edge(source=r["source"], target=r["target"], type=r["type"],
                          direction=r["direction"], depth=r["depth"], path=r["path"].split("/")))
    return edges
