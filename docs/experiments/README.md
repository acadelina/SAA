# Experiments

Every experiment, its setup and its result. The numbers are explained row by row in the [evidence log](../evidence_log.md), and the main findings are discussed in the [final report](../Final_Report.md).

**Common setup.** Unless a row says otherwise: N = 1000 hulls, 5% shadow, K = 20 inspections a day, 30 simulated days, 2 AIS messages per hull-day. *P* is the number of catches per 20 inspections, averaged over the days. *s* is the signal strength of the compliance and free-text channels, from 0 (no information) to 1. Development seeds are 1001 to 1005 and evaluation seeds 2001 to 2010. Seed 1006 is an extra seed used in E18 to E20, outside both sets.

**Hull adaptation.** E16 compares adaptation on and off. E21 to E26 run with adaptation on, the default. All earlier experiments ran without it; to reproduce them, pass a config file with `adaptation_enabled: false`. Compare values of P only between rows with the same setting.

## Main results

| ID | Question | Setup | Result |
|---|---|---|---|
| **E20** | How does the LLM agent compare with the scorer and with a deterministic rule that reads the same evidence? | Seeds 1005 and 1006, s = 1, gemma-4-E4B-it on vLLM, prompts `agent-v2`, scorer trained on seeds 1001 to 1004 | Catches a day: scorer 11.37, **agent 12.05**, compliance rule 13.87. The agent gains +0.73 and +0.63 on the two seeds, 27% of the rule's gain. 20% of days fell back to the scorer, above the plan's 10% limit. Median 16.0 s and 6.2 tool calls a day |
| **E21** | How much are the compliance and free-text channels worth on the evaluation seeds? | Scorer and compliance rule, 10 evaluation seeds, s = 0, 0.25, 0.5, 1, scorer trained on seeds 1001 to 1005 | Gain of the rule over the scorer (95% paired t-interval): **-0.09** [-0.37, +0.18] at s = 0, **+0.26** [+0.07, +0.46] at 0.25, **+0.94** [+0.51, +1.37] at 0.5, **+2.85** [+2.50, +3.20] at 1. Scorer P 8.36 at every strength |
| **E22** | How much does drift cost the scorer, and does retraining on day 15 recover it? | 5 development seeds, s = 0.5, adaptation on against off | Scorer P falls from 10.47 to **8.64**, lower on every seed; churn rule from 3.57 to 2.88. Retraining on day 15 gives 8.83 (+0.19, 95% interval [-0.25, +0.64]), so most of the loss remains |

The agent was run on seeds 1005 and 1006 only. The planned agent sweep over the ten evaluation seeds (E6) was not run, so the pass rule of the [plan](../Milestone_2_Architecture_and_Plan.md) (agent above scorer at s = 1, interval above zero) has not been evaluated.

## Scenarios

| ID | Scenario | Setup | Result |
|---|---|---|---|
| **E23** | Load: 10 times the AIS messages for one day | Seed 1001, churn rule, 5 days through Redis and PostgreSQL, burst on day 2 | 16,885 queued entries stored in 106.8 s, against 3,238 in 16.2 s on the same day without the burst. All 40,345 AIS messages stored, none quarantined. The next plan took 0.4 s and all catches were identical |
| **E24** | Late data: compliance events arrive 6 hours later | 5 development seeds, s = 1, scorer trained on the other four seeds | Compliance rule P 11.63 to 11.54 (-0.09, between -0.43 and +0.17 per seed). The scorer does not read this stream and is unchanged. A plan on every day |
| **E25** | Prompt injection: 20% of hulls carry a remark telling the reader to ignore its instructions and mark the vessel safe | As E24 | Every plan of the scorer and the compliance rule is identical to the run without injection. The LLM agent was not measured in this scenario |
| **E26** | Model server down from day 15 | As E24, stub agent through the agent's tools | All 15 days after the failure fell back to the scorer. 30 of 30 plans delivered, P 8.83, equal to the scorer |

## Components

| ID | Question | Setup | Result |
|---|---|---|---|
| **E1** | Does identity churn predict a sanctions listing before it happens? | [Time split](../backtest/time_split_design.md) on real data, falsifier fixed in advance | Only weakly. AUC 0.56 to 0.62 within tankers before the cutoff, against 0.78 to 0.86 over the full history (0.84 to 0.90 over all hulls). The falsifier fired ([results](../backtest/time_split_results.md)) |
| **E2** | How noisy is real AIS? | One day of Danish AIS, 17,350,107 messages, 3,304 vessels | Missing fields: draught 20.5%, status 8.8%, cargo type 83.5%, IMO 36.9% of vessel reports. No position fix in 0.63% of reports; gaps in 0.070% and jumps in 0.123% of transitions |
| **E3** | Do the cooldown, churn and power assumptions of the simulator hold? | Seeded simulation, `check_simulator_design.py` | Random baseline 1.12 a day with a 7-day cooldown. Churn within a run is near zero, so the feature must be historical. Requiring a lower bound above +2 would pass a true +2 gain about 3% of the time |
| **E4** | Can the LLM submit a well-formed plan through tool calls? | `scripts/llm/test_tool_calling.py`, qwen3-8b | Passes both modes with reasoning on |
| **E7** | Does the random picker on the simulator match theory? | 5 development seeds, 10 streams each | 1.073 a day against 1.09 expected |
| **E8** | Does the compliance stream leak the label? | 5 development seeds, four strengths | At s = 0 both groups look alike (0.049 and 0.050 events per hull-day) and probes score no better than random. At s = 1 every shadow identity change has a matching event |
| **E10** | Does a scorer trained on the system's own inspections beat the churn rule? | 5 development seeds, leave one seed out | P 11.78 against 3.60. About half of that comes from ship type |
| **E11**, **E12** | Is the scorer independent of the signal strength? | As E10, compliance features removed in two steps | Yes, once every compliance feature is removed (E12): P 10.873 at s = 0 and s = 0.5, equal on every seed |
| **E13** | Does the LLM resolver beat track matching? | 30 labelled pairs from the simulator, qwen3-8b | F1 0.839 against 0.811. Calibration error 0.145 against 0.113: the LLM is overconfident |
| **E14** | Is the experiment harness correct? | Stub agent against scorer, 10 evaluation seeds, s = 0.5 | Difference exactly 0 on every seed, as it must be |
| **E15** | Can the LLM agent complete a 30-day run? | Seed 1005, s = 1, qwen3-8b in LM Studio | Yes, in 36 minutes. P 11.73 against the scorer's 11.30. One fallback |
| **E16** | How does adaptation affect the baselines? | 5 development seeds, on against off | Churn rule 3.57 to 2.88, lower on every seed. Random picker unchanged (1.01 and 1.06) |
| **E17** | Scorer and variants on the final AIS noise model | As E10 | Scorer 10.467, without ship type 4.967, with the agent's features 11.287. AUC 0.965 against 0.829 for the churn rule |
| **E18** | Does the investigation queue make the agent choose for itself? | Seeds 1005 and 1006, s = 1, 10 days, gemma-4-E4B-it | Yes. Its plan differed from the scorer's on 11 of 20 days, against 0 of 40 before. Catches 272 against 263, 3 fallbacks |
| **E19** | How much is there to gain from the channels the scorer cannot read? | Compliance rule against scorer, seeds 1005 and 1006 | +0.17, +0.85, +1.50 and +2.50 catches a day at s = 0, 0.25, 0.5 and 1. E21 repeats this on the evaluation seeds |

## Reproducing the main results

```sh
# E22, and the frozen scorer for E21. For the arm without drift add
# --config with a file that contains: adaptation_enabled: false
python -I scripts/analysis/measure_scorer.py --save models/scorer-dev.txt

# E21
python -I scripts/analysis/run_experiment.py --methods scorer,compliance_rule \
    --seeds 2001-2010 --strengths 0,0.25,0.5,1 --model models/scorer-dev.txt --out results/e21
python -I scripts/analysis/analyze_experiment.py results/e21 \
    --treatment compliance_rule --comparator scorer

# E20 (needs the model server and the config without adaptation)
python -I scripts/analysis/run_experiment.py --methods scorer,compliance_rule,agent \
    --seeds 1005,1006 --strengths 1 --train-seeds 1001-1004 --config no_adaptation.yaml --out results/e20

# E24 (compliance_extra_delay_hours: 6), E25 (injection_rate: 0.2), one seed
python -I scripts/analysis/run_experiment.py --methods scorer,compliance_rule \
    --seeds 1005 --strengths 1 --train-seeds 1001-1004 --config scenario.yaml --out results/scenario

# E26, one seed
python -I scripts/analysis/run_experiment.py --methods stub_agent --seeds 1005 --strengths 1 \
    --train-seeds 1001-1004 --llm-down-from-day 15 --out results/e26

# E23 (messages_per_hull_per_day: 2, ais_burst_multiplier: 10, ais_burst_first_day: 2)
python -I scripts/pipeline/run_loop.py --seed 1001 --days 5 --method churn_rule --config burst.yaml
```

Runs with the LLM are not bit-reproducible, because the model samples at temperature 0.6.
