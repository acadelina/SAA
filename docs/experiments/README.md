# Experiments

One place for what we ran, what it was meant to answer, and what it showed. The numbers themselves live in [the evidence log](../evidence_log.md); this file records the experiment that produced them, so a number can always be traced back to a run.

## Rules

1. **An experiment gets an ID before it runs.** E1, E2, E3 and so on, in registration order. Issues and PRs refer to the ID.
2. **Anything testing a hypothesis is pre-registered.** Write the question, what counts as a pass or a failure, and what you will not do (which thresholds you will not move) before running it. The design goes in the PR or in a design document, not in the results file afterwards.
3. **Record what makes the run reproducible:** the commit hash, the config file, the seeds, and the exact command. Without the commit hash, a result cannot be reproduced six weeks later.
4. **Results are recorded once.** If you rerun with a changed design, that is a new ID. Never edit a registered result to match a later run; add a new row and say what changed.
5. **Null and negative results are recorded the same way as positive ones.** E1 exists because its answer was partly no, and that is the point of running it.
6. **Raw inputs stay out of the repository** (see the "Never commit" section of [the team workflow](../team_workflow.md)). Commit the script that reads the data and the numbers it printed.

## Registry

| ID | Question | Design | Code | Status | Outcome |
|---|---|---|---|---|---|
| **E1** | Is identity churn predictive of a listing *before* the listing, or only a trace of it afterwards? | [Time split design](../backtest/time_split_design.md), fixed cutoff, pre-registered falsifier | `scripts/backtest/` | **Done** (PR #3) | Retrospective AUC 0.90 for the churn count and 0.84 for the rate; pre-cutoff 0.56 to 0.62 within tankers. The pilot's 0.84 is retrospection, not foresight. The falsifier fired. Recorded in the [evidence log](../evidence_log.md) |
| **E2** | What are the real missing-field, no-fix, gap and jump rates in Danish AIS? | Definitions fixed in the script docstring | `scripts/analysis/measure_danish_ais_noise.py` | **In review** (PR #7) | 17,350,107 messages, 3,304 vessels. Vessel-only missing rates 20.7%, 8.7%, 83.6%, 37.1%. No-fix 0.63%, gaps 0.039%, jumps 0.117% |
| **E3** | Do the cooldown, churn and power numbers in the spec actually hold? | Three arithmetic checks with seeded simulation | `scripts/analysis/check_simulator_design.py` | **Done** | Cooldown lifts the random baseline to 1.12 per day (1.43 at 30 days); a published within-run churn count is near zero, so the feature must be historical; the old +2 rule passed a true +2 about 3% of the time |
| **E4** | Does the configured LLM answer, and can it emit a well-formed inspection plan through tool calls? | Two-step tool exchange validated against a fixed shortlist | `scripts/llm/check_vllm.py`, `scripts/llm/test_tool_calling.py` | **In review** (PRs #6, #8) | The harness works against any OpenAI-compatible endpoint. A pass is not evidence about the real 14B candidates, which are not reachable yet |
| **E5** | Are the random and churn-rule baselines in a sensible range on the calibrated simulator? | 10 development seeds, 30 days, per the spec's acceptance check | `scripts/analysis/measure_random_baseline.py` for the random half (E7); the churn-rule half not written | **Planned** (after calibration) | Blocks any agent comparison: a baseline that catches nearly all or nearly none says nothing about the agent |
| **E7** | Does the random picker on the real simulator reproduce the spec's random baseline? | 5 development seeds x 10 picker streams, 30 days, through the plan validator with eligibility from outcomes and AIS only; pass if within 0.09 (about 3 SE) of `check_simulator_design.py`'s 200 runs, fixed in `tests/test_closed_loop.py` before the comparison | `scripts/analysis/measure_random_baseline.py` | **Done** (issue #12) | With matched clean turnover (default, proposed): 1.073 per day (SD 0.153 per run) against the model's 1.09, 1.290 against 1.30 at a 30-day cooldown. Without turnover: 1.126 against 1.12, 1.447 against 1.43. Shadow pool exactly 50 and fleet 1000 at the start of every day. A label-blind "newcomers first" picker scores P = 1.00 on average (8.1 to 9.9 before turnover). Recorded in the [evidence log](../evidence_log.md). This is the random half of E5 on the uncalibrated simulator; E5 stays planned for the calibrated one |
| **E8** | Does the compliance stream carry label information only through the two channels, and as much as the strength says? | 5 development seeds x 30 days, random picker, s in {0, 0.25, 0.5, 1}; per group: events per hull-day, share of identity changes with a matching event, share of remarks naming a real prior MMSI. Pass: the two groups agree at s = 0 (the spec 4.2 check, also unit-tested), and every shadow change is matched at s = 1. Script from commit `edcc65f`, re-run on the simulator with matched clean turnover (#12's final tip), default `config/simulator.yaml`, `python -I scripts/analysis/measure_compliance_stream.py`. Label-blind leak probes in `tests/test_compliance_leak.py` | `scripts/analysis/measure_compliance_stream.py` | **Done** (issue #13) | At s = 0: 0.049 against 0.050 events per hull-day, 2.4% against 1.8% matched changes, no remark names a real identity; probes on event timing, counts and newcomer status score the random baseline. At s = 1: every shadow change matched, 0.958 of shadow hulls with a checkable hint, and 0.098 events per hull-day for shadow hulls because coupled events are extra (D19). Recorded in the [evidence log](../evidence_log.md) |
| **E6** | Does the agent beat the scorer? | Pre-registered in plan Section 6: 10 seeds x 30 days, one-sided 95% bound above zero at full signal | not written | **Planned** (Week 6) | The main result. Cannot start before E5 passes |

## Where the pieces live

- **Design and pre-registration:** `docs/backtest/` for E1, the PR description for the rest, `docs/specs/simulation_rules.md` for anything the simulator depends on.
- **Code:** everything runnable is under `scripts/`.
- **Numbers:** `docs/evidence_log.md`, one row per claim, with source and caveat.
- **Decisions taken because of a result:** `docs/decisions.md`.
