# Evidence log

Every number the Milestone 2 plan relies on, with where it came from and what limits it. Sources are the pilot script, an external source, or "team count, unverified", meaning a figure reported by the team that has not been independently re-checked.

| Claim | Value | Source | Measured how | Caveat |
|---|---|---|---|---|
| Pilot group size, shadow-tagged hulls | 149 hulls | Pilot script | Global Fishing Watch identities joined to OpenSanctions *shadow fleet* labels | Labels are today's list; the group is not a random fleet sample |
| Pilot group size, comparison hulls | 149 hulls | Pilot script | Hulls tagged *detained* only, matched by IMO | Detained hulls are not a random fleet sample |
| New MMSIs per vessel-year, shadow group | 0.65 | Pilot script | MMSI changes in the GFW history divided by vessel-years | Measured today, after designation |
| New MMSIs per vessel-year, comparison group | 0.18 | Pilot script | Same method as the shadow group | Measured today, after designation |
| Churn ratio between groups | 3.6 times | Pilot script | 0.65 divided by 0.18 | Rounded; sensitive to the two group means |
| One-feature AUC for MMSI churn | 0.84 | Pilot script | Churn count used as the only score | Mixes ship types; see the tanker figure below |
| One-feature AUC within tankers | 0.77 | Pilot script | Same score, restricted to tanker hulls | Only 23 tanker controls |
| Tanker share of shadow group | 97% | Pilot script | Ship type in the GFW records | The groups differ strongly in ship type |
| Tanker share of comparison group | 15% | Pilot script | Ship type in the GFW records | Same |
| Tanker controls | 23 hulls | Pilot script | Count of comparison hulls typed as tankers | Small sample for the within-tanker AUC |
| Identity history of IMO 9319703 | 10 MMSIs, 7 names, 8 flags, 2012 to 2026 | External | GFW identity history for one hull | Stated in the plan, not re-checked in this pass |
| Pilot gradient-boosted AUC | 0.88 | Pilot script | Model using all eight features, including port arrivals and loitering | Not the plan's scorer; the plan drops those two features |
| Pilot top-20 catches, random | 1.0 per day | Pilot script | Simulation with N = 1000, K = 20, 5% prevalence | One pilot configuration, not the main experiment |
| Pilot top-20 catches, churn rule | 12.5 per day | Pilot script | Best threshold on MMSI count, same simulation | Same |
| Pilot top-20 catches, gradient-boosted scorer | 9.4 per day | Pilot script | Top-K by model score, same simulation | Model used all eight features |
| Wasted slots, churn rule | 7.5 of 20 | Pilot script | 20 minus 12.5 | Arithmetic on the pilot catch counts |
| Wasted slots, scorer | 10.6 of 20 | Pilot script | 20 minus 9.4 | Arithmetic on the pilot catch counts |
| Paired difference, churn rule minus scorer | 2.8 catches | Pilot script | Paired resampling of the pilot top-20 simulation | 95% interval -1 to +7, includes zero; only 149 control hulls resampled |
| Paired difference, scorer minus churn rule | -2.8 catches | Pilot script | Sign flip of the rule-minus-scorer difference | 95% interval -7 to +1; ordering not established |
| Concurrent MMSIs, GFW registry table | About 2 to 3 of 149 hulls | Pilot script | Two MMSIs overlapping over 30 days in the GFW registry table | Registry table only; not the source of the churn features |
| Concurrent MMSIs, self-reported table, shadow | 30 of 149 hulls | Pilot script | Two MMSIs active at the same time in the self-reported table | This is the table the churn features come from |
| Concurrent MMSIs, self-reported table, comparison | 23 of 149 hulls | Pilot script | Same method | Same table |
| OpenSanctions vessel count | 21,054 vessels | Team count, unverified | Team query of the maritime dataset, snapshot 15 Nov 2026 | Not re-checked |
| OpenSanctions shadow-fleet tags | 896 vessels | Team count, unverified | Team query of the maritime dataset, snapshot 15 Nov 2026 | Not re-checked |
| Danish AIS one day, volume | 16.1 million messages, 3,292 vessels | Team count, unverified | Count of rows and distinct MMSIs, 10 Nov 2026 file | Not re-checked |
| Danish AIS missing fields | Draught 28%, navigational status 17%, cargo type 83%, IMO 42% | Team count, unverified | Share of records with the field empty, 10 Nov 2026 file | Not re-checked; one day only |
| Danish shadow-tagged hulls per day | 11 to 19 per day | Team count, unverified | Hulls linked by IMO to a shadow tag | Not re-checked |
| Danish shadow-tagged hulls over two days | 28 hulls | Team count, unverified | Days 5 and 10 Nov 2026 combined | Not re-checked; days do not add to the daily range exactly |
| NOAA pilot day IMO matches | 203 hulls | Pilot script | IMO join between the NOAA file and OpenSanctions, 1 Jan 2023 | One day only |
| NOAA pilot day shadow-tagged matches | 26 hulls | Pilot script | Same join, restricted to shadow tags | One day only |
| NOAA shadow matches with a different MMSI | 25 of 26 hulls | Pilot script | Compared broadcast MMSI with the listed MMSI | Partly explained by time drift between the 2023 file and the current list |
| Age gap, NOAA pilot file to sanctions snapshot | About 3 years | External | January 2023 file against a 15 Nov 2026 snapshot | Uses the snapshot date, not the date each designation was made |

## Risk scorer on the simulator (E10, our own measurement)

Development seeds 1001 to 1005, 30 days, default strength (`text_signal` = `coupling_signal` = 0.5), K = 20, N = 1000, in process (`python -I scripts/analysis/measure_scorer.py`, commit `d779aad`, the merge of #13's final stream; the same tree was first committed as `5942ea4`, reworded before publishing). Fast setting: 2 AIS messages per hull-day instead of 20 (the features use AIS only for identities, presence, ship type and silences). Each seed's scorer is trained on the other four seeds' selective labels of days 0 to 14 (churn-rule and random runs), then runs that seed for 30 days. Values are the mean over the 5 seeds with the SD between seeds. Compare with the pilot figures above (12.5, 9.4, 1.0 per day; AUC 0.84, implied 0.89): those come from one top-20 list on a fresh real cohort, these from 30 days of removal and replacement on the uncalibrated simulator (E5 still open), so only the ordering and the rough range compare.

| Claim | Value | Source | How it was measured | Caveat |
|---|---|---|---|---|
| Catches per 20 inspections (P), random picker | 1.08 (SD 0.10) | E10 | Random picker through the validator, 30 days | Matches E7's 1.07 |
| P, churn rule | 3.60 (SD 0.44) | E10 | Top-K by distinct MMSIs among eligible hulls | Far below the pilot's 12.5: the simulator's churn signal is weaker than the pilot cohort's, which E5 has to settle |
| P, scorer (frozen, leave one seed out) | 11.78 (SD 0.70) | E10 | Top-K by LightGBM risk score among eligible hulls | Beats the churn rule on every seed (10.8 to 12.6 against 3.1 to 4.0). Reverses the pilot's churn-above-scorer ordering |
| P, scorer without ship type | 5.85 (SD 0.53) | E10 | Same, `is_tanker` dropped | About 70% of the scorer's lead over the churn rule is ship type (97% against 15% tankers, taken from the pilot cohort) |
| P, scorer retrained on day 15 | 11.93 (SD 0.63) | E10 | Retrained on its own outcomes before day 15 (drift condition) | No adaptation on this branch yet, so there is no drift to recover; descriptive only |
| P, scorer with the text hints | 11.94 (SD 0.50) | E10 | Sensitivity row; the scorer does not use text (spec 4.1) | The text channel adds about 0.16 here, within the seed spread |
| Population AUC, churn rule | 0.829 (SD 0.033) | E10 | Mean per-day AUC over every hull the system held eligible on days 15 to 29 of each seed's random-picker run, against the hidden truth | Close to the pilot's 0.84 one-feature AUC |
| Population AUC, scorer | 0.964 (SD 0.007) | E10 | Same population | Without ship type 0.875 (SD 0.021); with text hints 0.967; with listing events as extra positive labels 0.951, so listing labels stay off (D28) |
| Selective AUC, churn rule and scorer | 0.736 and 0.964 | E10 | Over each seed's own inspected hulls, days 15 to 29, both label-collecting runs | Selective labels: only inspected hulls, chosen by the churn rule or at random |
| Feature build and scoring of one day, in process | 169 ms median (max 336 ms) for 2,937 known hulls | E10 | Day 15 of seed 1001, 20 AIS messages per hull-day, 5 repeats | Known hulls include those that left; one machine (Windows, Python 3.13) |
| Feature build and scoring of one day, PostgreSQL | 336 to 394 ms for 1,000 hulls | `tests/test_integration.py` | Day 10 of seed 1001, 20 messages per hull-day, about 200,000 `clean_ais` rows, 3 repeats | Docker PostgreSQL on the same machine; the daily cycle has minutes |

The same script at s = 0 (`text_signal` = `coupling_signal` = 0) gave the scorer 11.26 against 11.78 at s = 0.5 with the same population AUC (0.967): the event-recency features partly read the coupling channel, because a coupled event follows a newcomer's entry. They were moved out of the scorer (D27) and the measurement repeated as E11.

| Claim | Value | Source | How it was measured | Caveat |
|---|---|---|---|---|
| P, scorer without event recency, s = 0.5 | 11.27 (SD 0.75) | E11 | As E10, commit `03f7ef2` (first `d899a63`, reworded before publishing); D27's list then, with the three event counts | Superseded by E12, which drops the event counts as well. Churn rule 3.60 and random 1.08 are unchanged (they read no compliance data) |
| P, same scorer, s = 0 | 10.97 (SD 0.79) | E11 | Same, both strengths 0 | The scorer still gains 0.31 at s = 0.5, positive on all 5 seeds (0.14 to 0.53). Likely the all-time event counts of young hulls: #13 pays for a coupled event by thinning the next 20 days, so a shadow newcomer's events come early. Not established; for #13 and the spec to look at |
| Population AUC, scorer without event recency | 0.968 at both s = 0.5 and s = 0 | E11 | As E10 | The ranking quality does not move with the strength |
| P, scorer without ship type, s = 0.5 and s = 0 | 5.22 and 5.03 | E11 | `is_tanker` dropped | Ship type is worth about 6 of the scorer's 11.3 |
| P, scorer plus the agent's features (text hints, event recency), s = 0.5 and s = 0 | 11.94 and 11.41 | E11 | Sensitivity row, not a method | At s = 0 these should be worth nothing; the +0.44 over the scorer is within the spread of differently trained models (paired SD 0.38 over 5 seeds) |
| P, scorer retrained on day 15, s = 0.5 | 11.59 (SD 0.82) | E11 | Retrained on its own outcomes before day 15 | No adaptation on this branch, so no drift to recover |
| Population AUC with listing events as extra positive labels | 0.924 | E11 | As E10 | Below the 0.968 without them, so they stay off (D28) |
| Feature build and scoring of one day, in process | 167 ms median (max 370 ms) for 2,937 known hulls | E11 | As E10 | Same machine |

Review of E11 found the remaining 0.31 is the three all-time event counts: a young shadow hull's coupled entry event puts its count ahead, and the trees combine the count with its age. They were moved out of the scorer with the other compliance features (D27) and the measurement repeated as E12.

| Claim | Value | Source | How it was measured | Caveat |
|---|---|---|---|---|
| P, scorer on AIS features only, s = 0.5 and s = 0 | 10.873 (SD 0.84) at both | E12 | As E10, commit `1532871`; per seed 10.77, 10.43, 11.87, 9.77, 11.53 at both strengths | The scorer used for the evaluation seeds (frozen version `ec2e221889d4`, the same at both strengths). The gap between strengths is exactly 0 on every seed |
| Population AUC, scorer on AIS features only | 0.968 (SD 0.007) at both | E12 | As E10 | Churn rule 0.829 |
| P, scorer without ship type | 4.947 (SD 0.36) | E12 | `is_tanker` dropped | Ship type is worth about 6 of the scorer's 10.9 |
| P, scorer retrained on day 15 | 11.28 (SD 0.67) | E12 | As E10 | No adaptation on this branch, so no drift to recover |
| P, scorer plus the agent's features (text hints, compliance), s = 0.5 and s = 0 | 11.94 and 11.41 | E12 | Sensitivity row, not a method | At s = 0 these add 0.53 over the scorer (per seed 1.10, 0.54, 0.20, 0.86, -0.03). Spec 4.2 says the compliance stream carries no label information at s = 0, so this is either noise between differently trained models or a zero-signal leak the agent could also use; for the negative control of plan Section 6 to settle |
| Population AUC with listing events as extra positive labels | 0.839 | E12 | As E10 | Far below 0.968, now that the listing count is not a feature; they stay off (D28) |
| Feature build and scoring of one day, in process | 176 ms median (max 343 ms) for 2,937 known hulls | E12 | As E10 | Same machine. From PostgreSQL 336 to 394 ms for 1,000 hulls (E10 row above; the AIS-only feature set reads the same tables) |

## Simulator design checks (our own computation, not data)

These come from `scripts/analysis/check_simulator_design.py`, which is in the repo and reproducible.

| Claim | Value | Source | How it was measured | Caveat |
|---|---|---|---|---|
| Random picker, 30-day mean, 7-day clean cooldown | 1.12 catches per day | Our Monte Carlo, 200 seeded runs | Uniform pick over eligible hulls, removal plus warm-start replacement | Simulator assumption, not data |
| Random picker, 30-day mean, 30-day clean cooldown | 1.43 catches per day | Same script | Same, cooldown set to 30 | A 30-day cooldown pushes the eligible shadow share to about 10.8% by day 30, which is why it was dropped |
| Random picker, 30-day mean, 7-day cooldown, matched clean turnover | 1.09 catches per day (1.090) | Same script, 200 runs | As above, plus 19 random clean hulls retired and replaced by fresh clean hulls per catch (spec 1.2 as proposed 13 Dec 2026, D15) | The default simulator's baseline from now on; turnover replaces some cooldown-blocked clean hulls with eligible ones |
| Same, 30-day clean cooldown | 1.30 catches per day (1.295) | Same script | Same | |
| Random picker on the simulator itself, 7-day cooldown, matched turnover | 1.073 catches per day (SD 0.153 per run) | `scripts/analysis/measure_random_baseline.py --streams 10`, 50 runs (E7) | 5 development seeds x 10 picker streams, 30 days, through the plan validator; shadow pool 50 and fleet 1000 at the start of every day | Agrees with the 1.09 above within 0.09 (`tests/test_closed_loop.py`). Development seeds only |
| Same, without turnover (`clean_turnover: none`) | 1.126 catches per day (SD 0.177) | Same | Same | Agrees with the 1.12 above |
| Same, 30-day cooldown: matched turnover / none | 1.290 / 1.447 catches per day | Same, with `clean_cooldown_days: 30` | Same | Agree with 1.30 and 1.43 above |
| "Newcomers first" label-blind picker, without clean turnover | P = 8.47, 8.10, 8.93, 9.87, 9.17 on seeds 1001-1005 | Reviewer's probe, now `newcomer_method` in `tests/test_closed_loop.py` | Inspect hulls not in service the previous day first, fill at random; every mid-run newcomer was a shadow replacement | The newcomer leak that D15 fixes |
| Same picker, matched clean turnover | P = 1.00, 0.97, 1.00, 1.03, 1.00 | Same | Same; newcomers are 5% shadow | No better than random; tested |
| Shadow share of hulls visible before day 0 | 6.8% before, 5.06% after | Development seeds | Before: hulls with no prior MMSI had no pre-day-0 record. After: every hull sends its current MMSI during the day before it enters | Day-0 visibility no longer depends on the label |
| New MMSIs per shadow hull in 30 days at 0.65 per year | 0.053 per hull, 2.7 across the fleet | Arithmetic on the measured annual rate | 0.65 / 365 * 30, times 50 hulls | Within-run churn is too small to be a feature |
| Change in that count from the x0.30 adaptation | 1.9 events across the fleet | Arithmetic | 0.70 * 2.67 | Why adaptation acts on visible history, not the future rate |
| Pass rate of "lower 95% bound at or above +2", true gain +2 | 0.026 | Our simulation, 20,000 draws | Paired t with 10 seeds | The reason the success rule changed |
| Pass rate, true gain +2.5, SD 1.0 | 0.30 | Same | Same | 80% power needs about 34 seeds |
| Implied AUC of the churn rule's 12.5 of 20 at 5% prevalence | About 0.89 | Our binormal approximation | Equal-variance binormal, precision@20 at 5% prevalence | An approximation with a distributional assumption, not a measurement. The measured AUC of 0.84 implies about 9.5 of 20. The discrepancy with 12.5 is unresolved |


## Compliance stream rates (assumptions, and our own measurement on the simulator)

No compliance rate has been measured in this project: the pilot and the backtest used OpenSanctions for labels and listing dates, not for event rates, so every rate of stream B is an assumption. The first table lists them; the second measures what the stream then reveals about the label (E8). Values are in `config/simulator.yaml`; reasons in decisions D18 to D21. The measurements were re-run with matched clean turnover (the default from #12), so clean newcomers and their entry hand-overs are included.

| Claim | Value | Source | How it was measured | Caveat |
|---|---|---|---|---|
| Compliance events per hull-day, shadow and clean | 5% (about 50 a day at N = 1000) | Assumption, fixed in `simulation_rules.md` 4.2 | Not measured | More than the plan's "a few events per simulated day"; the spec wins (D21) |
| Event type mix | 10% listing, 30% detention, 60% registry change | Assumption, ours | Not measured | The same mix for both groups, so listings carry no label (D18) |
| Publish delay after the event | Exponential, mean 24 hours, capped at 7 days | Assumption, ours | Not measured | Plan 2.2 says only "hours or days later" |
| Identifiers an event reports | IMO 70%, MMSI 50%, name 80%; the IMO when neither number would be reported | Assumption, ours | Not measured | Plan 2.2: "often incomplete" |
| Hulls with a generic registry remark | 5% of all hulls | Assumption, fixed in `simulation_rules.md` 4.2 | Not measured | Label-independent by construction |
| Signal strengths s_text = s_couple | 0, 0.25, 0.5, 1; default 0.5 | Assumption, `simulation_rules.md` 4.3 | Not measured | The headline result is a curve over these values |
| Events per hull-day at s = 0 | 0.049 shadow, 0.050 clean | `scripts/analysis/measure_compliance_stream.py` (E8) | 5 development seeds, 30 days, random picker, matched clean turnover | The spec's s = 0 check; also a unit test |
| In-run identity changes with a matching event at s = 0 | 2.1% shadow (140 changes), 2.0% clean (1,944) | Same | Churn and newcomers' entry hand-overs; same IMO or MMSI, published within 1 day | Chance matches from the base rate. The day-0 end of the warm-start history is not coupled and not counted (D19) |
| In-run identity changes with a matching event at s = 0.25, 0.5 and 1 | Shadow 30.0%, 57.1% and 100%; clean 2.0% | Same | Same | Most shadow changes are replacements' entry hand-overs |
| Events per hull-day at s = 0.25, 0.5 and 1, hulls whose thinning windows close inside the run | Shadow 0.048, 0.050 and 0.049; clean 0.050 | Same | Shadow hulls with every coupled change at least 20 days before they leave or the run ends | The coupled event replaces base events in the following 20 days, so counts match at every s (D19) |
| Same, over all hull-days | Shadow 0.051, 0.054 and 0.057; clean 0.050 | Same | Same | A hull caught, or a run ending, inside a window keeps the coupled event without the full thinning. Caught hulls are no longer eligible, so a system gains nothing from it |
| Hulls with events whose remark names a real prior MMSI | 0 at s = 0; shadow 0.242, 0.434, 0.945 at s = 0.25, 0.5, 1; clean 0 | Same | Remark checked against the hull's prior MMSIs | Shadow hulls with no prior MMSI cannot carry a checkable hint (D20) |
| Catches per day of label-blind compliance probes, s = 0 | Random 1.02; first event most recent 1.11; most events 0.67; newcomer with an event on arrival 1.05; event soon after an identity change seen in AIS 1.04 | `tests/test_compliance_leak.py` (run as a script for the values) | 5 development seeds, 30 days, K = 20, probes read only the published streams, 2 AIS messages per hull-day | No label through event timing, counts or newcomer status. "Most events" falls below random because hulls longest in the fleet are the clean survivors |
| Same probes at s = 0.5 | 1.53, 0.77, 1.50 and 1.44 | Same | Same | Counts carry no signal; the lift is the timing of events around identity changes, entry hand-overs included |
| Same probes at s = 1 | 2.63, 0.88, 4.43 and 4.37 | Same | Same | Same |
| Arrival probe on a stream that wrongly records an event when a shadow replacement enters, s = 0 | 5.55 | Same | Same | Shows the probe would see a compliance newcomer leak |

## Time split backtest of the churn signal (real data, our own measurement)

Code in `scripts/backtest/`, design fixed before any control was fetched in [docs/backtest/time_split_design.md](backtest/time_split_design.md), full tables in [docs/backtest/time_split_results.md](backtest/time_split_results.md). Data: OpenSanctions maritime export and Global Fishing Watch vessel identity, both of 17 November 2026.

| Claim | Value | Source | How it was measured | Caveat |
|---|---|---|---|---|
| Prospective AUC of the churn count within tankers | 0.62, interval [0.55, 0.69] | Our backtest, 182 dated positives against 766 controls | Features from GFW identity records dated on or before 31 May 2024 only; every positive listed after it | GFW retro-links MMSIs to IMOs, and the direction of that bias is unknown |
| Prospective AUC of the churn rate within tankers | 0.56, interval [0.48, 0.63] | Same | Same | The pre-registered falsifier was a lower bound below 0.60 on this figure. It fires |
| AUC of history length alone within tankers | 0.59, interval [0.53, 0.66] | Same | Same | Every churn feature in the tanker cut lands within about 0.06 of this, so the tanker cut shows little that is behavioural |
| AUC of the same features over full history, no cutoff | 0.84 overall, 0.78 within tankers | Same features, cutoff removed | Exploratory, run after the main result | Reproduces the pilot's 0.84 and 0.77. The pilot cohort was 149 hulls per side, this one is 182 and 766, so the match is descriptive rather than a replication |
| Prospective AUC of a logistic model on all features, temporal holdout | 0.78 all hulls, 0.64 tankers | Same | Train on positives listed 2024-06 to 2024-12, test on those listed 2025-02 | Only positives are split by date, so this is a weak temporal test |
| Rows classified as tankers among positives against controls | 182 of 182 against 121 of 766 | Same | GFW vessel class containing "tanker" | The all-hull comparison partly measures ship type, not churn |
