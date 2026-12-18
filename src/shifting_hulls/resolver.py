"""The identity resolver: are these AIS identities one hull? (plan Section 4).

Two resolvers, with the same input and output: the plain track-matching
baseline, :func:`track_match`, and the LLM resolver, :func:`llm_resolve`, which
asks the shared local LLM with the resolver prompt
(``shifting_hulls.prompts``). Both work on :class:`IdentityRecord`, one
identity as AIS shows it: the rows that share an MMSI and a reported IMO
(possibly none), with their names, flags, ship type class and first and last
fix. The agent's ``get_timeline`` tool returns these records and its
``resolve_identity`` tool takes them back. Both return ``{"same_hull",
"confidence", "reason"}``; the LLM resolver adds ``"error"``, which is
``None`` unless the model could not be asked, another model answered, or its
reply did not parse (then ``same_hull`` is false and ``confidence`` 0, so the
failure is never mistaken for a verdict).
``scripts/analysis/measure_resolver.py`` compares the two (E13).

**What this module may know.** Only published AIS, through the feature
service's aggregates. It imports no simulator module.
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Sequence
from datetime import timedelta
from itertools import pairwise
from typing import Any

from openai import OpenAI, OpenAIError
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from shifting_hulls.features import IdentityGroup
from shifting_hulls.llm import LLMSettings, strip_thinking
from shifting_hulls.prompts import RESOLVER_SYSTEM_PROMPT

logger = logging.getLogger(__name__)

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


# -- The LLM resolver ------------------------------------------------------------


def _record_summary(record: IdentityRecord) -> dict[str, Any]:
    """What the resolver prompt shows of one record (positions to 0.01 degree)."""
    return {
        "mmsi": record.mmsi,
        "imo": record.imo,
        "names": record.names,
        "flags": record.flags,
        "tanker": record.tanker,
        "first_seen": record.first_seen.isoformat(timespec="minutes"),
        "last_seen": record.last_seen.isoformat(timespec="minutes"),
        "first_position": [round(x, 2) for x in record.first_position],
        "last_position": [round(x, 2) for x in record.last_position],
    }


def _hand_overs(records: Sequence[IdentityRecord]) -> list[dict[str, Any]]:
    """For consecutive records by first fix: the gap, the distance, and the checks of the baseline.

    The checks are computed here, not left to the model: ``overlap`` (the next
    record starts before this one ends) and ``possible_move`` (at most
    :data:`MAX_SPEED_KNOTS`).
    """
    ordered = sorted(records, key=lambda r: (r.first_seen, r.mmsi))
    hand_overs = []
    for before, after in pairwise(ordered):
        hours = (after.first_seen - before.last_seen) / _HOUR
        distance = distance_nm(before.last_position, after.first_position)
        hand_overs.append(
            {
                "from_mmsi": before.mmsi,
                "to_mmsi": after.mmsi,
                "hours": round(hours, 1),
                "distance_nm": round(distance, 1),
                "overlap": hours < 0,
                "possible_move": hours >= 0 and distance <= MAX_SPEED_KNOTS * hours,
            }
        )
    return hand_overs


def resolver_messages(records: Sequence[IdentityRecord]) -> list[dict[str, str]]:
    """The chat messages that ask the LLM about ``records``."""
    question = {
        "records": [_record_summary(r) for r in records],
        "hand_overs": _hand_overs(records),
    }
    return [
        {"role": "system", "content": RESOLVER_SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(question)},
    ]


def parse_verdict(content: str | None) -> dict[str, Any]:
    """The verdict in an LLM reply; ``ValueError`` says why a reply is not one.

    The reply's JSON object may be wrapped in a thinking block, a code fence
    or a sentence; the outermost ``{...}`` is read.
    """
    text = strip_thinking(content)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError(f"no JSON object in the reply {text[:200]!r}")
    try:
        answer = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise ValueError(f"the reply's JSON does not parse ({exc}): {text[:200]!r}") from None
    if not isinstance(answer, dict):
        raise ValueError(f"the reply is not a JSON object: {text[:200]!r}")
    same_hull, confidence = answer.get("same_hull"), answer.get("confidence")
    if not isinstance(same_hull, bool):
        raise ValueError(f"same_hull must be true or false, got {same_hull!r}")
    if isinstance(confidence, bool) or not isinstance(confidence, int | float):
        raise ValueError(f"confidence must be a number, got {confidence!r}")
    if not 0 <= confidence <= 1:
        raise ValueError(f"confidence must be from 0 to 1, got {confidence!r}")
    return _verdict(same_hull, float(confidence), str(answer.get("reason", "")).strip())


def llm_resolve(
    records: Sequence[IdentityRecord], client: OpenAI, settings: LLMSettings
) -> dict[str, Any]:
    """The LLM resolver's verdict on ``records``, with ``"error"`` set if there is none.

    A failed request, an answer from another model than ``settings.model``, or
    a reply that is not a verdict comes back as ``same_hull`` false with
    confidence 0 and the cause in ``"error"``.
    """
    if len(records) < 2:
        raise ValueError("resolving identities needs at least two records")
    try:
        response = client.chat.completions.create(
            messages=resolver_messages(records),  # type: ignore[arg-type]
            **settings.request(),
        )
        if response.model != settings.model:
            raise ValueError(
                f"asked for model {settings.model!r} but {response.model!r} answered; "
                "set VLLM_MODEL to the model the server serves"
            )
        choice = response.choices[0]
        if choice.finish_reason == "length":
            raise ValueError("the reply was cut off by the token budget (VLLM_MAX_TOKENS)")
        verdict = parse_verdict(choice.message.content)
    except (OpenAIError, ValueError) as exc:
        logger.warning("the LLM resolver gave no verdict: %s", exc)
        return {**_verdict(False, 0.0, "no verdict"), "error": f"{type(exc).__name__}: {exc}"}
    return {**verdict, "error": None}
