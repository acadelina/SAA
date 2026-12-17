"""The identity resolver: are these AIS identities one hull? (plan Section 4).

For now this holds only the plain track-matching baseline, :func:`track_match`.
It works on :class:`IdentityRecord`, one identity as AIS shows it: the rows
that share an MMSI and a reported IMO (possibly none), with their names,
flags, ship type class and first and last fix. The agent's ``get_timeline``
tool returns these records and its ``resolve_identity`` tool takes them back.

**What this module may know.** Only published AIS, through the feature
service's aggregates. It imports no simulator module.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import timedelta
from itertools import pairwise
from typing import Any

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from shifting_hulls.features import IdentityGroup

#: A move between two fixes faster than this is not physically possible for
#: a merchant ship, so the two identities cannot be one hull.
MAX_SPEED_KNOTS = 30.0

_EARTH_RADIUS_NM = 3440.065
_HOUR = timedelta(hours=1)


class IdentityRecord(BaseModel):
    """One identity of a hull as AIS shows it (a ``get_timeline`` entry)."""

    model_config = ConfigDict(frozen=True)

    mmsi: str
    imo: str | None = Field(None, description="IMO reported with this MMSI; null if none was")
    names: list[str] = Field(default_factory=list, description="Ship names broadcast (data)")
    flags: list[str] = Field(default_factory=list, description="Flags broadcast (data)")
    tanker: bool = Field(description="Whether the AIS ship type is a tanker (80-89)")
    first_seen: AwareDatetime
    last_seen: AwareDatetime
    first_position: tuple[float, float] = Field(description="(lat, lon) of the first fix")
    last_position: tuple[float, float] = Field(description="(lat, lon) of the last fix")

    @classmethod
    def from_group(cls, group: IdentityGroup) -> IdentityRecord:
        return cls(
            mmsi=group.mmsi,
            imo=group.imo,
            names=sorted(group.names),
            flags=sorted(group.flags),
            tanker=group.tanker,
            first_seen=group.first_seen,
            last_seen=group.last_seen,
            first_position=group.first_position,
            last_position=group.last_position,
        )


def distance_nm(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Great-circle distance between two ``(lat, lon)`` points, in nautical miles."""
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 2 * _EARTH_RADIUS_NM * math.asin(min(1.0, math.sqrt(h)))


def _verdict(same_hull: bool, confidence: float, reason: str) -> dict[str, Any]:
    return {"same_hull": same_hull, "confidence": confidence, "reason": reason}


def merge_by_mmsi(records: Sequence[IdentityRecord]) -> list[IdentityRecord]:
    """One record per MMSI, in first-seen order: records sharing an MMSI are one transponder.

    The simulator omits the IMO on some AIS rows, so one hull's timeline can
    hold an ``(imo, mmsi)`` and an ``(None, mmsi)`` record with overlapping
    times. The merged record runs from the earliest first fix to the latest
    last fix and carries the IMO if any of its records reports one.
    """
    by_mmsi: dict[str, list[IdentityRecord]] = {}
    for record in records:
        by_mmsi.setdefault(record.mmsi, []).append(record)
    merged = []
    for mmsi, group in by_mmsi.items():
        first = min(group, key=lambda r: r.first_seen)
        last = max(group, key=lambda r: r.last_seen)
        merged.append(
            IdentityRecord(
                mmsi=mmsi,
                imo=next((r.imo for r in group if r.imo is not None), None),
                names=sorted({name for r in group for name in r.names}),
                flags=sorted({flag for r in group for flag in r.flags}),
                tanker=first.tanker,
                first_seen=first.first_seen,
                last_seen=last.last_seen,
                first_position=first.first_position,
                last_position=last.last_position,
            )
        )
    return sorted(merged, key=lambda r: (r.first_seen, r.mmsi))


def track_match(records: Sequence[IdentityRecord]) -> dict[str, Any]:
    """The plain track-matching baseline: same hull or not, with a confidence.

    1. Two different reported IMOs: different hulls (confidence 1.0).
    2. The records are merged by MMSI (:func:`merge_by_mmsi`). One MMSI, or
       every MMSI reporting the same IMO: one hull (1.0).
    3. A different ship type class: different hulls (0.8).
    4. Otherwise, ordered by first fix, the MMSIs are one hull (0.6) when no
       MMSI starts before the previous one ends and every hand-over from one
       MMSI's last fix to the next one's first fix needs at most
       :data:`MAX_SPEED_KNOTS`. Overlapping activity (0.8) or an impossible
       move (0.9) means different hulls.

    The confidences are fixed values of the rule, not calibrated.
    """
    if len(records) < 2:
        raise ValueError("resolving identities needs at least two records")
    imos = sorted({r.imo for r in records if r.imo is not None})
    if len(imos) > 1:
        return _verdict(False, 1.0, f"the records report different IMOs: {', '.join(imos)}")
    merged = merge_by_mmsi(records)
    if len(merged) == 1:
        return _verdict(True, 1.0, f"every record has MMSI {merged[0].mmsi}")
    if imos and all(r.imo is not None for r in merged):
        return _verdict(True, 1.0, f"every MMSI reports IMO {imos[0]}")
    if len({r.tanker for r in records}) > 1:
        return _verdict(False, 0.8, "the records have different ship types")

    for before, after in pairwise(merged):
        if after.first_seen < before.last_seen:
            return _verdict(
                False, 0.8, f"MMSIs {before.mmsi} and {after.mmsi} were active at the same time"
            )
        hours = (after.first_seen - before.last_seen) / _HOUR
        distance = distance_nm(before.last_position, after.first_position)
        if distance > MAX_SPEED_KNOTS * hours:
            return _verdict(
                False,
                0.9,
                f"going from MMSI {before.mmsi}'s last fix to MMSI {after.mmsi}'s first fix "
                f"means {distance:.0f} nm in {hours:.1f} h, over {MAX_SPEED_KNOTS:g} knots",
            )
    return _verdict(
        True, 0.6, "same ship type, no overlap in time, and every hand-over is a possible move"
    )
