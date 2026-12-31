# Evidence log

Every number this project relies on, with where it came from and what limits it. Sources are the pilot script, a script in this repository, an external source, or a count made by the team.

| Claim | Value | Source | Measured how | Caveat |
|---|---|---|---|---|
| Pilot group size, shadow-tagged hulls | 149 hulls | Pilot script | Global Fishing Watch identities joined to OpenSanctions *shadow fleet* labels | Labels are today's list; the group is not a random fleet sample |
| Pilot group size, comparison hulls | 149 hulls | Pilot script | Hulls tagged *detained* only, matched by IMO | Detained hulls are not a random fleet sample |
| New MMSIs per vessel-year, shadow group | 0.65 | Pilot script | MMSI changes in the GFW history divided by vessel-years | Measured today, after designation |
| New MMSIs per vessel-year, comparison group | 0.18 | Pilot script | Same method as the shadow group | Measured today, after designation |
| Churn ratio between groups | 3.6 times | Pilot script | 0.65 divided by 0.18 | Rounded; sensitive to the two group means |
| One-feature AUC for MMSI churn | 0.84 | Pilot script | Recorded by the pilot as the churn count used as the only score; the backtest reproduces it with the per-year rate (the pilot script is not in the repo, so this is unconfirmed) | Mixes ship types; see the tanker figure below. Over full history the count scores 0.90 in the backtest, not 0.84; see the binormal row below |
| One-feature AUC within tankers | 0.77 | Pilot script | Same score, restricted to tanker hulls | Only 23 tanker controls |
| Tanker share of shadow group | 97% | Pilot script | Ship type in the GFW records | The groups differ strongly in ship type |
| Tanker share of comparison group | 15% | Pilot script | Ship type in the GFW records | Same |
| Tanker controls | 23 hulls | Pilot script | Count of comparison hulls typed as tankers | Small sample for the within-tanker AUC |
| Identity history of IMO 9319703 | 10 MMSIs, 7 names, 8 flags, 2012 to 2026 | External | GFW identity history for one hull | One hull, shown as an example |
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
| OpenSanctions vessel count | 21,054 vessels | Team count | Team query of the maritime dataset, snapshot 15 Nov 2026 | Snapshot count |
| OpenSanctions shadow-fleet tags | 896 vessels | Team count | Team query of the maritime dataset, snapshot 15 Nov 2026 | Snapshot count |
| Danish AIS one day, volume | 17,350,107 messages, 3,304 distinct MMSIs (all station types); 16,155,754 vessel reports from 3,050 hull-days | Repo script | `scripts/analysis/measure_danish_ais_noise.py` on the real day file `aisdk-2025-02-26.csv`; a vessel report is Class A or B, excluding SAR aircraft MMSIs (111MIDxxx), which this file labels Class A or B | 0 rows failed to parse |
| Danish AIS missing fields | All records: draught 26.0%, navigational status 14.8%, cargo type 84.6%, IMO 41.2%. Vessel reports only: 20.5%, 8.8%, 83.5%, 36.9% | Repo script | Same script and file; draught/cargo type missing means the CSV field is blank, navigational status missing means "Unknown value", IMO missing means the literal string "Unknown" | one day only, and the two bases (all records vs. vessel-only) are not interchangeable - base stations and aids to navigation never carry these fields |
| Danish AIS no-position-fix rate | 0.63% of vessel reports (101,625 of 16,155,754) | Repo script | Same script and file; latitude 91 (paired with longitude 0 in this file) is AIS's own "no position fix" sentinel, not a real position | New measurement; not in the plan's original claims. This is the rate the simulator's `ais_off_prob` (0.0063) is fitted to, as a residual per-message loss next to the gap model. Naively treating latitude 91 as real briefly produced bogus multi-million-knot "jumps" on every transition in and out of it - excluded before computing gaps or jumps |
| Danish AIS gap rate | 0.070% of examined transitions (6,538 of 9,319,292) are more than 15 minutes apart; 0.040% per vessel report | Repo script | Same script and file; a transition is a pair of consecutive same-MMSI vessel reports with a fix and a later timestamp. 6,731,825 same-second pairs and 0 out-of-order pairs are not examined | The 15-minute threshold is this project's choice, not a measured value - the plan does not pin one down. Gaps count at any length (the first version of the script silently dropped intervals over six hours); only silences between two reports inside the day are seen, not ones running past midnight. Feeds the simulator's gap model through the gaps per hull-day and gap lengths below, not as a per-transition rate |
| Danish AIS gap lengths | 6,538 gaps: median 29.7 min, 90th percentile 135.6 min, 99th percentile 550.3 min, longest 1,207.1 min (20.1 h); mean 63.8 min | Repo script | Same script and file; percentiles by linear interpolation | One day, so no gap can be longer than the day; long silences are under-represented for that reason |
| Danish AIS gaps per hull-day | 1,218 of 3,050 hull-days have at least one gap; gaps per hull-day: median 0, 90th percentile 7, 99th percentile 19.5, most 32 | Repo script | Same script and file; a hull is an MMSI, its day the UTC date of the report | Per hull-day records are in the script's `--json` output |
| Danish AIS position jump rate | 0.123% of examined transitions (11,418 of 9,319,129) imply a speed above 60 knots; 0.071% per vessel report | Repo script | Same script and file; implied speed is great-circle distance divided by elapsed time; only intervals of at most six hours are checked | The 60-knot threshold is this project's choice ("clearly impossible for a ship"), not a measured physical bound. SAR aircraft labelled Class A or B (nine MMSIs in this file) produced 7,555 further "jumps" at their real flying speed before they were excluded |
| Danish AIS position jumps by interval and distance | 11,052 of the 11,418 jumps are over intervals of 5 s or less (8,557 at 1 s); 9,689 cover under 100 m and 276 more than 1 km | Repo script | Same script and file | Most measured jumps are GPS scatter at one-second timestamp resolution, not displaced positions. The simulator models only the jumps over 1 km (rows below) |
| Danish AIS displaced-position rate | 263 displaced-position events per 9,319,129 examined transitions, 2.82e-5 per report | Repo script | Same script and file; a displaced position is a jump over 1 km, and a jump over 1 km straight back to where the previous one started is counted with it as one event (13 such returns among the 276 jumps over 1 km) | Sets the simulator's `position_jump_prob`. The 1 km cut is this project's choice: it keeps GPS scatter out |
| Danish AIS displaced-position distances | 276 jumps over 1 km: median 26.9 km, 90th percentile 1,045 km, 99th percentile 6,607 km, longest 13,603 km; mean 515 km | Repo script | Same script and file; great-circle distance of the jump | Sets `position_jump_distance_quantiles_km` (14 quantile knots). The long tail is reports placed on the wrong side of the globe, not ships moving |
| AIS gap count model, fitted | Negative binomial per hull-day, mean 2.144, dispersion 0.218. Hull-days without a gap: 59.4% fitted against 60.1% measured; gaps per hull-day at the 90th and 99th percentiles: 7 and 23 fitted against 7 and 19.5 measured | Repo script | `scripts/analysis/fit_ais_noise_model.py` on the measurement JSON of the same day; mean is the sample mean, dispersion its maximum-likelihood value | Sets `ais_gap_mean_per_hull_day` and `ais_gap_count_dispersion`. Hull-days are treated as independent, and the count as independent of the gap lengths |
| AIS gap length model, fitted | 14 quantile knots of the 6,538 measured gap lengths, from 15.0 min (0th percentile) through 29.7 (50th), 135.6 (90th) and 550.3 (99th) to 1,207 min (100th) | Repo script | Same fitting script; knots at the measured percentiles, interpolated linearly between them by the simulator | Sets `ais_gap_length_quantiles_minutes`. Cannot produce a gap longer than the longest measured one, nor one running past midnight |
| Danish shadow-tagged hulls per day | 11 to 19 per day | Team count | Hulls linked by IMO to a shadow tag | Snapshot count |
| Danish shadow-tagged hulls over two days | 28 hulls | Team count | Days 5 and 10 Nov 2026 combined | Days do not add to the daily range exactly |
| NOAA pilot day IMO matches | 203 hulls | Pilot script | IMO join between the NOAA file and OpenSanctions, 1 Jan 2023 | One day only |
| NOAA pilot day shadow-tagged matches | 26 hulls | Pilot script | Same join, restricted to shadow tags | One day only |
| NOAA shadow matches with a different MMSI | 25 of 26 hulls | Pilot script | Compared broadcast MMSI with the listed MMSI | Partly explained by time drift between the 2023 file and the current list |
| Age gap, NOAA pilot file to sanctions snapshot | About 3 years | External | January 2023 file against a 15 Nov 2026 snapshot | Uses the snapshot date, not the date each designation was made |

## Risk scorer on the simulator (E10, our own measurement)

Except for E16 and E21 to E26, every simulator figure in this log was measured without adaptation. Reproduce them with `adaptation_enabled: false`.

Development seeds 1001 to 1005, 30 days, default strength (`text_signal` = `coupling_signal` = 0.5), K = 20, N = 1000, in process (`python -I scripts/analysis/measure_scorer.py`). Fast setting: 2 AIS messages per hull-day instead of 20 (the features use AIS only for identities, presence, ship type and silences). Each seed's scorer is trained on the other four seeds' selective labels of days 0 to 14 (churn-rule and random runs), then runs that seed for 30 days. Values are the mean over the 5 seeds with the SD between seeds. Compare with the pilot figures above (12.5, 9.4, 1.0 per day; AUC 0.84, implied 0.89): those come from one top-20 list on a fresh real cohort, these from 30 days of removal and replacement on the uncalibrated simulator, so only the ordering and the rough range compare.

| Claim | Value | Source | How it was measured | Caveat |
|---|---|---|---|---|
| Catches per 20 inspections (P), random picker | 1.08 (SD 0.10) | E10 | Random picker through the validator, 30 days | Matches E7's 1.07 |
| P, churn rule | 3.60 (SD 0.44) | E10 | Top-K by distinct MMSIs among eligible hulls | Far below the pilot's 12.5: the simulator's churn signal is weaker than the pilot cohort's |
| P, scorer (frozen, leave one seed out) | 11.78 (SD 0.70) | E10 | Top-K by LightGBM risk score among eligible hulls | Beats the churn rule on every seed (10.8 to 12.6 against 3.1 to 4.0). Reverses the pilot's churn-above-scorer ordering |
| P, scorer without ship type | 5.85 (SD 0.53) | E10 | Same, `is_tanker` dropped | About 70% of the scorer's lead over the churn rule is ship type (97% against 15% tankers, taken from the pilot cohort) |
| P, scorer retrained on day 15 | 11.93 (SD 0.63) | E10 | Retrained on its own outcomes before day 15 (drift condition) | No adaptation in this run yet, so there is no drift to recover; descriptive only |
| P, scorer with the text hints | 11.94 (SD 0.50) | E10 | Sensitivity row; the scorer does not use text (spec 4.1) | The text channel adds about 0.16 here, within the seed spread |
| Population AUC, churn rule | 0.829 (SD 0.033) | E10 | Mean per-day AUC over every hull the system held eligible on days 15 to 29 of each seed's random-picker run, against the hidden truth | Close to the pilot's 0.84 one-feature AUC |
| Population AUC, scorer | 0.964 (SD 0.007) | E10 | Same population | Without ship type 0.875 (SD 0.021); with text hints 0.967; with listing events as extra positive labels 0.951, so listing labels stay off |
| Selective AUC, churn rule and scorer | 0.736 and 0.964 | E10 | Over each seed's own inspected hulls, days 15 to 29, both label-collecting runs | Selective labels: only inspected hulls, chosen by the churn rule or at random |
| Feature build and scoring of one day, in process | 169 ms median (max 336 ms) for 2,937 known hulls | E10 | Day 15 of seed 1001, 20 AIS messages per hull-day, 5 repeats | Known hulls include those that left; one machine (Windows, Python 3.13) |
| Feature build and scoring of one day, PostgreSQL | 336 to 394 ms for 1,000 hulls | `tests/test_integration.py` | Day 10 of seed 1001, 20 messages per hull-day, about 200,000 `clean_ais` rows, 3 repeats | Docker PostgreSQL on the same machine; the daily cycle has minutes |

The same script at s = 0 (`text_signal` = `coupling_signal` = 0) gave the scorer 11.26 against 11.78 at s = 0.5 with the same population AUC (0.967): the event-recency features partly read the coupling channel, because a coupled event follows a newcomer's entry. They were moved out of the scorer and the measurement repeated as E11.

| Claim | Value | Source | How it was measured | Caveat |
|---|---|---|---|---|
| P, scorer without event recency, s = 0.5 | 11.27 (SD 0.75) | E11 | As E10; with the three event counts | Superseded by E12, which drops the event counts as well. Churn rule 3.60 and random 1.08 are unchanged (they read no compliance data) |
| P, same scorer, s = 0 | 10.97 (SD 0.79) | E11 | Same, both strengths 0 | The scorer still gains 0.31 at s = 0.5, positive on all 5 seeds (0.14 to 0.53). Likely the all-time event counts of young hulls: the stream pays for a coupled event by thinning the next 20 days, so a shadow newcomer's events come early. Removed in E12 |
| Population AUC, scorer without event recency | 0.968 at both s = 0.5 and s = 0 | E11 | As E10 | The ranking quality does not move with the strength |
| P, scorer without ship type, s = 0.5 and s = 0 | 5.22 and 5.03 | E11 | `is_tanker` dropped | Ship type is worth about 6 of the scorer's 11.3 |
| P, scorer plus the agent's features (text hints, event recency), s = 0.5 and s = 0 | 11.94 and 11.41 | E11 | Sensitivity row, not a method | At s = 0 these should be worth nothing; the +0.44 over the scorer is within the spread of differently trained models (paired SD 0.38 over 5 seeds) |
| P, scorer retrained on day 15, s = 0.5 | 11.59 (SD 0.82) | E11 | Retrained on its own outcomes before day 15 | No adaptation in this run, so no drift to recover |
| Population AUC with listing events as extra positive labels | 0.924 | E11 | As E10 | Below the 0.968 without them, so they stay off |
| Feature build and scoring of one day, in process | 167 ms median (max 370 ms) for 2,937 known hulls | E11 | As E10 | Same machine |

Review of E11 found the remaining 0.31 is the three all-time event counts: a young shadow hull's coupled entry event puts its count ahead, and the trees combine the count with its age. They were moved out of the scorer with the other compliance features and the measurement repeated as E12.

| Claim | Value | Source | How it was measured | Caveat |
|---|---|---|---|---|
| P, scorer on AIS features only, s = 0.5 and s = 0 | 10.873 (SD 0.84) at both | E12 | As E10; per seed 10.77, 10.43, 11.87, 9.77, 11.53 at both strengths | The scorer used for the evaluation seeds (frozen version `ec2e221889d4`, the same at both strengths). The gap between strengths is exactly 0 on every seed |
| Population AUC, scorer on AIS features only | 0.968 (SD 0.007) at both | E12 | As E10 | Churn rule 0.829 |
| P, scorer without ship type | 4.947 (SD 0.36) | E12 | `is_tanker` dropped | Ship type is worth about 6 of the scorer's 10.9 |
| P, scorer retrained on day 15 | 11.28 (SD 0.67) | E12 | As E10 | No adaptation in this run, so no drift to recover |
| P, scorer plus the agent's features (text hints, compliance), s = 0.5 and s = 0 | 11.94 and 11.41 | E12 | Sensitivity row, not a method | At s = 0 these add 0.53 over the scorer (per seed 1.10, 0.54, 0.20, 0.86, -0.03). Spec 4.2 says the compliance stream carries no label information at s = 0, so this is either noise between differently trained models or a zero-signal leak the agent could also use; for the negative control of plan Section 6 to settle |
| Population AUC with listing events as extra positive labels | 0.839 | E12 | As E10 | Far below 0.968, now that the listing count is not a feature; they stay off |
| Feature build and scoring of one day, in process | 176 ms median (max 343 ms) for 2,937 known hulls | E12 | As E10 | Same machine. From PostgreSQL 336 to 394 ms for 1,000 hulls (E10 row above; the AIS-only feature set reads the same tables) |

## LLM resolver and agent on the simulator (E13 and a smoke run, our own measurement)

`qwen/qwen3-8b` (Q4_K_M) in LM Studio on a laptop with an RTX 5070 Ti (12 GB), reasoning on, temperature 0.6, prompts `resolver-v1` and `agent-v1`. This is the model used during development, not the final one.

| Claim | Value | Source | How it was measured | Caveat |
|---|---|---|---|---|
| Track-matching baseline on labelled identity pairs | Precision 0.682, recall 1.000, F1 0.811, ECE 0.113 | E13 | 30 pairs (15 same hull, 15 different) from one day of seed 1001, IMO removed from the records; `scripts/analysis/measure_resolver.py` | It never reads names: every same-type pair with a possible hand-over is called one hull at confidence 0.6 |
| LLM resolver on the same pairs | Precision 0.812, recall 0.867, F1 0.839, ECE 0.145 | E13 | Same pairs, `llm_resolve`; all 30 replies parsed | 30 pairs only. Overconfident: 19 verdicts at 0.9 or above right 89.5% of the time, 6 at 0.8 to 0.9 right 50%. A simulated hull keeps its name across MMSIs, so this is mostly a name comparison |
| LLM resolver latency | 16.8 s per pair (505 s for 30) | E13 | Wall time of `llm_resolve`, one request at a time | Reasoning on; most of it is reasoning tokens |
| LLM agent, one day, in process | 51 to 68 s per day, 25 to 55 s per model turn, 2 tool calls (`get_shortlist`, `submit_inspection_plan`), no fallback, 3 of 3 days | Smoke run | Evaluation seed 2001 (the development scorer cannot run on development seeds), days 0 to 2, 2 AIS messages per hull-day, s = 0.5, `models/scorer-dev.txt`, `StreamSystem("agent")`; per-turn latency from the agent's INFO log of each model turn | A smoke check, not a result: the plans equalled the scorer's top-K on all 3 days (20 of 20), and the agent never used the timeline, events or resolver tools. It ran on an evaluation seed: `agent-v1`'s wording and `get_shortlist`'s `eligible_only` argument were changed after it, so seed 2001 days 0-2 shaped `agent-v1`. The replacement smoke check is E15 on development seed 1005 with a scorer trained on 1001-1004; results on seed 2001 are reported with this note. The per-turn figure sets the agent deadline |
| Prompt size of one agent day | About 1,700 tokens before the shortlist, 9,700 after a shortlist of 40 eligible hulls; 26,000 when the model fetched a second, longer shortlist | Smoke run | Token counts reported by the server | At LM Studio's default 8,192-token context the first request after the shortlist fails (9,613 tokens), and the day falls back; load the model with 32k |
| Reasoning before a tool call | 1,500 to 3,600 completion tokens per turn | Smoke run | Same | Why `VLLM_MAX_TOKENS` defaults to 8192 |

## Scorer rerun and experiment harness (E17, E14, E15, our own measurement)

E17 is `scripts/analysis/measure_scorer.py` rerun with the AIS gap model, as E10 otherwise (5 development seeds, 30 days, 2 AIS messages per hull-day, s = 0.5). E14 and E15 come from `scripts/analysis/run_experiment.py` and `analyze_experiment.py`, 30 days, 2 AIS messages per hull-day. E14, E15 and E17 were run before hull adaptation existed, and the frozen scorer `models/scorer-dev.txt` was trained without it; reproduce them with a `--config` that sets `adaptation_enabled: false`.

| Claim | Value | Source | How it was measured | Caveat |
|---|---|---|---|---|
| P on the simulator with the AIS gap model: random, churn rule, scorer | 1.013 (SD 0.18), 3.567 (SD 0.47), 10.467 (SD 0.86) | E17 | As E10; per seed scorer 10.70, 10.30, 11.60, 9.20, 10.53 | Below E12's 10.873, which ran before the gap model was added; E12 stands as recorded |
| P, scorer variants | Retrained on day 15 10.813, without ship type 4.967, with the agent's features 11.287 | E17 | As E10 | The agent's features are a sensitivity row, not a method |
| Population AUC, scorer and churn rule | 0.965 (SD 0.007) and 0.829 (SD 0.026) | E17 | As E10, days 15 to 29 | Listing events as extra labels 0.845, so they stay off |
| Frozen scorer for the evaluation seeds | Version `2b3d00efb8a4`, 6,000 rows, 687 positive, seeds 1001 to 1005 | E17 | `--save models/scorer-dev.txt` | Replaces `ec2e221889d4` (E12); `models/` is not committed |
| Feature build and scoring of one day, in process | 215 ms median (max 343 ms) for 2,839 known hulls | E17 | Day 15 of seed 1001, 20 AIS messages per hull-day, 5 repeats | Same machine as E10 to E12 |
| Stub agent minus scorer on the evaluation seeds, s = 0.5 | G = 0.000 on every seed, all 30 days and days 1 to 10; t-interval and bootstrap [0, 0] | E14 | 10 seeds x 2 methods, frozen scorer `2b3d00efb8a4` | A harness check: the stub submits the scorer's top-K, so 0 is the only correct answer |
| P, scorer on the evaluation seeds, s = 0.5 | 10.510 (SD 0.440); per seed 10.13 to 11.00 (2009: 9.57) | E14 | Precision 0.525, 284.7 wasted inspections a run, new-hull yield 0.86, 2,639 of 3,074 replacements caught within 10 days, Kaplan-Meier median 0 days | Not a reported result: E14 checks the harness. Median 0 days: 2,352 of the 3,074 replacements (77%) are caught on the day they enter, 363 never; likely because a newcomer's warm-start history, MMSI churn included, is published before that day's decision |
| Time of one in-process run, 30 days | 11 to 12 s (scorer), 12 to 14 s (stub agent through the MCP tools); 4 min 5 s for all 20 | E14 | Wall time, one process, sequential | One laptop; 2 AIS messages per hull-day |
| P, LLM agent and scorer on development seed 1005, s = 1 | Agent 11.733, scorer 11.300: +0.433 over 30 days, +0.600 over days 1 to 10 | E15 | `qwen/qwen3-8b` in LM Studio, reasoning on, temperature 0.6, prompts `agent-v1` and `resolver-v1`; scorer `e67a8f4ab29a` trained in process on seeds 1001 to 1004 | One development seed, so no interval and no claim: the first 30-day agent run, not a result. Precision 0.587 against 0.565, new-hull yield 0.878 against 0.873 |
| Agent fallback rate | 1 of 30 days (0.033) | E15 | Day 16: the submitted plan named "357", which links to no known hull, so the validator executed the scorer's top-K | A truncated IMO, likely copied wrongly from the shortlist; once on day 24 the model also asked `get_events` for "345" and was told it is unknown |
| Agent latency per day | Median 58 s (44 to 143 s), 2,103 s for 30 days; 77 model turns of the agent, plus 3 resolver requests (one per `resolve_identity` call) | E15 | Wall time of `run_agent_day` per day | Far inside the 600 s deadline; one GPU laptop, LM Studio, not vLLM |
| Agent tool use | 2.6 calls a day: 30 `get_shortlist`, 30 `submit_inspection_plan`, 8 `get_events`, 6 `get_timeline`, 3 `resolve_identity` | E15 | Counted from the server's tool-call log | Unlike the smoke run, it now looks closer at some hulls, on a few days only |
| Outside top-K share, agent | 0.102: 61 of 600 picks outside the scorer's eligible top-K, on 10 of 30 days | E15 | Per spec 2.2, top-K over eligible hulls with the run's scorer | On the other 20 days the plan equals the scorer's top-K |

## Simulator design checks (our own computation, not data)

These come from `scripts/analysis/check_simulator_design.py`, which is in the repo and reproducible, except the two AIS gap rows, which come from the simulator itself through `tests/test_simulator_noise.py`.

| Claim | Value | Source | How it was measured | Caveat |
|---|---|---|---|---|
| Random picker, 30-day mean, 7-day clean cooldown | 1.12 catches per day | Our Monte Carlo, 200 seeded runs | Uniform pick over eligible hulls, removal plus warm-start replacement | Simulator assumption, not data |
| Random picker, 30-day mean, 30-day clean cooldown | 1.43 catches per day | Same script | Same, cooldown set to 30 | A 30-day cooldown pushes the eligible shadow share to about 10.8% by day 30, which is why it was dropped |
| Random picker, 30-day mean, 7-day cooldown, matched clean turnover | 1.09 catches per day (1.090) | Same script, 200 runs | As above, plus 19 random clean hulls retired and replaced by fresh clean hulls per catch (spec 1.2) | The default simulator's baseline from now on; turnover replaces some cooldown-blocked clean hulls with eligible ones |
| Same, 30-day clean cooldown | 1.30 catches per day (1.295) | Same script | Same | |
| Random picker on the simulator itself, 7-day cooldown, matched turnover | 1.073 catches per day (SD 0.153 per run) | `scripts/analysis/measure_random_baseline.py --streams 10`, 50 runs (E7) | 5 development seeds x 10 picker streams, 30 days, through the plan validator; shadow pool 50 and fleet 1000 at the start of every day | Agrees with the 1.09 above within 0.09 (`tests/test_closed_loop.py`). Development seeds only |
| Same, without turnover (`clean_turnover: none`) | 1.126 catches per day (SD 0.177) | Same | Same | Agrees with the 1.12 above |
| Same, 30-day cooldown: matched turnover / none | 1.290 / 1.447 catches per day | Same, with `clean_cooldown_days: 30` | Same | Agree with 1.30 and 1.43 above |
| "Newcomers first" label-blind picker, without clean turnover | P = 8.47, 8.10, 8.93, 9.87, 9.17 on seeds 1001-1005 | `newcomer_method` in `tests/test_closed_loop.py` | Inspect hulls not in service the previous day first, fill at random; every mid-run newcomer was a shadow replacement | The newcomer leak that matched turnover removes |
| Same picker, matched clean turnover | P = 1.00, 0.97, 1.00, 1.03, 1.00 | Same | Same; newcomers are 5% shadow | No better than random; tested |
| Shadow share of hulls visible before day 0 | 6.8% before, 5.06% after | Development seeds | Before: hulls with no prior MMSI had no pre-day-0 record. After: every hull sends its current MMSI during the day before it enters | Day-0 visibility no longer depends on the label |
| New MMSIs per shadow hull in 30 days at 0.65 per year | 0.053 per hull, 2.7 across the fleet | Arithmetic on the measured annual rate | 0.65 / 365 * 30, times 50 hulls | Within-run churn is too small to be a feature |
| Change in that count from the x0.30 adaptation | 1.9 events across the fleet | Arithmetic | 0.70 * 2.67 | Why adaptation acts on visible history, not the future rate |
| Pass rate of "lower 95% bound at or above +2", true gain +2 | 0.026 | Our simulation, 20,000 draws | Paired t with 10 seeds | The reason the success rule changed |
| Pass rate, true gain +2.5, SD 1.0 | 0.30 | Same | Same | 80% power needs about 34 seeds |
| Simulated AIS gap lengths, default config | 29.2, 130.8 and 536.3 min at the 50th, 90th and 99th percentiles, against 29.7, 135.6 and 550.3 measured; 2.00 gaps per hull-day against 2.14; 60.0% of hull-days without a gap against 60.1% | Our simulation, `tests/test_simulator_noise.py` | 20,000 hull-days (1,000 hulls, 20 days) at seed 1001; 40,068 gaps | Gaps that no longer fit in the day are dropped, about 5% of drawn gaps and the longer ones, which is why the simulated figures sit slightly low |
| Share of simulated gaps that hide at least one message | About 43% at 20 messages per hull-day | Our computation, same 20,000 hull-days | Chance that at least one of 20 uniformly placed messages falls in the gap, averaged over gaps | The rest are shorter than the spacing of the simulated messages and remove nothing, as a 30-minute outage would to a receiver sampling that coarsely |
| Implied AUC of the churn rule's 12.5 of 20 at 5% prevalence | About 0.89 | Our binormal approximation, checked against the [time split backtest](backtest/time_split_results.md#where-the-pilot-figure-comes-from) | Equal-variance binormal, precision@20 at 5% prevalence; compared with the backtest's full-history AUCs, no cutoff | Consistent with the 0.84, not a contradiction. Over each hull's full identity history the MMSI count (`n_mmsi`) scores 0.901 overall and 0.862 within tankers, close to the 0.89 implied by 12.5. The 0.84 and 0.77 are reproduced by the per-year rate (`mmsi_rate`: 0.840 overall, 0.776 within tankers), which at this setting implies about 9.5 of 20. Both pilot figures are retrospective full-history numbers, one for the count and one for the rate. Caveats: the backtest cohort (182 positives, 766 controls) is not the pilot's (149 per side), so the match is descriptive; and the binormal step is still an approximation with a distributional assumption |


## Compliance stream rates (assumptions, and our own measurement on the simulator)

No compliance rate has been measured in this project: the pilot and the backtest used OpenSanctions for labels and listing dates, not for event rates, so every rate of stream B is an assumption. The first table lists them; the second measures what the stream then reveals about the label (E8). Values are in `config/simulator.yaml`. The measurements were re-run with matched clean turnover (the default), so clean newcomers and their entry hand-overs are included.

| Claim | Value | Source | How it was measured | Caveat |
|---|---|---|---|---|
| Compliance events per hull-day, shadow and clean | 5% (about 50 a day at N = 1000) | Assumption, fixed in `simulation_rules.md` 4.2 | Not measured | More than the plan's "a few events per simulated day"; the spec wins |
| Event type mix | 10% listing, 30% detention, 60% registry change | Assumption, ours | Not measured | The same mix for both groups, so listings carry no label |
| Publish delay after the event | Exponential, mean 24 hours, capped at 7 days | Assumption, ours | Not measured | Plan 2.2 says only "hours or days later" |
| Identifiers an event reports | IMO 70%, MMSI 50%, name 80%; the IMO when neither number would be reported | Assumption, ours | Not measured | Plan 2.2: "often incomplete" |
| Hulls with a generic registry remark | 5% of all hulls | Assumption, fixed in `simulation_rules.md` 4.2 | Not measured | Label-independent by construction |
| Signal strengths s_text = s_couple | 0, 0.25, 0.5, 1; default 0.5 | Assumption, `simulation_rules.md` 4.3 | Not measured | The headline result is a curve over these values |
| Events per hull-day at s = 0 | 0.049 shadow, 0.050 clean | `scripts/analysis/measure_compliance_stream.py` (E8) | 5 development seeds, 30 days, random picker, matched clean turnover | The spec's s = 0 check; also a unit test |
| In-run identity changes with a matching event at s = 0 | 2.1% shadow (140 changes), 2.0% clean (1,944) | Same | Churn and newcomers' entry hand-overs; same IMO or MMSI, published within 1 day | Chance matches from the base rate. The day-0 end of the warm-start history is not coupled and not counted |
| In-run identity changes with a matching event at s = 0.25, 0.5 and 1 | Shadow 30.0%, 57.1% and 100%; clean 2.0% | Same | Same | Most shadow changes are replacements' entry hand-overs |
| Events per hull-day at s = 0.25, 0.5 and 1, hulls whose thinning windows close inside the run | Shadow 0.048, 0.050 and 0.049; clean 0.050 | Same | Shadow hulls with every coupled change at least 20 days before they leave or the run ends | The coupled event replaces base events in the following 20 days, so counts match at every s |
| Same, over all hull-days | Shadow 0.051, 0.054 and 0.057; clean 0.050 | Same | Same | A hull caught, or a run ending, inside a window keeps the coupled event without the full thinning. Caught hulls are no longer eligible, so a system gains nothing from it |
| Hulls with events whose remark names a real prior MMSI | 0 at s = 0; shadow 0.242, 0.434, 0.945 at s = 0.25, 0.5, 1; clean 0 | Same | Remark checked against the hull's prior MMSIs | Shadow hulls with no prior MMSI cannot carry a checkable hint |
| Catches per day of label-blind compliance probes, s = 0 | Random 1.02; first event most recent 1.11; most events 0.67; newcomer with an event on arrival 1.05; event soon after an identity change seen in AIS 1.04 | `tests/test_compliance_leak.py` (run as a script for the values) | 5 development seeds, 30 days, K = 20, probes read only the published streams, 2 AIS messages per hull-day | No label through event timing, counts or newcomer status. "Most events" falls below random because hulls longest in the fleet are the clean survivors |
| Same probes at s = 0.5 | 1.53, 0.77, 1.50 and 1.44 | Same | Same | Counts carry no signal; the lift is the timing of events around identity changes, entry hand-overs included |
| Same probes at s = 1 | 2.63, 0.88, 4.43 and 4.37 | Same | Same | Same |
| Arrival probe on a stream that wrongly records an event when a shadow replacement enters, s = 0 | 5.55 | Same | Same | Shows the probe would see a compliance newcomer leak |

## Hull adaptation on the simulator (E16, our own measurement)

Development seeds 1001 to 1005, 30 days, default config (adaptation parameters of `simulation_rules.md` 3.2), K = 20, N = 1000, in process, 2 AIS messages per hull-day, adaptation on and off on the same seed (`python -I scripts/analysis/measure_adaptation.py`). Descriptive; no parameter was tuned.

| Claim | Value | Source | How it was measured | Caveat |
|---|---|---|---|---|
| P, churn rule, adaptation off / on | 3.567 (SD 0.473) / 2.880 (SD 0.268) | E16 | Top-K by distinct MMSIs among eligible hulls, through the validator | Lower on every seed: paired on - off -0.933, -1.000, -0.833, -0.533, -0.133 (mean -0.687) |
| P, random picker, adaptation off / on | 1.013 (SD 0.179) / 1.060 (SD 0.159) | E16 | Random picker through the validator | Paired +0.100, +0.067, 0, 0, +0.067 (mean +0.047): no drift for a label-blind picker, as expected |
| Churn-rule precision, days 5 to 9 and from day 10, off / on | 0.20 to 0.27 / 0.12 to 0.22 per day; 0.089 / 0.063 mean from day 10 | E16 | Catches / K by day, mean over seeds | Spec 3.1.1's prediction (precision falls measurably by day 10) holds. Most of the decline over a run happens in both arms, because the high-churn day-0 hulls are caught first |
| Adapted share of the active shadow fleet on day 5 | 0.52 under the churn rule, 0.33 under the random picker | E16 | Hidden `DayCounts.adapted_hulls / active_shadow_count`, mean over seeds | Spec 3.2 predicted about half by day 5; the random picker catches less, so fewer days trigger adaptation |
| Day the 80% cap is reached | Day 12 under the churn rule; about 0.78 from day 15 and 0.80 from day 25 under the random picker | E16 | Same | Spec 3.2 predicted the cap around day 8 |

## Time split backtest of the churn signal (real data, our own measurement)

Code in `scripts/backtest/`, design fixed before any control was fetched in [docs/backtest/time_split_design.md](backtest/time_split_design.md), full tables in [docs/backtest/time_split_results.md](backtest/time_split_results.md). Data: OpenSanctions maritime export and Global Fishing Watch vessel identity, both of 17 November 2026.

| Claim | Value | Source | How it was measured | Caveat |
|---|---|---|---|---|
| Prospective AUC of the churn count within tankers | 0.62, interval [0.55, 0.69] | Our backtest, 182 dated positives against 766 controls | Features from GFW identity records dated on or before 31 May 2024 only; every positive listed after it | GFW retro-links MMSIs to IMOs, and the direction of that bias is unknown |
| Prospective AUC of the churn rate within tankers | 0.56, interval [0.48, 0.63] | Same | Same | The pre-registered falsifier was a lower bound below 0.60 on this figure. It fires |
| AUC of history length alone within tankers | 0.59, interval [0.53, 0.66] | Same | Same | Every churn feature in the tanker cut lands within about 0.06 of this, so the tanker cut shows little that is behavioural |
| AUC of the same features over full history, no cutoff | Rate (`mmsi_rate`) 0.84 overall, 0.78 within tankers; count (`n_mmsi`) 0.90 overall, 0.86 within tankers | Same features, cutoff removed | Exploratory, run after the main result | The rate reproduces the pilot's 0.84 and 0.77; the count matches the 0.89 implied by the churn rule's 12.5 catches. The pilot cohort was 149 hulls per side, this one is 182 and 766, so the match is descriptive rather than a replication |
| Prospective AUC of a logistic model on all features, temporal holdout | 0.78 all hulls, 0.64 tankers | Same | Train on positives listed 2024-06 to 2024-12, test on those listed 2025-02 | Only positives are split by date, so this is a weak temporal test |
| Rows classified as tankers among positives against controls | 182 of 182 against 121 of 766 | Same | GFW vessel class containing "tanker" | The all-hull comparison partly measures ship type, not churn |

## How much of the prize the agent takes (E20, our own measurement)

Same days, same scorer, same prompts; the agent the only thing that reads the tools.

| Method | Catches a day | Precision | Fallbacks |
|---|---|---|---|
| scorer | 11.37 | 0.568 | - |
| compliance rule | 13.87 | 0.693 | - |
| agent, gemma-4-E4B-it | 12.05 | 0.603 | 20% |

The agent beats the scorer by +0.68 catches a day, positive on both seeds, and reaches 27% and 28% of the +2.50 a day that the rule reaches at the same coupling. On six days of each seed the submitted plan was invalid and the scorer's plan was used. Three model errors explain these days: a repeated hull, a truncated IMO and a plan of nineteen items.

Seeds 1005 and 1006, 30 days, s = 1, no adaptation, scorer trained on seeds 1001 to 1004. Gain over the scorer +0.73 and +0.63 per seed. Median 16.0 s and 6.2 tool calls a day.

**Caveat.** Two seeds, one model, temperature 0.6. This places the agent between the scorer and the rule; it does not give an interval.

## What is there to gain from the channels the scorer cannot read (E19, our own measurement)

A deterministic rule ranks the eligible hulls by the scorer's score plus half the exploration score of the agent's queue, which counts six compliance and remark indicators, unusual churn, unusual silence and a recent event. It is a reference for what those channels are worth, because it applies them directly and without a model's noise. Seeds 1005 and 1006, 30 days, scorer trained on 1001 to 1004.

| Strength | Precision, scorer | Precision, rule | G (catches a day) | Bootstrap 95% |
|---|---|---|---|---|
| 0 | 0.568 | 0.577 | +0.17 | -0.13 to +0.47 |
| 0.25 | 0.568 | 0.611 | +0.85 | +0.60 to +1.10 |
| 0.50 | 0.568 | 0.643 | +1.50 | +1.47 to +1.53 |
| 1.00 | 0.568 | 0.693 | +2.50 | +2.37 to +2.63 |

The gain is zero when the channels carry nothing and rises monotonically with how much they carry, which is the signature of using the coupling rather than a leak. Over the first ten days of a run the gain is +0.75, close to E17's +0.82 from handing the same features to a learned scorer: most of the advantage accumulates as compliance history builds, so a short run understates it.

**Caveat.** Two seeds, and the coupling strength is an assumption of the simulator. This is the size of the gain inside the simulation, not a prediction about real port state control. E21 repeats the comparison on the ten evaluation seeds.

## Agent on the GPU server and the exploration harness (E18, our own measurement)

E18 is the agent with the exploration queue on gemma-4-E4B-it served by vLLM on one H100, seeds 1005 and 1006, 10 days.

| Claim | Value | Source | How it was measured | Caveat |
|---|---|---|---|---|
| Generation speed, gemma-4-E4B-it FP8 on one H100 | About 165 tokens/s on a short prompt, 125 tokens/s with a 10.6k-token prompt; prefill about 5,200 tokens/s | Our measurement | One request at a time on an idle server, temperature 0 | 4B active class, 128k context, `--gpu-memory-utilization 0.85` |
| Catches, agent against scorer, 10 days | Seed 1005: 135 against 137. Seed 1006: 137 against 126 | E18 | `run_experiment.py --methods agent,scorer --train-seeds 1001-1004 --days 10` | Two seeds, no interval |
| Plans that differ from the scorer's eligible top-K | 11 of 20 days (1005: 6 of 10, 1006: 5 of 10), 1 to 6 picks outside it on those days | E18 | `picks` against `scorer_top_k` in the run files | Before the queue the plan was identical on 40 of 40 days across seeds 1005, 1006, 1007 and 1010 |
| Fallbacks | 3 of 20 days (1005 days 2 and 6, 1006 day 8) | E18 | `fell_back` in the run files | 5 of 10 on seed 1005 before the mechanism; all three days still reached the model, none was a server failure |
| Time per agent day | Median 14.3 s (1005) and 20.0 s (1006), worst 62.1 s | E18 | `agent_seconds` in the run files | Two runs sharing one GPU; the two-minute rule holds |
| Failure modes the harness now handles | Context overflow at a 16k server (2 of 10 days on seed 1005), a day spending all 12 calls without a submission (seed 1005 day 0), and a tool call written as `<|tool_call>call:...` text (4 of 20 days before the salvage) | Our measurement | Server logs and run files | The model, not the harness, remains the main source of variance |

## Evaluation seeds, drift and scenarios (E21 to E26, our own measurement)

30 simulated days unless a row says otherwise, N = 1000, K = 20, 2 AIS messages per hull-day, hull adaptation on. None of these runs uses a language model.

| Claim | Value | Source | How it was measured | Caveat |
|---|---|---|---|---|
| P, scorer on the evaluation seeds | 8.360 (SD 0.534) at every strength | E21 | Seeds 2001 to 2010, frozen scorer `b3ce16e1aebe` (6,000 rows, 591 positive, seeds 1001 to 1005) | The scorer reads AIS only, so the strength does not move it |
| P, compliance rule on the evaluation seeds | 8.267, 8.620, 9.300 and 11.210 at s = 0, 0.25, 0.5 and 1 | E21 | Same seeds and scorer | The rule blends the scorer with the compliance and remark evidence |
| Gain of the compliance rule over the scorer | -0.093 [-0.365, +0.179], +0.260 [+0.065, +0.455], +0.940 [+0.508, +1.372], +2.850 [+2.498, +3.202] | E21 | Mean paired difference and 95% paired t-interval, 10 seeds | At s = 0 the interval contains zero, as the negative control requires. The strength is a simulator assumption |
| P without and with adaptation, scorer | 10.467 (SD 0.862) and 8.640 (SD 0.739) | E22 | `measure_scorer.py`, 5 development seeds, s = 0.5, leave one seed out. Per seed with adaptation 9.13, 8.47, 9.53, 7.60, 8.47 | Lower on every seed. In each arm the scorer is trained on runs of the same arm |
| P without and with adaptation, scorer retrained on day 15 | 10.813 and 8.833 | E22 | Labels from the system's own inspections. Per seed with adaptation 9.00, 8.50, 9.60, 7.80, 9.27 | +0.193 over the frozen scorer, 95% interval [-0.25, +0.64] |
| Population AUC without and with adaptation | Scorer 0.965 and 0.955, churn rule 0.829 and 0.799 | E22 | Days 15 to 29 | |
| Load: time to store a tenfold day | 16,885 entries in 106.8 s, against 3,238 in 16.2 s without the burst | E23 | `run_loop.py`, seed 1001, 5 days, burst on day 2 | One laptop, two runs at the same time |
| Load: messages stored | 40,345 AIS, 167 compliance and 100 result messages published and stored, 0 quarantined | E23 | Row counts in PostgreSQL after the run | |
| Load: effect on the plan | Next plan decided in 0.4 s, catches 15, 13, 8, 10, 6 in both runs | E23 | Same | Churn rule |
| Late data: compliance rule | P 11.627 on time, 11.540 when 6 hours late | E24 | Seeds 1001 to 1005, s = 1. Per seed -0.100, -0.033, -0.433, -0.033, +0.167 | The scorer does not read this stream: 8.827 in both. It differs from E22's 8.640 because `--train-seeds` trains on all 30 days and `measure_scorer.py` on days 0 to 14 |
| Prompt injection: scorer and compliance rule | All 150 daily plans of each method identical with and without injection | E25 | Same seeds, 20% of hulls carry the injected remark | Neither method reads the remark as an instruction. The effect on the LLM agent was not measured |
| Model server down from day 15 | 15 of 15 days fell back on every seed, 30 of 30 plans delivered, P 8.827 | E26 | Same seeds, stub agent | Plans equal to the scorer's on every day |

## Local LLM on a laptop (our own measurement)

Free OpenAI-compatible servers used during development. They are not the final model or its serving stack.

| Claim | Value | Source | How it was measured | Caveat |
|---|---|---|---|---|
| Reasoning tokens before a one-word reply | 245 to 382 tokens | Our measurement, 3 calls | Qwen3-8B in LM Studio on a laptop with an RTX 5070 Ti (12 GB), prompt "Reply with exactly one word: ready.", `temperature=0`, token counts as reported by the server | Why `check_vllm.py` now asks for up to 1024 tokens |
| Time for that reply, model already loaded | About 3 s with reasoning on, 0.2 s and 2 completion tokens with `reasoning_effort=none` | Our measurement, 2 calls each | Same setup as the row above, wall time of the HTTP call | GPU timing |
| Tool-calling check, reasoning on | Passes both modes (named and unnamed) in 5 of 5 runs, about 20 s for both modes together | Our measurement, 5 runs | `scripts/llm/test_tool_calling.py --mode both` against Qwen3-8B in LM Studio, `temperature=0`, default 1024-token budget; in the unnamed mode it asked for `m=3`, in the named mode `m=5` | Toy shortlist of 5 hulls and two tools; a pass means the calls were well formed, not that the plan was good. Not the 14B candidate, not vLLM |
| Tool-calling check, `reasoning_effort=none` | Named mode passes, unnamed mode fails at step 2 in 3 of 3 runs, about 5 s for both modes | Our measurement, 3 runs | Same setup with `VLLM_REASONING_EFFORT=none`; in the unnamed mode the model called `get_shortlist` but then replied without calling `submit_inspection_plan` | With reasoning off, Qwen3-8B does not choose the second tool unprompted; the real agent would need reasoning on or an explicit instruction |
