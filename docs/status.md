# Project status

Updated weekly, newest entry first in the log at the bottom. The table is the one-glance view; the log is the record of what changed and why. Last updated **17 December 2026**.

## Where we are against the plan

| Week | Dates | Done when | State |
|---|---|---|---|
| 1 | 16-22 Nov | Base services start and the LLM answers | **Met, with a caveat.** Compose, schemas and the consumer work. The LLM check passes against the local stand-ins, but it also passed when the model returned nothing (see PR #6 review); no 14B candidate has been reachable yet |
| 2 | 23-29 Nov | Simulated AIS reaches the database; one simulated day produces a plan row end to end; LLM chosen | **Two of three.** The first two are merged (PRs #4, #5 on 17 Dec). "LLM chosen" is not met: the harness exists (PR #8) and qwen3-8b passes it as a local stand-in, but no candidate is chosen |
| 3 | 30 Nov-6 Dec | First full simulated day with a rule-based plan on the real feature service and scorer; baselines in a sensible range | **Met on branches, not yet merged (17 Dec).** Compliance and result streams, the feature service and the scorer exist (see the 17 Dec log). The churn baseline (3.6 a day) sits far below the pilot's 12.5; E5 has to settle that |
| 4 | 7-13 Dec | Daily cycle end to end with the stub agent on 10 seeds | **In review.** The closed three-stream loop runs with the churn rule, random picker and scorer, and on `feature/agent-tools-mcp` (issue #22) with the stub agent through the MCP tool server; the 10-seed run is not done yet |

The plan's own risk table lists "component finishes late" as the main schedule risk. That has now happened once: week 3 carries into week 4. The mitigation it prescribes is still available, because weeks 6 and 7 hold only experiments and bug fixes, but the buffer is being spent now rather than in December.

## Open pull requests

| PR | What | State |
|---|---|---|
| #6 | vLLM setup and free local stand-ins | Review points answered on the branch (17 Dec); ready for re-review |
| #7 | Danish AIS noise measurement and recalibration | Review points answered, re-measured on the real day file; merge after #6 |
| #8 | Tool-calling smoke test | Review points answered; tested against qwen3-8b; merge after #7 |
| #21 | Instructor feedback on Milestone 2 | Answered by `docs/align-evaluation-criteria`; the PR itself stays with the instructor |

New branches for #12 to #16 are listed in the 17 Dec log entry below, each with its base and merge order.

## Open issues

| Issue | What | State |
|---|---|---|
| #10, #11 | Warm start, day boundary | Done in #19 and #20 (merged into #4 and #5); close |
| #12 | Catches, removal and the 7-day cooldown | `feature/catches-cooldown` |
| #13 | Compliance and inspection-result streams | `feature/compliance-results-streams`, after #12 |
| #14 | Calibrate gaps and jumps from Danish AIS | `feature/ais-gap-model`, after #7 |
| #15 | Feature service and scorer on selective labels | `feature/feature-service-scorer`, after #13 |
| #16 | Resolve the 12.5 against 0.84 discrepancy | `docs/churn-auc-discrepancy` |

## Merge order

1. #6, then #7, then #8 and `feature/ais-gap-model` (both on #7).
2. `feature/catches-cooldown`, then `feature/compliance-results-streams`, then `feature/feature-service-scorer`.
3. `docs/churn-auc-discrepancy`, then `docs/align-evaluation-criteria`.

The two simulator stacks both edit `config/simulator.yaml` and `docs/decisions.md`; whichever merges second resolves a small conflict (keep the measured missing-field rates from #7 and both decision blocks).

## Log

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
