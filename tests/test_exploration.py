"""The exploration queue: which hulls a day's few investigations should go to.

The rules under test are the ones that make the queue trustworthy. It must
only offer eligible hulls, rank the cases the scorer cannot judge above the
ones it already ranks well, lose interest in a hull it has just looked at,
and give the same order every time.
"""

from __future__ import annotations

from shifting_hulls.exploration import (
    InvestigationLedger,
    explore_score,
    investigation_queue,
)
from tests.test_agent import make_view


def queue_priority(queue: list[dict[str, object]], imo: str) -> float:
    for entry in queue:
        if entry["imo"] == imo:
            return float(entry["priority"])  # type: ignore[arg-type]
    raise AssertionError(f"{imo} is not in the queue")


def test_the_queue_only_offers_eligible_hulls_best_first() -> None:
    view = make_view()
    queue = investigation_queue(view, {}, n=10)
    assert {e["imo"] for e in queue} == set(view.eligible)
    priorities = [e["priority"] for e in queue]
    assert priorities == sorted(priorities, reverse=True)


def test_the_queue_lifts_the_hull_with_the_detention_over_a_plain_one() -> None:
    # 9000002 carries a detention the scorer cannot see; 9000006 has nothing.
    view = make_view()
    queue = investigation_queue(view, {}, n=3)
    assert queue_priority(queue, "9000002") > queue_priority(queue, "9000006")


def test_a_hull_already_looked_at_loses_priority() -> None:
    view = make_view()
    before = queue_priority(investigation_queue(view, {}, n=3), "9000002")
    after = queue_priority(investigation_queue(view, {"9000002": 2}, n=3), "9000002")
    assert after < before
    entry = next(
        e for e in investigation_queue(view, {"9000002": 2}, n=3) if e["imo"] == "9000002"
    )
    assert entry["explored"] == 2


def test_the_queue_is_deterministic_and_explains_itself() -> None:
    view = make_view()
    assert investigation_queue(view, {}, n=3) == investigation_queue(view, {}, n=3)
    queue = investigation_queue(view, {}, n=3)
    detained = next(e for e in queue if e["imo"] == "9000002")
    assert any("detentions" in reason for reason in detained["reasons"])


def test_the_exploration_score_is_a_fraction_of_the_signals() -> None:
    quiet = explore_score({}, churn_median=1.0, silence_median=24.0)
    loud = explore_score(
        {
            "detentions": 1,
            "has_remark": 1,
            "remark_names_own_mmsi": 1,
            "churn_per_year": 4.0,
            "longest_silence_hours_7d": 96.0,
            "events_30d": 1,
            "days_since_last_event": 2,
        },
        churn_median=1.0,
        silence_median=24.0,
    )
    assert quiet == 0.0 and 0.0 < loud <= 1.0


def test_the_ledger_counts_pulls_and_summarises_findings() -> None:
    ledger = InvestigationLedger()
    ledger.record("9000002", "9000002 was detained in March")
    ledger.record("9000002")
    assert ledger.pulls == {"9000002": 2} and ledger.total_pulls == 2
    assert "9000002 x2" in ledger.summary()
    assert "detained in March" in ledger.summary()
    assert InvestigationLedger().summary() == "You investigated no hull beyond the shortlist."


def test_the_queue_never_leaves_the_plan_s_pool() -> None:
    # A plan may only name hulls from the shortlist, so a queue that reached
    # further down the ranking would invite plans the validator refuses.
    view = make_view()
    queue = investigation_queue(view, {}, n=10, pool=2)
    assert len(queue) == 2
