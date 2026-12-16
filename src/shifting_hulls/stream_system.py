"""The running system in one process, fed only by the published streams.

:class:`StreamSystem` is what ``scripts/pipeline/run_loop.py`` does through
Redis and PostgreSQL, without either: it receives every published record
(it has the publisher interface, ``xadd``), keeps the features in a
:class:`~shifting_hulls.features.StreamFeatureStore`, and makes each day's plan
with one of the methods below, through the plan validator. It is the fast
path for experiments (``scripts/analysis/measure_scorer.py``) and the tests.

Eligibility comes from the same sources as ``plan_validator.load_ledger``:
the system's own outcomes and the AIS sightings of the last
``liveness_days`` days. Methods:

* ``churn_rule``: distinct MMSIs per hull, as ``baselines.rank_by_churn``;
* ``random``: the random picker over the eligible hulls;
* ``scorer``: the risk scorer's ranking (``shifting_hulls.scorer``), frozen,
  or retrained once on ``retrain_day`` for the drift condition.

Every decision keeps the features it was made from (``features_by_day``), so
the system's own outcomes can be turned into training labels afterwards.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from shifting_hulls.baselines import RankedHull, pick_random
from shifting_hulls.features import Features, StreamFeatureStore, assemble_features
from shifting_hulls.plan_validator import (
    DEFAULT_LIVENESS_DAYS,
    InspectionLedger,
    decide_plan,
    eligible_top_k,
    identity_map,
)
from shifting_hulls.plans import plan_id_for
from shifting_hulls.scorer import LabelledRow, RiskScorer, labelled_rows, retrain_scorer
from shifting_hulls.simrng import derive_rng

METHODS = ("churn_rule", "random", "scorer")


def rank_by_churn_features(features: Features) -> list[RankedHull]:
    """The churn rule over features: most distinct MMSIs first, ties by IMO."""
    ranked = [RankedHull(imo, values["mmsi_count"]) for imo, values in features.items()]
    return sorted(ranked, key=lambda hull: (-hull.score, hull.imo))


class StreamSystem:
    """A label-blind running system that plans from what was published to it."""

    def __init__(
        self,
        method: str,
        seed: int,
        budget: int,
        clean_cooldown_days: int,
        *,
        scorer: RiskScorer | None = None,
        retrain_day: int | None = None,
        liveness_days: int = DEFAULT_LIVENESS_DAYS,
    ) -> None:
        if method not in METHODS:
            raise ValueError(f"method must be one of {METHODS}, got {method!r}")
        if method == "scorer":
            if scorer is None:
                raise ValueError("the scorer method needs a trained scorer")
            scorer.check_unseen(seed)
        if retrain_day is not None and method != "scorer":
            raise ValueError("only the scorer method can be retrained")
        self.method = method
        self.seed = seed
        self.budget = budget
        self.clean_cooldown_days = clean_cooldown_days
        self.liveness_days = liveness_days
        self.scorer = scorer
        self.retrain_day = retrain_day
        self.store = StreamFeatureStore()
        self.features_by_day: dict[int, Features] = {}
        self.eligible_by_day: dict[int, tuple[str, ...]] = {}
        self.fallbacks = 0
        self._rng = derive_rng(seed, "random-picker", 0)

    def xadd(self, name: str, fields: Mapping[str, str]) -> object:
        return self.store.xadd(name, fields)

    def own_labels(self, before_day: int | None = None) -> list[LabelledRow]:
        """The system's own outcomes so far, as training rows."""
        results = self.store.own_results(
            before_day if before_day is not None else max(self.features_by_day, default=-1) + 1
        )
        return labelled_rows(self.seed, results, self.features_by_day)

    def ranking(self, day: int, features: Features) -> list[RankedHull]:
        if self.method == "scorer":
            assert self.scorer is not None
            return self.scorer.rank(features)
        return rank_by_churn_features(features)

    def decide(self, day: int) -> tuple[str, Sequence[str]] | None:
        """The plan for ``day``, or ``None`` when fewer than K eligible hulls are known."""
        if self.retrain_day is not None and day == self.retrain_day:
            assert self.scorer is not None
            self.scorer = retrain_scorer(self.scorer, self.own_labels(day), self.seed, day)

        groups = self.store.groups(day)
        features = assemble_features(groups, self.store.events(day), day)
        self.features_by_day[day] = features
        identities = identity_map((g.mmsi, g.imo) for g in groups if g.imo is not None)

        ledger = InspectionLedger(
            clean_cooldown_days=self.clean_cooldown_days, liveness_days=self.liveness_days
        )
        for result_day, imo, outcome in self.store.own_results(day):
            ledger.record(result_day, imo, outcome)
        for group in groups:
            hull = group.imo if group.imo is not None else identities.get(group.mmsi)
            recent = [d for d in group.days if d >= day - self.liveness_days]
            if hull is not None and recent:
                ledger.record_sightings(max(recent), [hull])

        known = sorted(set(identities.values()))
        eligible = [imo for imo in known if ledger.is_eligible(imo, day)]
        self.eligible_by_day[day] = tuple(eligible)
        if self.method == "random":
            proposed: Sequence[str] = pick_random(eligible, self.budget, self._rng)
            ranked = known
        else:
            ranked = [hull.imo for hull in self.ranking(day, features)]
            proposed = eligible_top_k(day, ranked, budget=self.budget, ledger=ledger)
        decision = decide_plan(
            day, proposed, ranked, budget=self.budget, ledger=ledger, identities=identities
        )
        if len(decision.hulls) < self.budget:
            return None
        plan_id = plan_id_for(day, self.method)
        if decision.fell_back:
            self.fallbacks += 1
            plan_id += "-fallback"
        return plan_id, decision.hulls
