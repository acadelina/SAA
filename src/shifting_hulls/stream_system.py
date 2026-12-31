"""The running system in one process, fed only by the published streams.

:class:`StreamSystem` is what ``scripts/pipeline/run_loop.py`` does through
Redis and PostgreSQL, without either: it receives every published record
(it has the publisher interface, ``xadd``), keeps the features in a
:class:`~shifting_hulls.features.StreamFeatureStore`, and makes each day's plan
with one of the methods below, through the plan validator. It is the fast
path for experiments (``scripts/analysis/measure_scorer.py``) and the tests.

Each day's plan starts from the day's view
(``agent_tools.day_view_from_store``): features, the ranking, and eligibility
from the same sources as ``plan_validator.load_ledger``, the system's own
outcomes and the AIS sightings of the last ``liveness_days`` days. Methods:

* ``churn_rule``: distinct MMSIs per hull, as ``baselines.rank_by_churn``;
* ``random``: the random picker over the eligible hulls;
* ``scorer``: the risk scorer's ranking (``shifting_hulls.scorer``), frozen,
  or retrained once on ``retrain_day`` for the drift condition;
* ``stub_agent``: an agent working through the MCP tools
  (``shifting_hulls.agent``), here the stub that submits the scorer's top-K;
* ``agent``: the LLM agent and the LLM resolver (``shifting_hulls.llm_agent``),
  passed in as ``agent=llm_agent_setup(LLMSettings.from_env())``.
  Agent methods need a scorer for the shortlist and the fallback, stop an
  agent after ``agent_timeout_seconds`` (``run_agent_day``'s deadline), and
  keep each day's :class:`~shifting_hulls.agent.AgentResult` (``agent_results``).

Every decision keeps the features it was made from (``features_by_day``), so
the system's own outcomes can be turned into training labels afterwards. For
the experiment harness (``scripts/analysis/run_experiment.py``) it also keeps
the scorer's eligible top-K of each day for the methods in
:data:`SCORER_METHODS` (``top_k_by_day``, for the outside top-K share) and an
agent's wall-clock seconds per day (``agent_seconds``).
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence

from shifting_hulls.agent import (
    DEFAULT_TIMEOUT_SECONDS,
    STUB_AGENT,
    AgentResult,
    AgentSetup,
    run_agent_day,
    setup_for_day,
)
from shifting_hulls.agent_tools import day_view_from_store
from shifting_hulls.baselines import RankedHull, pick_random
from shifting_hulls.exploration import explore_score
from shifting_hulls.features import Features, StreamFeatureStore
from shifting_hulls.plan_validator import DEFAULT_LIVENESS_DAYS, eligible_top_k
from shifting_hulls.plans import plan_id_for
from shifting_hulls.scorer import LabelledRow, RiskScorer, labelled_rows, retrain_scorer
from shifting_hulls.simrng import derive_rng

#: Methods that plan through the agent's MCP tools, with their default agent
#: (``None``: the caller passes one, built from its LLM settings).
AGENT_METHODS: dict[str, AgentSetup | None] = {
    "stub_agent": STUB_AGENT,
    "agent": None,
}
#: A deterministic method that blends the scorer with the evidence it cannot
#: see. It is the headroom probe of E19: whatever it cannot win, no agent
#: reading the same channels can win either, because it applies that evidence
#: directly and without noise.
COMPLIANCE_METHOD = "compliance_rule"
METHODS = ("churn_rule", "random", "scorer", COMPLIANCE_METHOD, *AGENT_METHODS)
#: Methods that plan from the scorer's ranking and so need a scorer.
SCORER_METHODS = ("scorer", COMPLIANCE_METHOD, *AGENT_METHODS)

#: How far the compliance blend may lift a hull above its scorer rank: the
#: exploration score spans 0 to 1, so this is the same weight the agent's
#: investigation queue uses.
COMPLIANCE_WEIGHT = 0.5


def _median(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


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
        agent: AgentSetup | None = None,
        agent_timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        llm_down_from_day: int | None = None,
    ) -> None:
        if method not in METHODS:
            raise ValueError(f"method must be one of {METHODS}, got {method!r}")
        if method in SCORER_METHODS:
            if scorer is None:
                raise ValueError(f"the {method} method needs a trained scorer")
            scorer.check_unseen(seed)
        if retrain_day is not None and method != "scorer":
            raise ValueError("only the scorer method can be retrained")
        if agent is not None and method not in AGENT_METHODS:
            raise ValueError(f"the {method} method does not use an agent")
        self.agent = agent if agent is not None else AGENT_METHODS.get(method)
        if method in AGENT_METHODS and self.agent is None:
            raise ValueError(f"the {method} method needs an agent")
        self.method = method
        self.seed = seed
        self.budget = budget
        self.clean_cooldown_days = clean_cooldown_days
        self.liveness_days = liveness_days
        self.agent_timeout_seconds = agent_timeout_seconds
        #: The "model server down" scenario: agent days from this one on fall back.
        self.llm_down_from_day = llm_down_from_day
        self.scorer = scorer
        self.retrain_day = retrain_day
        self.store = StreamFeatureStore()
        self.features_by_day: dict[int, Features] = {}
        self.eligible_by_day: dict[int, tuple[str, ...]] = {}
        self.agent_results: dict[int, AgentResult] = {}
        self.agent_seconds: dict[int, float] = {}
        self.top_k_by_day: dict[int, tuple[str, ...]] = {}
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

    def rank(self, features: Features) -> list[RankedHull]:
        """The method's ranking, which is also the order of its fallback."""
        if self.method == "random":
            return [RankedHull(imo, 0.0) for imo in sorted(features)]
        if self.method == "churn_rule":
            return rank_by_churn_features(features)
        assert self.scorer is not None
        ranked = self.scorer.rank(features)
        if self.method != COMPLIANCE_METHOD:
            return ranked
        churn = _median([float(f.get("churn_per_year", 0.0) or 0.0) for f in features.values()])
        silence = _median(
            [float(f.get("longest_silence_hours_7d", 0.0) or 0.0) for f in features.values()]
        )
        blended = [
            RankedHull(
                hull.imo,
                hull.score
                + COMPLIANCE_WEIGHT
                * explore_score(
                    features[hull.imo], churn_median=churn, silence_median=silence
                ),
            )
            for hull in ranked
        ]
        return sorted(blended, key=lambda hull: (-hull.score, hull.imo))

    def decide(self, day: int) -> tuple[str, Sequence[str]] | None:
        """The plan for ``day``, or ``None`` when fewer than K eligible hulls are known."""
        if self.retrain_day is not None and day == self.retrain_day:
            assert self.scorer is not None
            self.scorer = retrain_scorer(self.scorer, self.own_labels(day), self.seed, day)

        view = day_view_from_store(
            self.store,
            day,
            self.budget,
            self.rank,
            clean_cooldown_days=self.clean_cooldown_days,
            liveness_days=self.liveness_days,
        )
        self.features_by_day[day] = view.features
        eligible = view.eligible
        self.eligible_by_day[day] = tuple(eligible)
        # The ranking's eligible top-K: the plan of the churn rule and the
        # scorer, and, kept for the methods that rank by the scorer, the
        # reference of the outside top-K share.
        top_k: tuple[str, ...] = ()
        if self.method != "random":
            top_k = eligible_top_k(day, view.ranked_imos, budget=self.budget, ledger=view.ledger)
        if self.method in SCORER_METHODS:
            self.top_k_by_day[day] = top_k
        if self.agent is not None:
            start = time.perf_counter()
            setup = setup_for_day(self.agent, day, self.llm_down_from_day)
            result = run_agent_day(
                view,
                setup.agent,
                setup.resolve,
                timeout_seconds=self.agent_timeout_seconds,
            )
            self.agent_seconds[day] = time.perf_counter() - start
            self.agent_results[day] = result
            decision = result.decision
        elif self.method == "random":
            decision = view.decide(pick_random(eligible, self.budget, self._rng))
        else:
            decision = view.decide(top_k)
        if len(decision.hulls) < self.budget:
            return None
        plan_id = plan_id_for(day, self.method)
        if decision.fell_back:
            self.fallbacks += 1
            plan_id += "-fallback"
        return plan_id, decision.hulls
