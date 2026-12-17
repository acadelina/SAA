# Evidence log

Every number the Milestone 2 plan relies on, with where it came from and what limits it. Sources are the pilot script, an external source, or "team count, unverified", meaning a figure reported by the team that has not been independently re-checked.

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

## Simulator design checks (our own computation, not data)

These come from `scripts/analysis/check_simulator_design.py`, which is in the repo and reproducible.

| Claim | Value | Source | How it was measured | Caveat |
|---|---|---|---|---|
| Random picker, 30-day mean, 7-day clean cooldown | 1.12 catches per day | Our Monte Carlo, 200 seeded runs | Uniform pick over eligible hulls, removal plus warm-start replacement | Simulator assumption, not data |
| Random picker, 30-day mean, 30-day clean cooldown | 1.43 catches per day | Same script | Same, cooldown set to 30 | A 30-day cooldown pushes the eligible shadow share to about 10.8% by day 30, which is why it was dropped |
| New MMSIs per shadow hull in 30 days at 0.65 per year | 0.053 per hull, 2.7 across the fleet | Arithmetic on the measured annual rate | 0.65 / 365 * 30, times 50 hulls | Within-run churn is too small to be a feature |
| Change in that count from the x0.30 adaptation | 1.9 events across the fleet | Arithmetic | 0.70 * 2.67 | Why adaptation acts on visible history, not the future rate |
| Pass rate of "lower 95% bound at or above +2", true gain +2 | 0.026 | Our simulation, 20,000 draws | Paired t with 10 seeds | The reason the success rule changed |
| Pass rate, true gain +2.5, SD 1.0 | 0.30 | Same | Same | 80% power needs about 34 seeds |
| Implied AUC of the churn rule's 12.5 of 20 at 5% prevalence | About 0.89 | Our binormal approximation, checked against the [time split backtest](backtest/time_split_results.md#where-the-pilot-figure-comes-from) | Equal-variance binormal, precision@20 at 5% prevalence; compared with the backtest's full-history AUCs, no cutoff | Consistent with the 0.84, not a contradiction. Over each hull's full identity history the MMSI count (`n_mmsi`) scores 0.901 overall and 0.862 within tankers, close to the 0.89 implied by 12.5. The 0.84 and 0.77 are reproduced by the per-year rate (`mmsi_rate`: 0.840 overall, 0.776 within tankers), which at this setting implies about 9.5 of 20. Both pilot figures are retrospective full-history numbers, one for the count and one for the rate. Caveats: the backtest cohort (182 positives, 766 controls) is not the pilot's (149 per side), so the match is descriptive; and the binormal step is still an approximation with a distributional assumption |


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

## Local LLM stand-ins (our own measurement, not the real serving stack)

Free OpenAI-compatible servers used to develop against before the vLLM GPU pod of Section 4 exists. LM Studio is not vLLM and none of these models is a 14B candidate, so these figures say nothing about the real model's speed or quality. Setup in the "Local LLM (vLLM)" section of the README.

| Claim | Value | Source | How it was measured | Caveat |
|---|---|---|---|---|
| Generation speed without a GPU | About 3 to 4 tokens per second | Team count, unverified | Reported in PR #6: Qwen2.5-3B and Qwen3.5-4B in LM Studio on laptop A, an Intel Core i5-8350U with no GPU, CPU only | Not re-checked; one laptop; LM Studio's runtime with quantized weights, not vLLM |
| Model load time without a GPU | 11 to 25 s | Team count, unverified | Reported in PR #6: loading a model in LM Studio on laptop A | Not re-checked; same laptop |
| Reasoning share of a thinking model's reply | 187 of 200 generated tokens, 56 s for one sentence | Team count, unverified | Reported in PR #6: Qwen3.5-4B in LM Studio on laptop A, reasoning left on | Not re-checked; one prompt; `reasoning_effort=none` removes it |
| Reasoning tokens before a one-word reply | 245 to 382 tokens | Our measurement, 3 calls | Qwen3-8B in LM Studio on laptop B, an Intel Core i9-13900HX with an RTX 5070 Ti Laptop GPU (12 GB), prompt "Reply with exactly one word: ready.", `temperature=0`, token counts as reported by the server | Why `check_vllm.py` now asks for up to 1024 tokens; laptop B has a GPU, unlike laptop A |
| Time for that reply, model already loaded | About 3 s with reasoning on, 0.2 s and 2 completion tokens with `reasoning_effort=none` | Our measurement, 2 calls each | Same setup as the row above, wall time of the HTTP call | GPU timing; says nothing about the CPU-only laptop A |
