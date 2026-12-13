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
`SimulatedWorld` (`src/shifting_hulls/simulator_world.py`) holds the labels and applies the catch, replacement, turnover and cooldown rules. The running system sees only AIS and the inspection outcomes (spec 1.1), so the validator's eligibility comes from an `InspectionLedger` built from those alone: a `shadow` outcome means the hull has left the fleet, a `clean` outcome starts the public 7-day cooldown, and a hull that sent no AIS during the 3 days before the decision is treated as having left (the only way to notice a clean hull retired by D15's turnover). The window trades two errors: a retired hull stays plan-able for up to 2 days after it leaves, and a live hull silent for 3 whole days would be wrongly blocked. One day was too short once issue #14's gap model makes about 1.3% of hull-days fully silent (about 13 live hulls a day). A plan that names a retired hull inside the window is valid as far as the system can know, so the simulator inspects it like any clean hull: outcome `clean`, slot used, cooldown applied, and the hidden `inspected_retired` count records it. We chose this over refusing the plan because the system could not have avoided it and a refusal would need a fallback that has the same blind spot. A test checks, every day of a run, that the ledger agrees with the hidden state on every hull it knows except for those two known lags: a retired hull that still looks live for up to 2 days, and a newcomer not yet linked to its current MMSI on its entry day because its few pre-entry messages all lacked an IMO. The simulator refuses any other plan that breaks the rules, because the fallback is the system's job. **Proposed**, issue #12.

**D13 · 12 Dec 2026 · One validator path for every plan, in `shifting_hulls.plan_validator`.**
`decide_plan` checks size, unknown identifiers, caught, silent and cooldown hulls, and duplicates, and falls back to the scorer's top-K over eligible hulls. `run_day.py` sends the churn rule's plan through it today, and the agent's `submit_inspection_plan` is meant to call the same function, which is what the plan's Week 4 stub agent needs ("on the same validator path as the real agent"). Plan items may be an IMO or an MMSI. An MMSI is linked to a hull only through stored AIS rows that carry both, so two identities of one hull are caught as a duplicate without any hidden data. **Proposed**, issue #12.

**D14 · 12 Dec 2026 · Rejected plans and fallbacks are rows in `plans`, not a separate table.**
`plans` gains `status` (`accepted`, `rejected`, `fallback`, `short`, enforced by a CHECK constraint) and a JSON `detail` with the rejected items and the reasons, or the plan a fallback replaces. The executed plan for a day and the fallback rate can then be read from one table, which is what both the intent-to-treat and the valid-plans-only results in plan Section 2.2 need. A fallback that cannot reach K, because fewer eligible hulls are known, is stored as `short` and `ShortPlanError` is raised: the simulator only inspects exactly K, so that day has no executed plan. Plan ids are derived from the day and method; rerunning a day that would store the same plan is a no-op, and one whose plan differs raises `PlanConflict`, so a day never ends up with two executed plans. The columns and constraint are added with idempotent `ALTER TABLE` statements, so an existing database picks them up (tested by applying the file twice over main's tables). **Proposed**, issue #12.

**D15 · 13 Dec 2026 · Newcomers carry the base rate, and the n-th newcomer of a seed is the same hull for every method.**
With replacement alone every mid-run newcomer is shadow, and a label-blind "inspect hulls not seen before" picker scored P = 8.47, 8.10, 8.93, 9.87 and 9.17 on seeds 1001 to 1005 against about 1.1 for random. Matched clean turnover (`clean_turnover: matched`, the default) retires (N - S) / S clean hulls per catch, with the fraction carried so the ratio is exact, and admits as many new clean hulls alongside the shadow replacements; every hull also sends its current MMSI during the day before it enters. Newcomers enter in a seeded random order and every published batch is sorted by timestamp and MMSI, so stream order cannot show the label either (it did: shadow replacements were scheduled, and published, first). The same picker now scores 1.00, 0.97, 1.00, 1.03 and 1.00, and newcomers are 5% shadow. Retirees are drawn from a stream keyed on the seed and the day, so methods with the same catch counts so far retire the same hulls; with different counts they cannot be paired. Shadow replacements and clean newcomers are drawn from the seed and their own index, not from the caught hull or the day, so they are paired across methods (spec 6.1). This changes the spec's "a clean hull is never removed", so it is written into spec 1.2 as a marked change and needs explicit team approval. `clean_turnover: none` keeps the old rule for sensitivity runs. **Proposed**, issue #12.

**D16 · 13 Dec 2026 · Inspection settings are five flat config keys.**
`inspection_budget`, `caught_shadow_action`, `replacement_delay_days`, `clean_cooldown_days` and `clean_turnover` sit in their own block at the end of `SimulatorConfig` and `config/simulator.yaml`, flat like every other key, rather than under the nested `inspection:` block of the sketch in spec 3.3 (which allows the names to change). `replacement_warm_start`, `shadow_cooldown_days` and `invalid_plan_fallback` from that sketch are not keys, because the spec allows exactly one value for each. Values the spec does not define, such as any other `caught_shadow_action` or `clean_turnover`, are rejected on load. **Proposed**, issue #12.

**D17 · 12 Dec 2026 · How the random-baseline check is run and what tolerance it uses.**
The test runs the random picker on the real simulator through the validator, on the 5 development seeds with 10 picker streams each (50 runs of 30 days), and compares with `check_simulator_design.py`'s 200 runs of a bare model of the same rules. One run's mean has an SD of about 0.15 to 0.21, so the difference has a standard error near 0.028 and the test allows 0.09 (about 3 SE). The model and the test target are 1.09 at a 7-day cooldown with matched turnover (measured 1.073), 1.12 without it (measured 1.126) and 1.30 at 30 days (measured 1.290). Evaluation seeds are not used, since they are kept for reported results. **Proposed**, issue #12.

---

## Open questions not yet decided

- **Owner and cover per area.** The plan's risk table requires an owner and a cover for each of the three areas, recorded in the issue tracker. Not yet assigned.
- **Which candidate LLM.** Week 2's done-when includes "LLM chosen". The stand-ins prove the harness works; the 14B candidates have not been reachable yet.
- **Whether gap lengths need their own model.** Depends on what E2's gap distribution shows once it is recorded, and on whether adaptation needs multi-hour dark periods.
