# Decision log

Short records of decisions that shaped the system, so that six weeks from now the reason is not lost and nobody reopens a settled question by accident. A decision is **accepted** when the code or the plan reflects it, **proposed** while it is under review, and **open** when we have not decided yet.

Plan-level changes (timeline, scope, thresholds) are recorded in the plan's own change log, Section 8 of [the plan](Milestone_2_Architecture_and_Plan.md). This file covers the technical decisions behind that.

---

**D1 · 17 Nov 2026 · One-sided success rule against zero, with a pre-registered smallest effect of +1.**
The earlier rule required the lower 95% bound of the paired gain to reach +2. With 10 seeds and a true gain of exactly +2, that rule passes about 3% of the time, so it would reject a real effect. The pass condition is now "the lower bound is above zero", with +1 as the pre-registered smallest effect of interest and +2 reported as a point estimate. Accepted, in plan Section 6. Evidence: `scripts/analysis/check_simulator_design.py`.

**D2 · 17 Nov 2026 · The scorer is the single comparator, not the churn rule or the random picker.**
The churn rule is a signal test, not a competitor: it becomes a reference row. The random picker stays as the floor. Accepted, in plan Section 6.

**D3 · 17 Nov 2026 · A 7-day clean cooldown rather than 30 days.**
The cooldown removes inspected clean hulls from the eligible set, which raises the shadow share among eligible hulls. At 30 days the random baseline moves from 1.12 to 1.43 catches per day, which is a large shift in the quantity being measured. Seven days keeps the effect small while still reflecting a real re-inspection block. Accepted, in [the simulator rules](specs/simulation_rules.md).

**D4 · 2 Dec 2026 · The pilot's 0.84 AUC is recorded as retrospective.**
The churn figures were measured on data that includes churn which follows a listing, so they cannot support a claim about what the ranking would do ahead of time. The plan now carries the prospective number (0.56 to 0.62 within tankers) next to the pilot figure. Accepted, in plan Section 1 and the evidence log. Basis: E1.

**D5 · 6 Dec 2026 · The backtest uses only the Python standard library.**
No NumPy, pandas or scikit-learn for the AUC, the bootstrap or the logistic regression. The point is that anyone can rerun a result with a stock Python, including on a machine where installing the ML stack fails. The AUC implementation was checked against scikit-learn on the same data (0.8973 against 0.897). Cost: the bootstrap is slower than it would be in NumPy, which is acceptable at 2000 resamples. Accepted, in `scripts/backtest/`.

**D6 · 6 Dec 2026 · The simulator emits 20 AIS messages per hull per day, not the real reporting rate.**
Real Class A vessels report every few seconds, about 5,300 messages per vessel per day on average (median about 1,300) in the measured Danish file. Matching that for 1,000 hulls over 30 days means tens of millions of messages per run, which the project's hardware cannot carry. Twenty per day is a documented compromise: a coarse "how many usable fixes did we get today" count. Consequence: a per-message skip cannot produce multi-hour gaps, so gap behaviour has to be modelled separately if it turns out to matter. Accepted, in the simulator config docstring (PR #7).

**D7 · 6 Dec 2026 · The simulator's day boundary: a plan for day d is ranked from the state at the end of day d-1.**
The current daily script takes `before` as the end of day d while labelling the plan as day d, which gives the ranker one day of look-ahead. The spec's replacement rule already implies the end-of-previous-day convention. **Proposed**, issue #11.

**D8 · 6 Dec 2026 · The fleet needs a warm start before any baseline result means anything.**
Every hull currently begins with one MMSI, so the churn rule degenerates to IMO order for the first days of a run and the pilot's 12.5 catches cannot be reproduced by construction. Warm-starting also gives the replacement rule the same sampler it needs. **Proposed**, issue #10.

**D9 · 6 Dec 2026 · `ais_off_prob` is fitted to the no-position-fix rate, not the AIS gap rate.**
A no-fix reading is a per-message event, the same shape as a scheduled slot producing nothing, so the mapping is direct. The measured gap rate assumes vessels report every few seconds and does not transfer to 20 slots per day. Accepted, with the reasoning written into the config, in PR #7.

**D10 · 6 Dec 2026 · CI runs the make targets the README gives a developer.**
`make install`, `make lint`, `make test` and `make test-integration`, rather than a parallel set of CI-only commands. A green check then means the documented path works on a clean machine. **Proposed**, PR #17.

**D11 · 8 Dec 2026 · One statement of the evaluation rule, including its critical value, with +2 labelled as a stretch target.**
The plan stated the comparator and the target in different ways in different places: Section 1 and the Section 6 success criterion used the scorer and "lower bound above zero", while the Section 6 baselines table said "best baseline +2 or more". Every place now uses the success criterion's terms: the scorer is the primary comparator, the metric is P (catches per 20 inspections over 30 days) as a paired difference on 10 seeds, and the pass rule is the lower end of the two-sided 95% paired t-interval (a one-sided 97.5% bound) above zero at s = 1.00. +2 is called a **stretch target** everywhere and is never a pass condition. This changes no rule from D1 or D2, only how they are stated. On the critical value: the pass rule used to be called a one-sided 95% interval, but the paired-analysis formula (plan Section 6, simulator rules 6.2) and `scripts/analysis/check_simulator_design.py` use t(0.975, 9) = 2.262, which is the lower end of the two-sided 95% paired t-interval. A true one-sided 95% bound, t(0.95, 9) = 1.833, was considered and not adopted. Every computed figure uses 2.262 (the 0.026 and 0.30 pass rates, the 80% and 30% leak detection rates and the G(0) audit rule), and switching would change them: at a paired SD of 1.0, a +1 leak would be caught about 90% of the time instead of 80%, and a +0.5 leak about 43% instead of 30%. So the value stays and the label changes, also in E6 of the experiments registry. **Proposed**, in plan Sections 1, 4, 6 and 7 and the simulator rules Section 6.3, until the PR is merged. Basis: instructor's Milestone 2 feedback.

**D24 · 12 Dec 2026 · AIS gaps are their own process per hull-day, in continuous time.**
A per-message skip at 20 messages per hull-day (D6) cannot produce the measured silences of half an hour to twenty hours. Each hull-day instead draws a number of gaps (negative binomial, mean 2.144, dispersion 0.218, because 60% of measured hull-days have none and a few have over 30) and a length for each from the measured distribution, as quantile knots, so the measured 50th, 90th and 99th percentiles are reproduced by construction. A scheduled message inside a gap is not sent; the hull keeps moving. The process ignores the cadence on purpose: every measured gap over 15 minutes is drawn, and the cadence only decides which of them a reader can see. At 20 messages per hull-day about 43% of gaps hide at least one message; the rest fall between two messages, as a 30-minute outage would. `ais_off_prob` stays as a residual per-message loss at the measured no-fix rate (D9), not as the gap model. Shadow and clean hulls share the measured values: the spec gives no group a different baseline gap rate. **Proposed**, issue #14.

**D25 · 12 Dec 2026 · Simplifications in the gap model are accepted, not corrected.**
Hull-days are independent, the gap count is independent of the gap lengths, and gaps stay inside their day, as the measured ones do. A gap that no longer fits in what is left of the day is dropped, which removes about 5% of drawn gaps, all on very gappy hull-days, and leaves the simulated mean count about 6% and the 90th and 99th length percentiles about 4% below the measured ones. Correcting that would mean fitting the count and lengths jointly, for an effect inside the tolerance of a one-day measurement. The adaptation rule (simulation_rules.md 3.1) multiplies an adapted hull's daily probability of an AIS-off gap; in this model that is the probability of at least one gap on a hull-day, so `draw_gap_windows(gap_day_multiplier=...)` scales exactly that, capped at 1, and keeps the measured count and lengths on a day that has gaps. Scaling the mean count instead would not follow the rule: with dispersion 0.218, doubling the mean raises the share of days with a gap only from 40.5% to 48.3%. The spec's parameter is named `ais_off_prob_multiplier` because it was written when `ais_off_prob` was the only way a hull went silent. Here `ais_off_prob` is the per-report no-fix loss, not a gap, so the multiplier applies to the gap process and leaves `ais_off_prob` as measured. Adaptation itself is not implemented yet. **Proposed**, issue #14.

**D26 · 12 Dec 2026 · A position jump is a displaced report over 1 km, not a random point on the globe.**
Most of the 11,418 measured jumps are GPS scatter of tens of metres over one or two seconds, which is invisible at the simulated cadence. Only jumps over 1 km are modelled: 263 displaced-position events per 9.32 million transitions (2.82e-5 per report, a jump and its immediate return counted once), each moving one report a distance drawn from the 276 measured jumps over 1 km, in a random direction. The old `position_jump_prob` of 0.00123 counted the scatter and placed the report anywhere. **Proposed**, issue #14.

---

## Open questions not yet decided

- **Owner and cover per area.** The plan's risk table requires an owner and a cover for each of the three areas, recorded in the issue tracker. Not yet assigned.
- **Which candidate LLM.** Week 2's done-when includes "LLM chosen". The stand-ins prove the harness works; the 14B candidates have not been reachable yet.
- **Which reference the warm-start check uses.** The simulator rules (Section 5) check the warm start by comparing the simulator's day-0 churn count AUC (0.851 on seed 2001) with the pilot's 0.84. The time split backtest reproduces 0.84 with the per-year rate; the full-history count scores 0.90. So the check compares a count with a rate. The simulator owner should decide whether to compare the day-0 rate with 0.84, the day-0 count with about 0.90, or drop the check. Keep in mind that the backtest warns against planting a stronger churn signal than the prospective 0.56 to 0.62. Nothing has been re-tuned because of this.
