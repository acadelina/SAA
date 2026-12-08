# Project status

Updated weekly, newest entry first in the log at the bottom. The table is the one-glance view; the log is the record of what changed and why. Last updated **7 December 2026**, the start of week 4.

## Where we are against the plan

| Week | Dates | Done when | State |
|---|---|---|---|
| 1 | 16-22 Nov | Base services start and the LLM answers | **Met, with a caveat.** Compose, schemas and the consumer work. The LLM check passes against the local stand-ins, but it also passed when the model returned nothing (see PR #6 review); no 14B candidate has been reachable yet |
| 2 | 23-29 Nov | Simulated AIS reaches the database; one simulated day produces a plan row end to end; LLM chosen | **Two of three.** The first two work on open branches (PRs #4, #5). "LLM chosen" is not met: the harness exists (PR #8), the choice does not |
| 3 | 30 Nov-6 Dec | First full simulated day with a rule-based plan on the real feature service and scorer; baselines in a sensible range | **Not met.** The compliance stream, feature service, replay ETL, scorer and model store are not started. `baselines.py` is a stand-in reading one raw count from `clean_ais` |
| 4 | 7-13 Dec | Daily cycle end to end with the stub agent on 10 seeds | Not started. Begins tomorrow with week 3 unbuilt |

The plan's own risk table lists "component finishes late" as the main schedule risk. That has now happened once: week 3 carries into week 4. The mitigation it prescribes is still available, because weeks 6 and 7 hold only experiments and bug fixes, but the buffer is being spent now rather than in December.

## Open pull requests

| PR | What | State |
|---|---|---|
| #1 | Instructor feedback on the RFC | One line, "Nothing to comment". Open 19 days, needs only a merge |
| #4 | Simulator v1: fleet and AIS stream | Reviewed. One blocking finding: the fleet has no identity history, so the churn baseline cannot rank on day 0 (issue #10) |
| #5 | Thin vertical slice: AIS to a logged plan | Reviewed. One defect: one day of look-ahead in the daily loop (issue #11) |
| #6 | vLLM setup and free local stand-ins | Reviewed. The smoke check reports PASS on an empty answer; the stand-in server's port and model disagree with its own docs |
| #7 | Danish AIS noise measurement and recalibration | Reviewed. The strongest commit in the stack. Undocumented six-hour cap in the gap count; the spec and the plan still carry the old rates |
| #8 | Tool-calling smoke test | Reviewed. Sound; small hardening suggested |
| #17 | CI: lint, unit tests and integration tests | Green on all four checks. Needs a merge, and branch protection afterwards |
| #18 | Experiment registry, decision log and status page | Open. Documentation only |
| #19 | Warm start: every hull gets an identity history at day 0 | Open, based on `feature/simulator-v1`. Day-0 churn scores go from 1 distinct value to 13; churn AUC on history alone 0.851 against the pilot's 0.84 |
| #20 | Rank a plan only on data before the day it plans | Open, based on `feature/thin-vertical-slice`. Removes the day of look-ahead |

## Open issues

| Issue | What | Blocked by |
|---|---|---|
| #9 | Add CI | PR #17, awaiting merge |
| #10 | Warm-start the fleet with identity history | PR #19, awaiting review |
| #11 | Fix the day boundary in the daily loop | PR #20, awaiting review |
| #12 | Catches, removal and the 7-day cooldown | #10 |
| #13 | Compliance and inspection-result streams | #12 |
| #14 | Calibrate gaps and jumps from Danish AIS | Partly done in PR #7 |
| #15 | Feature service and scorer on selective labels | #10, #12, #13 |
| #16 | Resolve the 12.5 against 0.84 discrepancy | Nothing, documentation only |

## What this means for week 4

The stack cannot merge as it stands, and every week 3 and week 4 component sits on top of it. In order:

1. **Merge #17 and #1 today.** Neither needs a decision, and #17 makes every later PR checkable.
2. **Land #10 and #11 inside PRs #4 and #5.** These are the two things standing between a reviewed stack and a mergeable one.
3. **Then week 3's components** (issues #13, #15) become the critical path, followed by #12 for the baselines that unblock any agent comparison.
4. **Owners.** The plan requires an owner and a cover per area, recorded in the tracker. Still unassigned, and now the largest unmitigated risk on the list.

## Log

**7 Dec 2026.** Start of week 4. The two blockers from the review are implemented and waiting: #19 gives every hull an identity history at day 0 (measured: 13 distinct churn scores on day 0 instead of 1, and a churn AUC of 0.851 against the pilot's 0.84), and #20 removes the day of look-ahead in the daily loop. Both are cut from the branches they belong to, so they merge into #4 and #5 rather than into `main`. Week 3's components remain unstarted and are now the critical path.

**6 Dec 2026.** End of week 3. All seven open PRs reviewed for the first time (reviews posted on #4 to #8). Two blocking findings and a set of smaller ones, now tracked as issues #10 to #16. CI written and green (PR #17). The tracking layer added: this file, [the experiment registry](experiments/README.md) and [the decision log](decisions.md). Week 3's components are unstarted, so week 3's done-when is not met and the schedule has slipped by roughly one week.
