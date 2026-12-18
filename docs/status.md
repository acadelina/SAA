# Project status

Updated weekly, newest entry first in the log at the bottom. The table is the one-glance view; the log is the record of what changed and why. Last updated **18 December 2026**.

## Where we are against the plan

| Week | Dates | Done when | State |
|---|---|---|---|
| 1 | 16-22 Nov | Base services start and the LLM answers | **Met, with a caveat.** Compose, schemas and the consumer work. The LLM check passes against the local stand-ins; it once also passed on an empty answer, fixed since (PR #6). `qwen/qwen3-8b` passes `check_vllm` and is the interim development model; no 14B candidate has been reachable yet |
| 2 | 23-29 Nov | Simulated AIS reaches the database; one simulated day produces a plan row end to end; LLM chosen | **Two of three.** The first two are merged (PRs #4, #5). "LLM chosen" is still not met: `qwen/qwen3-8b` (LM Studio, reasoning on, 32k context) is the interim development model (D32); the 14B candidates are untested |
| 3 | 30 Nov-6 Dec | First full simulated day with a rule-based plan on the real feature service and scorer; baselines in a sensible range | **Met.** PRs #4 to #8 and the work of issues #12 to #16 merged on 17 Dec. Baselines re-measured on main (E17): random 1.01, churn rule 3.57, scorer 10.47. Whether the churn rule's 3.57 against the pilot's 12.5 is a sensible range is still open (E5) |
| 4 | 7-13 Dec | Daily cycle end to end with the stub agent on 10 seeds | **Met on branches in review.** The stub agent plans through the MCP tool server (PR #26); E14 runs it on all 10 evaluation seeds and it equals the scorer on every seed. Hull adaptation is in PR #28 (E16) |
| 5 | 14-20 Dec | Real agent, FastAPI and dashboard. Done when the real agent produces plans on development seeds and the first 30-day run completes; prompts frozen by 18 Dec | **Partly met.** The LLM agent and resolver are in review (PR #27, E13). The first 30-day agent run is done on development seed 1005 (E15: agent 11.73 against scorer 11.30, one seed, no claim; 1 fallback in 30 days; about 58 s a day). The prompts `agent-v1` and `resolver-v1` are versioned but not formally frozen. FastAPI and the dashboard are not started; the resolver check on real Danish AIS is not done |
| 6 | 21-27 Dec | Main experiment and scenarios; all runs finished by 24 Dec | **Not started.** The main experiment E6 is next: `run_experiment.py --methods agent,scorer --seeds 2001-2010 --strengths 0,0.25,0.5,1 --model models/scorer-dev.txt --out results/e6`, then `analyze_experiment.py results/e6 --treatment agent --comparator scorer`. Drift is built (PR #28); the load, late-data, model-server-down and prompt-injection scenarios are not (#30) |
| 7 | 28-31 Dec | Analysis on 28 Dec; final milestone 31 Dec | **Not started.** The analysis script exists (`analyze_experiment.py`, D34) |

The plan's risk table lists "component finishes late" as the main schedule risk. It has happened: the schedule runs about a week behind, and week 5's FastAPI and dashboard have not started. Weeks 6 and 7 hold only experiments and bug fixes, so the buffer (29 and 30 Dec) is what is left.

## Open pull requests

| PR | Branch | Base | Closes | State |
|---|---|---|---|---|
| #26 | `feature/agent-tools-mcp` | main | #22 | In review |
| #27 | `feature/llm-agent-resolver` | `feature/agent-tools-mcp` | #23 | In review |
| #28 | `feature/hull-adaptation` | main | #24 | In review |
| #29 | `feature/experiment-harness` | `feature/llm-agent-resolver` | #25 | In review |
| #21 | Instructor feedback on Milestone 2 | - | - | Answered by `docs/align-evaluation-criteria` (merged); the PR itself stays with the instructor |

## Open issues

| Issue | What | Milestone |
|---|---|---|
| #22 to #25 | The four PRs above | Closed by their PRs |
| #30 | Scenario settings and runs: load, late data, model server down, prompt injection | Week 6 |
| #31 | Choose the LLM, freeze the prompts, check the resolver on real AIS | Week 5 |
| #32 | Run the main experiment E6 and the drift comparison, and write up the results | Week 6 |
| #33 | FastAPI and dashboard | Week 6 |
| #34 | Orchestration and model store: Prefect, `models` table, run ids | Week 6 |
| #35 | Plan update: timeline, scope changes, decision sign-off, owners | Week 5 |

## Merge order

1. #26, then #27, then #29 (a stack: each PR is based on the one before; after a merge, retarget the next one to `main`).
2. #28 is independent of that stack.

Whichever of #28 and #29 merges second resolves small conflicts in the experiment registry, the evidence log and the decision log (keep both sides' rows and decisions).

## Log

**18 Dec 2026.** On branches in review: the MCP tool server with the stub agent (PR #26), the LLM agent and the LLM resolver (PR #27), hull adaptation (PR #28), and the experiment runner and analysis script (PR #29). Headline numbers, all on 2 AIS messages per hull-day:

- E13, resolver on 30 labelled pairs of development seed 1001: F1 0.839 (LLM) against 0.811 (track matching), ECE 0.145 against 0.113; overconfident, and the names decide most pairs on this simulator.
- E14, stub agent minus scorer on the 10 evaluation seeds at s = 0.5: G = 0 on every seed, both P 10.51. The harness check passes.
- E15, the first 30-day agent run, development seed 1005, s = 1: agent 11.73, scorer 11.30, one seed, so no claim; 1 fallback in 30 days; median 58 s a day.
- E16, hull adaptation on the 5 development seeds: churn rule 3.57 off, 2.88 on; random 1.01 off, 1.06 on.
- E17, the scorer rerun after the AIS gap model: random 1.01, churn rule 3.57, scorer 10.47; frozen scorer for the evaluation seeds `2b3d00efb8a4`.

Decisions D30 to D35 are proposed (tool server boundary, tool log and stub agent, LLM agent loop, resolver, experiment harness, hull adaptation). Disclosure (D32): the first agent smoke run used evaluation seed 2001, days 0 to 2, and shaped `agent-v1`'s wording and the `eligible_only` argument; whether seed 2001 stays in E6 is a team decision.

Open before E6: 77% of replacements are caught on the day they enter (Kaplan-Meier median 0 days, E14). This is a real simulator property: a newcomer's warm-start history, MMSI churn included, is published before its first decision. The team should decide whether that is intended. Also, the registered results before E16 predate hull adaptation, which PR #28 turns on by default: E14, E15 and E17 ran without it, and `models/scorer-dev.txt` was trained without it. Whether E14 and E17 are rerun with adaptation on before E6 is a team decision. Both questions are in #32.

**17 Dec 2026.** Merged into `main`: #1, #17, #18, #19 into #4, and #20 into #5. Issues #10 and #11 are done (their fixes landed inside #4 and #5) and can be closed. The remaining work went into branches ready for review, one per change:

| Branch | Base | Closes / answers | What |
|---|---|---|---|
| `feature/local-llm-setup` | main | PR #6 review | Smoke check fails on an empty, truncated or wrong-model answer; serve_local defaults agree with the docs; model loads at startup |
| `analysis/danish-ais-calibration` | #6 | PR #7 review | Gaps counted without the six-hour cap, gap-length quantiles, real-data re-measurement on 2025-02-26, fixture test, stale figures corrected |
| `feature/tool-calling-check` | #7 | PR #8 review | Timeout, argument validation, token cap, distinct-hull check, an unnamed-tool mode; qwen3-8b passes both modes with reasoning on and fails the unnamed mode with reasoning off |
| `feature/ais-gap-model` | #7 | #14 | Gap count and length process fitted to Danish AIS; simulated p50/p90/p99 within 5-10% of measured |
| `feature/catches-cooldown` | main | #12 | Catches, replacement, cooldown, plan validator; matched clean turnover (spec 1.2 change, **Proposed**) removes a newcomer leak worth about 9 catches a day to a label-blind picker |
| `feature/compliance-results-streams` | #12 | #13 | Compliance and inspection-result streams, three-stream daily loop; compliance counts kept at the base rate so only timing carries the spec 4.2 coupling |
| `feature/feature-service-scorer` | #13 | #15 | Feature service (SQL and in-process) and a LightGBM scorer on the system's own labels, AIS features only (D27) |
| `docs/churn-auc-discrepancy` | main | #16 | Explains the 12.5 against 0.84 figures as retrospective full-history numbers |
| `docs/align-evaluation-criteria` | #16 | Milestone 2 feedback (PR #21) | One statement of comparator, metric and pass rule; stretch target labelled separately |

Measured on the development seeds (E12, in process, 2 AIS messages per hull-day): random 1.08 catches a day, churn rule 3.60 (AUC 0.829), scorer 10.87 (AUC 0.968) at both s = 0 and s = 0.5. About 6 of the scorer's catches come from ship type, because the simulated shadow cohort is 97% tankers. The churn rule's 3.6 is far below the pilot's 12.5; calibrating that is E5's job.

Decisions waiting for the team: the spec 1.2 change (matched clean turnover, D15), the 3-day AIS liveness window (D12), the scorer using AIS features only (D27), and the open s = 0 gap of 0.53 between the scorer with and without agent-only features (E12). Still open: owners per area, and the LLM agent itself.

**7 Dec 2026.** Start of week 4. The two blockers from the review are implemented and waiting: #19 gives every hull an identity history at day 0 (measured: 13 distinct churn scores on day 0 instead of 1, and a churn AUC of 0.851 against the pilot's 0.84), and #20 removes the day of look-ahead in the daily loop. Both are cut from the branches they belong to, so they merge into #4 and #5 rather than into `main`. Week 3's components remain unstarted and are now the critical path.

**6 Dec 2026.** End of week 3. All seven open PRs reviewed for the first time (reviews posted on #4 to #8). Two blocking findings and a set of smaller ones, now tracked as issues #10 to #16. CI written and green (PR #17). The tracking layer added: this file, [the experiment registry](experiments/README.md) and [the decision log](decisions.md). Week 3's components are unstarted, so week 3's done-when is not met and the schedule has slipped by roughly one week.
