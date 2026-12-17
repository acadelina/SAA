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


def track_match(records: Sequence[IdentityRecord]) -> dict[str, Any]:
    """The plain track-matching baseline: same hull or not, with a confidence.

    1. Two different reported IMOs: different hulls (confidence 1.0).
    2. Every record reports the same IMO: one hull (1.0).
    3. Otherwise, ordered by first fix, the records are one hull (0.6) when
       they share the ship type class, no record starts before the previous
       one ends, and every hand-over from one record's last fix to the next
       record's first fix needs at most :data:`MAX_SPEED_KNOTS`. A different
       ship type (0.8), overlapping activity (0.8) or an impossible move (0.9)
       means different hulls.

    The confidences are fixed values of the rule, not calibrated.
    """
    if len(records) < 2:
        raise ValueError("resolving identities needs at least two records")
    imos = sorted({r.imo for r in records if r.imo is not None})
    if len(imos) > 1:
        return _verdict(False, 1.0, f"the records report different IMOs: {', '.join(imos)}")
    if imos and all(r.imo is not None for r in records):
        return _verdict(True, 1.0, f"every record reports IMO {imos[0]}")
    if len({r.tanker for r in records}) > 1:
        return _verdict(False, 0.8, "the records have different ship types")

    ordered = sorted(records, key=lambda r: (r.first_seen, r.mmsi))
    for before, after in pairwise(ordered):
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
