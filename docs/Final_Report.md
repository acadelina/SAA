# Shifting Hulls: Budgeted Inspection of a Fleet that Changes its Identity

**Final report** · AI for Connected Industries · Anda Chiorean, Adelina Acsinte, Mocan Sergiu · December 2026

## Abstract

Ships that carry sanctioned oil avoid detection by changing their name, flag and radio identity. An inspection office can check only a few vessels a day and must decide which ones. We built a system that makes this decision once per simulated day: it chooses 20 of 1000 vessels from two live data streams and gives a reason for each. A gradient-boosted scorer ranks the vessels, and a local language model agent investigates them through a small set of tools and submits the plan. A validator checks every plan and falls back to the scorer when the plan is invalid or the model is unavailable.

On ten evaluation seeds the scorer catches 8.36 shadow vessels per 20 inspections, where random choice catches about 1 on the development seeds. A deterministic rule that also reads compliance events and registry remarks gains up to 2.85 more catches a day, and gains nothing when those channels carry no information. The language model agent was measured on two separate seeds at the strongest signal. It catches 12.05 a day against the scorer's 11.37, about 27% of what the rule gains there. On 20% of days its plan was invalid and the scorer's plan was used. When the fleet adapts to inspections, the scorer loses 17% of its catches, and retraining recovers little of the loss.

## 1. Problem

A ship's hull keeps one IMO number for life, but its name, flag and MMSI (the number its AIS transponder broadcasts) can change. One tanker appeared between 2012 and 2026 under 10 MMSIs, 7 names and 8 flags. A system that follows the MMSI sees ten ships.

The question the system answers every day is: *out of N vessels, which K should be inspected today?* Three things make it hard:

- **Limited budget.** Only K = 20 of N = 1000 vessels can be inspected, and 5% of the fleet is shadow.
- **Incomplete feedback.** The office learns the truth only about the vessels it inspects.
- **An opponent that reacts.** Vessels that are not caught adapt after others are.

## 2. Data

**Real data** was used to set the simulator's parameters and to test the main signal:

- *Danish AIS*, one day, 17.35 million messages from 3,304 vessels. It gives the rates of missing fields, lost position fixes, gaps and position jumps.
- *Global Fishing Watch and OpenSanctions*, 182 listed tankers and 766 comparison vessels. A backtest on this data asked whether identity changes predict a sanctions listing before it happens. Within tankers the answer is only weakly: AUC 0.56 to 0.62 before the cutoff date, against 0.78 to 0.86 over the full history ([backtest](backtest/time_split_results.md)). Identity changes are therefore treated as one feature among several, and not as a sufficient rule.

**Simulated data** drives the daily loop, because no public data set contains inspection outcomes. The simulator produces AIS messages with the measured noise, delayed and incomplete compliance events with free-text remarks, and inspection results. The information carried by the compliance and text channels is controlled by one signal strength *s* between 0 and 1. The [simulator rules](specs/simulation_rules.md) define it in full.

## 3. System

<p align="center"><img src="diagrams/architecture.png" alt="System architecture" width="720"></p>

**Ingestion.** Messages arrive through Redis Streams. A consumer validates each one, stores it in PostgreSQL and moves invalid messages to a quarantine table. The feature service builds one identity timeline per hull, using only data published before the day being planned.

**Risk scorer.** A LightGBM model on ten AIS features, such as the number of MMSIs and flags, the length of the history and recent silence. It is trained only on the outcomes of the system's own inspections on development seeds, as a real office would have to do.

**Identity resolver.** Decides whether several identity records belong to one hull, with a confidence. It uses the language model.

**Decision agent.** gemma-4-E4B-it, served by vLLM on one H100 GPU. It works only through six tools of an MCP server: the scorer's shortlist, a queue of hulls worth investigating, a hull's identity timeline, its compliance events, the resolver, and the submission of the plan. It has 12 tool calls and 600 seconds a day, and the last call is reserved for the submission.

**Plan validator.** A plan is accepted only if it names exactly K distinct, known hulls that may be inspected that day. Otherwise the scorer's top K is executed. The language model can therefore never exceed the budget or stop the daily cycle.

**API and dashboard.** A FastAPI service shows each plan with its reasons and outcomes, the history of any hull, and the metrics per method.

## 4. Evaluation method

- **Metric.** *P*, the shadow hulls caught per 20 inspections, averaged over 30 days. A caught hull leaves the fleet, so no hull is counted twice.
- **Paired comparison.** Every method runs on the same seeds with the same fleet and random draws. We report the mean paired difference with a 95% t-interval.
- **Separated seeds.** Seeds 1001 to 1005 are for training and development and seeds 2001 to 2010 for evaluation. The code refuses to score a seed with a scorer trained on it.
- **Negative control.** At s = 0 the extra channels carry no information, so a method that reads them must not beat the scorer.

The methods are random choice, a churn rule (most MMSIs first), the scorer, a **compliance rule** and the agent. The compliance rule adds the evidence in compliance events and remarks, together with unusual churn and silence, to the scorer's score with a fixed formula. It shows how much that evidence is worth without a language model.

The load test runs through Redis and PostgreSQL. All other reported runs use the same components in one process.

## 5. Results

### 5.1 Value of the compliance and text channels

Ten evaluation seeds, 30 days, adaptation on (experiment E21):

| Signal strength *s* | Scorer P | Compliance rule P | Gain | 95% interval |
|---|---|---|---|---|
| 0 | 8.36 | 8.27 | -0.09 | -0.37 to +0.18 |
| 0.25 | 8.36 | 8.62 | +0.26 | +0.07 to +0.46 |
| 0.5 | 8.36 | 9.30 | +0.94 | +0.51 to +1.37 |
| 1 | 8.36 | 11.21 | **+2.85** | +2.50 to +3.20 |

The negative control holds: there is no gain at s = 0. The gain then grows with the information in the channels.

### 5.2 The language model agent

Seeds 1005 and 1006, 30 days, s = 1, without adaptation (experiment E20). Seed 1006 is an extra seed outside both sets:

| Method | Catches a day | Precision | Days that fell back |
|---|---|---|---|
| Scorer | 11.37 | 0.568 | – |
| **Agent** | **12.05** | 0.603 | 20% |
| Compliance rule | 13.87 | 0.693 | – |

The agent beats the scorer on both seeds (+0.73 and +0.63) and reaches about 27% of the rule's gain. It needs a median of 16 seconds and 6.2 tool calls a day. On 12 of the 60 days its plan was invalid because of a repeated hull, a truncated IMO number or a missing item, and the scorer's plan was used instead. The plan set a limit of 10% for this rate, so by our own rule the agent is not yet reliable enough.

For this task, a fixed rule over the same evidence is better than a small language model. The agent adds a written reason for every inspection and can look into individual hulls, but copying 20 identifiers exactly is a weak point of a model of this size.

### 5.3 Drift

After a catch, some of the remaining shadow hulls go silent more often, and some newcomers enter with a shortened history. Five development seeds, s = 0.5 (experiment E22):

| Method | Without adaptation | With adaptation |
|---|---|---|
| Random | 1.01 | 1.06 |
| Churn rule | 3.57 | 2.88 |
| Scorer | 10.47 | 8.64 |
| Scorer retrained on day 15 | 10.81 | 8.83 |

The scorer loses 1.83 catches a day, on every seed. Retraining on day 15 with the system's own inspection results adds 0.19 (95% interval -0.25 to +0.64), which is not distinguishable from zero. A likely reason is that adapted hulls look more like ordinary vessels, so newer labels cannot bring the lost signal back.

### 5.4 Failure scenarios

| Scenario | Result |
|---|---|
| **Load:** ten times the AIS messages for one day | All 40,345 AIS messages of the five-day run stored. The backlog took 107 s to process instead of 16 s, and the next plan and all catches were unchanged |
| **Late data:** compliance events 6 hours late | The compliance rule drops from 11.63 to 11.54. A plan was delivered every day |
| **Model server down** from day 15 (simulated failure, stub agent) | Every affected day fell back to the scorer. 30 of 30 plans delivered |
| **Prompt injection:** 20% of hulls carry a hostile remark | Plans of the scorer and the compliance rule are identical. The validator bounds what the agent could do; the effect on the agent's choices was not measured |

### 5.5 Resolver

On 30 labelled pairs from the simulator, the language model reaches an F1 of 0.839 against 0.811 for track matching. It is overconfident: its calibration error is 0.145 against 0.113. This was measured with qwen3-8b, the model used during development.

## 6. Limitations

- **Agent evaluation.** The agent was run on two seeds at one signal strength and without adaptation. The planned comparison on the ten evaluation seeds was not run, so its gain over the scorer has no confidence interval and the pass rule of the plan was not evaluated. The result counts fallback days as they were executed; a result on valid plans only is not reported.
- **Simulation.** The strength of the compliance and text channels is an assumption, not a measurement. The results show how the methods behave at each strength and do not predict catches in a real port.
- **Ship type.** About half of the scorer's catches depend on knowing that a vessel is a tanker (P 4.97 without that feature, 10.47 with it).
- **Resolver.** It was tested on simulated pairs, where a hull usually keeps its name. It was not tested on real AIS records.
- **Evaluation seed 2001.** The first agent prompt was adjusted after a three-day trial on this seed. No agent result is reported on it. The scorer and the compliance rule do not use the prompt.
- **Newcomers.** In E21 the scorer caught 60% of the shadow replacements that entered on the day they entered, because a newcomer arrives with its identity history already visible.

## 7. Conclusion

The system closes the full loop from raw messages to an explained daily plan and back, and it delivered a plan in every failure scenario. The gradient-boosted scorer does most of the work, and evidence from compliance events and registry remarks adds a clear and controlled gain. The language model agent uses part of that evidence and explains its choices, but a simple rule uses it better. The drift results show that an adapting fleet is the harder problem, and that retraining on inspection results alone is not enough to follow it.

## References

The references are listed in the [architecture and implementation plan](Milestone_2_Architecture_and_Plan.md#references). Every number in this report is traced to its source in the [evidence log](evidence_log.md), and every experiment is described in the [experiments page](experiments/README.md).
