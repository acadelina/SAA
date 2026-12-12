# Evidence log

Every number the Milestone 2 plan relies on, with where it came from and what limits it. Sources are the pilot script, a repo script (committed in this repository, reproducible by anyone from the cited file), an external source, or "team count, unverified", meaning a figure reported by the team that has not been independently re-checked.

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
| Danish AIS one day, volume | 17,350,107 messages, 3,304 distinct MMSIs (all station types); 16,155,754 vessel reports from 3,050 hull-days | Repo script | `scripts/analysis/measure_danish_ais_noise.py` on the real day file `aisdk-2025-02-26.csv`; a vessel report is Class A or B, excluding SAR aircraft MMSIs (111MIDxxx), which this file labels Class A or B | The plan's prose names "10 Nov 2026," which is not a file that exists; the provider's archive only goes up to 26 Feb 2025 as of this run, so the latest real day was used instead. Close to the earlier unverified count (16.1M / 3,292), which this replaces. 0 rows failed to parse |
| Danish AIS missing fields | All records: draught 26.0%, navigational status 14.8%, cargo type 84.6%, IMO 41.2%. Vessel reports only: 20.5%, 8.8%, 83.5%, 36.9% | Repo script | Same script and file; draught/cargo type missing means the CSV field is blank, navigational status missing means "Unknown value", IMO missing means the literal string "Unknown" | Close to the earlier unverified count (28%, 17%, 83%, 42%), which this replaces; one day only, and the two bases (all records vs. vessel-only) are not interchangeable - base stations and aids to navigation never carry these fields |
| Danish AIS no-position-fix rate | 0.63% of vessel reports (101,625 of 16,155,754) | Repo script | Same script and file; latitude 91 (paired with longitude 0 in this file) is AIS's own "no position fix" sentinel, not a real position | New measurement; not in the plan's original claims. This is the rate the simulator's `ais_off_prob` (0.0063) is fitted to, as a residual per-message loss next to the gap model (decision D24). Naively treating latitude 91 as real briefly produced bogus multi-million-knot "jumps" on every transition in and out of it - excluded before computing gaps or jumps |
| Danish AIS gap rate | 0.070% of examined transitions (6,538 of 9,319,292) are more than 15 minutes apart; 0.040% per vessel report | Repo script | Same script and file; a transition is a pair of consecutive same-MMSI vessel reports with a fix and a later timestamp. 6,731,825 same-second pairs and 0 out-of-order pairs are not examined | The 15-minute threshold is this project's choice, not a measured value - the plan does not pin one down. Gaps count at any length (the first version of the script silently dropped intervals over six hours); only silences between two reports inside the day are seen, not ones running past midnight. Feeds the simulator's gap model through the gaps per hull-day and gap lengths below, not as a per-transition rate (decision D24) |
| Danish AIS gap lengths | 6,538 gaps: median 29.7 min, 90th percentile 135.6 min, 99th percentile 550.3 min, longest 1,207.1 min (20.1 h); mean 63.8 min | Repo script | Same script and file; percentiles by linear interpolation | One day, so no gap can be longer than the day; long silences are under-represented for that reason |
| Danish AIS gaps per hull-day | 1,218 of 3,050 hull-days have at least one gap; gaps per hull-day: median 0, 90th percentile 7, 99th percentile 19.5, most 32 | Repo script | Same script and file; a hull is an MMSI, its day the UTC date of the report | Per hull-day records are in the script's `--json` output |
| Danish AIS position jump rate | 0.123% of examined transitions (11,418 of 9,319,129) imply a speed above 60 knots; 0.071% per vessel report | Repo script | Same script and file; implied speed is great-circle distance divided by elapsed time; only intervals of at most six hours are checked | The 60-knot threshold is this project's choice ("clearly impossible for a ship"), not a measured physical bound. SAR aircraft labelled Class A or B (nine MMSIs in this file) produced 7,555 further "jumps" at their real flying speed before they were excluded |
| Danish AIS position jumps by interval and distance | 11,052 of the 11,418 jumps are over intervals of 5 s or less (8,557 at 1 s); 9,689 cover under 100 m and 276 more than 1 km | Repo script | Same script and file | Most measured jumps are GPS scatter at one-second timestamp resolution, not displaced positions. The simulator models only the jumps over 1 km (rows below, decision D26) |
| Danish AIS displaced-position rate | 263 displaced-position events per 9,319,129 examined transitions, 2.82e-5 per report | Repo script | Same script and file; a displaced position is a jump over 1 km, and a jump over 1 km straight back to where the previous one started is counted with it as one event (13 such returns among the 276 jumps over 1 km) | Sets the simulator's `position_jump_prob` (decision D26). The 1 km cut is this project's choice: it keeps GPS scatter out |
| Danish AIS displaced-position distances | 276 jumps over 1 km: median 26.9 km, 90th percentile 1,045 km, 99th percentile 6,607 km, longest 13,603 km; mean 515 km | Repo script | Same script and file; great-circle distance of the jump | Sets `position_jump_distance_quantiles_km` (14 quantile knots). The long tail is reports placed on the wrong side of the globe, not ships moving |
| AIS gap count model, fitted | Negative binomial per hull-day, mean 2.144, dispersion 0.218. Hull-days without a gap: 59.4% fitted against 60.1% measured; gaps per hull-day at the 90th and 99th percentiles: 7 and 23 fitted against 7 and 19.5 measured | Repo script | `scripts/analysis/fit_ais_noise_model.py` on the measurement JSON of the same day; mean is the sample mean, dispersion its maximum-likelihood value | Sets `ais_gap_mean_per_hull_day` and `ais_gap_count_dispersion` (decision D24). Hull-days are treated as independent, and the count as independent of the gap lengths |
| AIS gap length model, fitted | 14 quantile knots of the 6,538 measured gap lengths, from 15.0 min (0th percentile) through 29.7 (50th), 135.6 (90th) and 550.3 (99th) to 1,207 min (100th) | Repo script | Same fitting script; knots at the measured percentiles, interpolated linearly between them by the simulator | Sets `ais_gap_length_quantiles_minutes`. Cannot produce a gap longer than the longest measured one, nor one running past midnight |
| Danish shadow-tagged hulls per day | 11 to 19 per day | Team count, unverified | Hulls linked by IMO to a shadow tag | Not re-checked |
| Danish shadow-tagged hulls over two days | 28 hulls | Team count, unverified | Days 5 and 10 Nov 2026 combined | Not re-checked; days do not add to the daily range exactly |
| NOAA pilot day IMO matches | 203 hulls | Pilot script | IMO join between the NOAA file and OpenSanctions, 1 Jan 2023 | One day only |
| NOAA pilot day shadow-tagged matches | 26 hulls | Pilot script | Same join, restricted to shadow tags | One day only |
| NOAA shadow matches with a different MMSI | 25 of 26 hulls | Pilot script | Compared broadcast MMSI with the listed MMSI | Partly explained by time drift between the 2023 file and the current list |
| Age gap, NOAA pilot file to sanctions snapshot | About 3 years | External | January 2023 file against a 15 Nov 2026 snapshot | Uses the snapshot date, not the date each designation was made |

## Simulator design checks (our own computation, not data)

These come from `scripts/analysis/check_simulator_design.py`, which is in the repo and reproducible, except the two AIS gap rows, which come from the simulator itself through `tests/test_simulator_noise.py`.

| Claim | Value | Source | How it was measured | Caveat |
|---|---|---|---|---|
| Random picker, 30-day mean, 7-day clean cooldown | 1.12 catches per day | Our Monte Carlo, 200 seeded runs | Uniform pick over eligible hulls, removal plus warm-start replacement | Simulator assumption, not data |
| Random picker, 30-day mean, 30-day clean cooldown | 1.43 catches per day | Same script | Same, cooldown set to 30 | A 30-day cooldown pushes the eligible shadow share to about 10.8% by day 30, which is why it was dropped |
| New MMSIs per shadow hull in 30 days at 0.65 per year | 0.053 per hull, 2.7 across the fleet | Arithmetic on the measured annual rate | 0.65 / 365 * 30, times 50 hulls | Within-run churn is too small to be a feature |
| Change in that count from the x0.30 adaptation | 1.9 events across the fleet | Arithmetic | 0.70 * 2.67 | Why adaptation acts on visible history, not the future rate |
| Pass rate of "lower 95% bound at or above +2", true gain +2 | 0.026 | Our simulation, 20,000 draws | Paired t with 10 seeds | The reason the success rule changed |
| Pass rate, true gain +2.5, SD 1.0 | 0.30 | Same | Same | 80% power needs about 34 seeds |
| Simulated AIS gap lengths, default config | 29.2, 130.8 and 536.3 min at the 50th, 90th and 99th percentiles, against 29.7, 135.6 and 550.3 measured; 2.00 gaps per hull-day against 2.14; 60.0% of hull-days without a gap against 60.1% | Our simulation, `tests/test_simulator_noise.py` | 20,000 hull-days (1,000 hulls, 20 days) at seed 1001; 40,068 gaps | Gaps that no longer fit in the day are dropped, about 5% of drawn gaps and the longer ones, which is why the simulated figures sit slightly low (decision D25) |
| Share of simulated gaps that hide at least one message | About 43% at 20 messages per hull-day | Our computation, same 20,000 hull-days | Chance that at least one of 20 uniformly placed messages falls in the gap, averaged over gaps | The rest are shorter than the spacing of the simulated messages and remove nothing, as a 30-minute outage would to a receiver sampling that coarsely (decision D24) |
| Implied AUC of the churn rule's 12.5 of 20 at 5% prevalence | About 0.89 | Our binormal approximation | Equal-variance binormal, precision@20 at 5% prevalence | An approximation with a distributional assumption, not a measurement. The measured AUC of 0.84 implies about 9.5 of 20. The discrepancy with 12.5 is unresolved |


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

## Local LLM stand-ins (our own measurement, not the real serving stack)

Free OpenAI-compatible servers used to develop against before the vLLM GPU pod of Section 4 exists. LM Studio is not vLLM and none of these models is a 14B candidate, so these figures say nothing about the real model's speed or quality. Setup in the "Local LLM (vLLM)" section of the README.

| Claim | Value | Source | How it was measured | Caveat |
|---|---|---|---|---|
| Generation speed without a GPU | About 3 to 4 tokens per second | Team count, unverified | Reported in PR #6: Qwen2.5-3B and Qwen3.5-4B in LM Studio on laptop A, an Intel Core i5-8350U with no GPU, CPU only | Not re-checked; one laptop; LM Studio's runtime with quantized weights, not vLLM |
| Model load time without a GPU | 11 to 25 s | Team count, unverified | Reported in PR #6: loading a model in LM Studio on laptop A | Not re-checked; same laptop |
| Reasoning share of a thinking model's reply | 187 of 200 generated tokens, 56 s for one sentence | Team count, unverified | Reported in PR #6: Qwen3.5-4B in LM Studio on laptop A, reasoning left on | Not re-checked; one prompt; `reasoning_effort=none` removes it |
| Reasoning tokens before a one-word reply | 245 to 382 tokens | Our measurement, 3 calls | Qwen3-8B in LM Studio on laptop B, an Intel Core i9-13900HX with an RTX 5070 Ti Laptop GPU (12 GB), prompt "Reply with exactly one word: ready.", `temperature=0`, token counts as reported by the server | Why `check_vllm.py` now asks for up to 1024 tokens; laptop B has a GPU, unlike laptop A |
| Time for that reply, model already loaded | About 3 s with reasoning on, 0.2 s and 2 completion tokens with `reasoning_effort=none` | Our measurement, 2 calls each | Same setup as the row above, wall time of the HTTP call | GPU timing; says nothing about the CPU-only laptop A |
