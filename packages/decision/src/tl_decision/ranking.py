from collections.abc import Iterable
from dataclasses import replace

from tl_decision.types import RankedRow, ReadinessStatus


def rank_rows(rows: Iterable[RankedRow]) -> list[RankedRow]:
    """Eligible rows ranked by index desc, provider_id asc; others follow unranked."""
    rows = list(rows)  # a generator would be exhausted by the first pass
    eligible = [r for r in rows if r.status == ReadinessStatus.eligible]
    others = [r for r in rows if r.status != ReadinessStatus.eligible]
    if any(r.index is None for r in eligible):
        raise ValueError("eligible rows need an index")
    eligible.sort(key=lambda r: (-(r.index or 0), r.provider_id))
    ranked = [replace(r, rank=i) for i, r in enumerate(eligible, start=1)]
    return ranked + [replace(r, rank=None) for r in sorted(others, key=lambda r: r.provider_id)]
