"""Matched-picture capacity for bundles that refuse too many (12-13).

The suite planner may place up to ten pictures, but three bundles draw at most
four and raise when a plan holds more, after paid planning (prod 12-13:
bihuo-10 failed at ``runtime.py:38`` with ``Gallery supports current+3
history``). Before compiling, a plan over the bundle's limit keeps that many
pictures spread over the video (first and last kept, in time order); the rest
are left out. Disabled rows are kept as they are: every bundle skips them.
Kept out of the bundles so their identity, which retries must match, stays
byte-identical.
"""

from __future__ import annotations

import logging
from typing import Any

VERSION = "bihuo-material-capacity/1"
# Bundle limit on enabled matched pictures.
LIMITS = {
    "bihuo-10-v1": 4,  # fk-1017-share-paper runtime.py: len(mats)>4
    "bihuo-14-v1": 4,  # fk-1102-brief-teal full_engine.py: >4 assignments
    "bihuo-24-v1": 4,  # fk-1112-qingbai-bilingual runtime.py: len(mats)>=4
}

log = logging.getLogger(__name__)


def _start(row: dict[str, Any]) -> float:
    try:
        return float(row.get("start") or 0)
    except (TypeError, ValueError):
        return 0.0


def spread(count: int, keep: int) -> list[int]:
    """``keep`` indices out of ``count``, evenly spaced, first and last kept."""
    if count <= keep:
        return list(range(count))
    if keep <= 1:
        return [0][:keep]
    return sorted({round(i * (count - 1) / (keep - 1)) for i in range(keep)})


def cap_materials(template_id: str, resolved: dict[str, Any]) -> dict[str, Any]:
    """The plan with at most the bundle's number of enabled pictures."""
    limit = LIMITS.get(template_id)
    rows = resolved.get("materials")
    if limit is None or not isinstance(rows, list):
        return resolved
    enabled = [
        i
        for i, row in enumerate(rows)
        if isinstance(row, dict) and row.get("enabled") is not False
    ]
    if len(enabled) <= limit:
        return resolved
    ordered = sorted(enabled, key=lambda i: _start(rows[i]))
    keep = {ordered[i] for i in spread(len(ordered), limit)}
    dropped = set(enabled) - keep
    log.warning(
        "material_capacity_trimmed template=%s planned=%s kept=%s",
        template_id,
        len(enabled),
        len(keep),
    )
    return {
        **resolved,
        "materials": [r for i, r in enumerate(rows) if i not in dropped],
    }
