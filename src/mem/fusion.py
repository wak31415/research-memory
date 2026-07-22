"""Rank fusion for hybrid search: Reciprocal Rank Fusion across legs, plus a recency multiplier."""
import math
from datetime import datetime


def rrf(legs: list[list[int]], k: int = 60) -> dict[int, float]:
    """RRF over legs (each an ordered list of block rowids): score[r] = Σ 1/(k + rank)."""
    scores: dict[int, float] = {}
    for leg in legs:
        for rank, rowid in enumerate(leg, start=1):
            scores[rowid] = scores.get(rowid, 0.0) + 1.0 / (k + rank)
    return scores

def recency_multiplier(created_iso: str, dated: bool, now: datetime) -> float:
    """Non-dated: 1.0. Dated: decays from 1.0 toward a 0.7 floor, 0.7 + 0.3*exp(-age_days/90)."""
    if not dated:
        return 1.0
    age_days = (now - datetime.fromisoformat(created_iso)).total_seconds() / 86400
    return 0.7 + 0.3 * math.exp(-age_days / 90)
