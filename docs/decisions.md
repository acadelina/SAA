# Decision log

Short records of decisions that shaped the system, so that six weeks from now the reason is not lost and nobody reopens a settled question by accident. A decision is **accepted** when the code or the plan reflects it, **proposed** while it is under review, and **open** when we have not decided yet.

Plan-level changes (timeline, scope, thresholds) are recorded in the plan's own change log, Section 8 of [the plan](../Milestone_2_Architecture_and_Plan.md). This file covers the technical decisions behind that.

---

**D1 · 17 Nov 2026 · One-sided success rule against zero, with a pre-registered smallest effect of +1.**
The earlier rule required the lower 95% bound of the paired gain to reach +2. With 10 seeds and a true gain of exactly +2, that rule passes about 3% of the time, so it would reject a real effect. The pass condition is now "the lower bound is above zero", with +1 as the pre-registered smallest effect of interest and +2 reported as a point estimate. Accepted, in plan Section 6. Evidence: `scripts/analysis/check_simulator_design.py`.

**D2 · 17 Nov 2026 · The scorer is the single comparator, not the churn rule or the random picker.**
The churn rule is a signal test, not a competitor: it becomes a reference row. The random picker stays as the floor. Accepted, in plan Section 6.

**D3 · 17 Nov 2026 · A 7-day clean cooldown rather than 30 days.**
The cooldown removes inspected clean hulls from the eligible set, which raises the shadow share among eligible hulls. At 30 days the random baseline moves from 1.12 to 1.43 catches per day, which is a large shift in the quantity being measured. Seven days keeps the effect small while still reflecting a real re-inspection block. Accepted, in [the simulator rules](../specs/simulation_rules.md).

**D4 · 2 Dec 2026 · The pilot's 0.84 AUC is recorded as retrospective.**
The churn figures were measured on data that includes churn which follows a listing, so they cannot support a claim about what the ranking would do ahead of time. The plan now carries the prospective number (0.56 to 0.62 within tankers) next to the pilot figure. Accepted, in plan Section 1 and the evidence log. Basis: E1.

**D5 · 6 Dec 2026 · The backtest uses only the Python standard library.**
No NumPy, pandas or scikit-learn for the AUC, the bootstrap or the logistic regression. The point is that anyone can rerun a result with a stock Python, including on a machine where installing the ML stack fails. The AUC implementation was checked against scikit-learn on the same data (0.8973 against 0.897). Cost: the bootstrap is slower than it would be in NumPy, which is acceptable at 2000 resamples. Accepted, in `scripts/backtest/`.

**D6 · 6 Dec 2026 · The simulator emits 20 AIS messages per hull per day, not the real reporting rate.**
Real Class A vessels report every few seconds, about 4,800 messages per vessel per day in the measured Danish file. Matching that for 1,000 hulls over 30 days means tens of millions of messages per run, which the project's hardware cannot carry. Twenty per day is a documented compromise: a coarse "how many usable fixes did we get today" count. Consequence: a per-message skip cannot produce multi-hour gaps, so gap behaviour has to be modelled separately if it turns out to matter. Accepted, in the simulator config docstring (PR #7).

**D7 · 6 Dec 2026 · The simulator's day boundary: a plan for day d is ranked from the state at the end of day d-1.**
The current daily script takes `before` as the end of day d while labelling the plan as day d, which gives the ranker one day of look-ahead. The spec's replacement rule already implies the end-of-previous-day convention. **Proposed**, issue #11.

**D8 · 6 Dec 2026 · The fleet needs a warm start before any baseline result means anything.**
Every hull currently begins with one MMSI, so the churn rule degenerates to IMO order for the first days of a run and the pilot's 12.5 catches cannot be reproduced by construction. Warm-starting also gives the replacement rule the same sampler it needs. **Proposed**, issue #10.

**D9 · 6 Dec 2026 · `ais_off_prob` is fitted to the no-position-fix rate, not the AIS gap rate.**
A no-fix reading is a per-message event, the same shape as a scheduled slot producing nothing, so the mapping is direct. The measured gap rate assumes vessels report every few seconds and does not transfer to 20 slots per day. Accepted, with the reasoning written into the config, in PR #7.

**D10 · 6 Dec 2026 · CI runs the make targets the README gives a developer.**
`make install`, `make lint`, `make test` and `make test-integration`, rather than a parallel set of CI-only commands. A green check then means the documented path works on a clean machine. **Proposed**, PR #17.

**D12 · 12 Dec 2026 · The simulator's hidden state and the system's view of it are kept apart.**
`SimulatedWorld` (`src/shifting_hulls/simulator_world.py`) holds the labels and applies the catch, replacement and cooldown rules. The running system sees only AIS and the inspection outcomes (spec 1.1), so the validator's eligibility comes from an `InspectionLedger` built from those outcomes alone: a `shadow` outcome means the hull has left the fleet, a `clean` outcome starts the public 7-day cooldown. A test checks that the ledger and the hidden state agree on every hull on every day of a 30-day run. The simulator refuses a plan that breaks the rules instead of falling back, because the fallback is the system's job. Accepted, issue #12.

**D13 · 12 Dec 2026 · One validator path for every plan, in `shifting_hulls.plan_validator`.**
`decide_plan` checks size, unknown identifiers, caught hulls, cooldown and duplicates, and falls back to the scorer's top-K over eligible hulls. `run_day.py` sends the churn rule's plan through it today, and the agent's `submit_inspection_plan` is meant to call the same function, which is what the plan's Week 4 stub agent needs ("on the same validator path as the real agent"). Plan items may be an IMO or an MMSI. An MMSI is linked to a hull only through stored AIS rows that carry both, so two identities of one hull are caught as a duplicate without any hidden data. Accepted, issue #12.

**D14 · 12 Dec 2026 · Rejected plans and fallbacks are rows in `plans`, not a separate table.**
`plans` gains `status` (`accepted`, `rejected`, `fallback`) and a JSON `detail` with the rejected items and the reasons, or the plan a fallback replaces. The executed plan for a day and the fallback rate can then be read from one table, which is what both the intent-to-treat and the valid-plans-only results in plan Section 2.2 need. The columns are added with `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`, so an existing database picks them up. Accepted, issue #12.

**D15 · 12 Dec 2026 · The n-th replacement of a seed is the same hull for every method.**
Replacement draws are keyed on the run seed and the replacement's index, not on the caught hull or the day. Methods catch different hulls, but the hulls that enter in their place are paired across methods, which keeps more of the exogenous draws shared (spec 6.1). Accepted, issue #12; written into spec 1.2 as a clarification.

**D16 · 12 Dec 2026 · Inspection settings are four flat config keys.**
`inspection_budget`, `caught_shadow_action`, `replacement_delay_days` and `clean_cooldown_days` sit in their own block at the end of `SimulatorConfig` and `config/simulator.yaml`, flat like every other key, rather than under the nested `inspection:` block of the sketch in spec 3.3 (which allows the names to change). `replacement_warm_start`, `shadow_cooldown_days` and `invalid_plan_fallback` from that sketch are not keys, because the spec allows exactly one value for each. Values the spec does not define, such as any other `caught_shadow_action`, are rejected on load. Accepted, issue #12.

**D17 · 12 Dec 2026 · How the random-baseline check is run and what tolerance it uses.**
The test runs the random picker on the real simulator through the validator, on the 5 development seeds with 10 picker streams each (50 runs of 30 days), and compares with `check_simulator_design.py`'s 200 runs. One run's mean has an SD of about 0.18, so the difference has a standard error near 0.028 and the test allows 0.09 (about 3 SE). Measured: 1.126 against 1.12 at a 7-day cooldown, 1.447 against 1.43 at 30 days. Evaluation seeds are not used, since they are kept for reported results. Accepted, issue #12.

**D18 · 15 Dec 2026 · Compliance events carry no label information at s = 0, listings included.**
Spec 4.2 draws compliance events per hull-day at 5% for both groups and asks that label-blind event counts match at s = 0, so every base event, its type (listing, detention or registry change), time, delay, identifiers and note is drawn the same way for shadow and clean hulls. That makes listings uninformative, which real listings are not. A listing that depends on the label would be a third channel next to text and coupling, visible to the scorer too, and needs a spec change, not a config value. A catch is not echoed as a detention event: the outcome reaches the system on the results stream only. Accepted, issue #13.

**D19 · 15 Dec 2026 · The coupling channel adds one event per coupled identity change, and counts warm-start hand-overs.**
With probability `coupling_signal`, each identity change of a shadow hull gets an extra event, drawn like a base event, carrying the IMO or the new MMSI and published within 1 day. Identity changes include the hand-over that ends the warm-start history, at day 0 and on a replacement's entry day, because AIS shows both as a switch to a new MMSI. In-run churn alone is about 2.7 changes per run (spec 3.1.1), which would leave the channel nearly empty; with the hand-overs E8 finds 408 shadow changes over the 5 development seeds. Cost: an extra event raises shadow hulls' event counts at s > 0 (0.103 against 0.050 per hull-day at s = 1), which also gives a count-based scorer some signal, so the agent's gain G(s) is if anything understated. Relocating a base event to the change instead would keep counts equal at every s, at the price of knowing future events; not done. Accepted, issue #13; written into spec 4.2 as a clarification.

**D20 · 15 Dec 2026 · The text channel lives in the note of every event about a hull.**
Each hull draws one registry remark at creation from a stream keyed on the seed and its IMO, so a replacement draws its own from the same distribution. With probability `text_signal` a shadow hull's remark names one of its real prior MMSIs, which the system can check against the AIS history; 5% of all hulls carry a generic remark from the same templates naming an MMSI that is none of theirs. The remark appears in every event's note, so the system learns it with the hull's first event (about 78% of hulls have one within 30 days). Shadow hulls with no prior MMSI, 5 to 7% of them, can only get the identity-free re-registration remark, which the generic pool also uses, so at s = 1 the share of shadow hulls with a checkable hint is 0.955 in E8, not 1. Ship names are unchanged. Accepted, issue #13.

**D21 · 15 Dec 2026 · Every compliance rate other than the spec's is an assumption, kept in one config block.**
The 5% per hull-day base rate and the 5% generic remark come from spec 4.2. The type mix (10% listings, 30% detentions, 60% registry changes), the publish delay (exponential, mean 24 hours, capped at 7 days) and the identifier reporting rates (IMO 0.7, MMSI 0.5, name 0.8, with the IMO reported when neither number would be) are our assumptions; no compliance rate has been measured in this project. The 5% base rate gives about 50 events a day at N = 1000, more than the plan's "a few events per simulated day"; the spec is the frozen source, so it wins. Accepted, issue #13; values in `config/simulator.yaml` and the evidence log.

**D22 · 15 Dec 2026 · One daily loop drives all three streams, and each run gets its own storage.**
`simulator_loop.run_streams` runs a day as: replacements enter and their history is published, the system's storage catches up, the injected decision plans from data before the day, then the day's AIS, the compliance events published that day and the results go out. `scripts/pipeline/run_loop.py` does this through Redis and PostgreSQL with an in-process consumer and the churn rule or the random picker. The tables have no seed or run column, so the script refuses a non-empty database or non-empty streams; several seeds need one PostgreSQL database and one Redis database each. Events whose publication falls after the last day are not published. The stream does not create events before a hull enters, so a replacement has no compliance history while day-0 hulls build one up: "no events yet" is weakly more likely for a newcomer. That interacts with the open question on mid-run entrants below. Accepted, issue #13.

**D23 · 15 Dec 2026 · Compliance draws are keyed on the seed and the hull, never on the signal strength.**
Base events come from a stream keyed on (seed, day, hull), coupled events on (seed, hull, change) and remarks on (seed, hull), and the strength only sets thresholds on draws that are made anyway. So within a seed a higher s only adds coupled events and true hints to what a lower s produced, and the base events are the same at every s (spec 6.1: the strength changes text and event content, not the hull list). Event ids are hashes, so they do not say which events are coupled. Accepted, issue #13.

---

## Open questions not yet decided

- **Owner and cover per area.** The plan's risk table requires an owner and a cover for each of the three areas, recorded in the issue tracker. Not yet assigned.
- **Which candidate LLM.** Week 2's done-when includes "LLM chosen". The stand-ins prove the harness works; the 14B candidates have not been reachable yet.
- **Whether gap lengths need their own model.** Depends on what E2's gap distribution shows once it is recorded, and on whether adaptation needs multi-hour dark periods.
- **Hulls that enter mid-run are always shadow.** Every hull first seen after day 0 is a replacement, every replacement is a shadow hull, and its warm-start history ends with an identity change on its entry day. A method that learns "new in the data" or "changed identity this week" gets a signal no real fleet offers. Spec 1.2 accepts the steady-state design, but this consequence is not discussed there. Options: clean newcomers at a matched rate, or a different anchor for the replacement's history. New-hull yield (spec 2.2) is the metric that would show it. Raised in issue #12, needs a spec decision.
- **Day-0 visibility depends on the label.** A day-0 hull with no prior MMSIs has no AIS before day 0, so the day-0 decision cannot see it. On the development seeds that is 33% of clean hulls and 7% of shadow hulls, so the shadow share among visible hulls on day 0 is 6.8%, not 5%. It affects day 0 only. One fix is a pre-day-0 message under each hull's current MMSI. Comes from the warm start (D8, issue #10); not changed in issue #12.
