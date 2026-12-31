# Shifting Hulls

A budgeted decision agent for a fleet that changes its identity.
AI for Connected Industries · Anda Chiorean, Adelina Acsinte, Mocan Sergiu

A simulated port-state-control office: every simulated day, a local LLM agent chooses which K of N vessels to inspect, using AIS-like and compliance event streams, a gradient-boosted risk scorer and an LLM identity resolver.

## Documents

| Milestone | Document |
|---|---|
| 1 · RFC | [docs/Shifting_Hulls_RFC.pdf](docs/Shifting_Hulls_RFC.pdf) |
| 2 · Architecture and implementation plan | [docs/Milestone_2_Architecture_and_Plan.md](docs/Milestone_2_Architecture_and_Plan.md) |
| Simulator rules (catch, adaptation, seeds) | [docs/specs/simulation_rules.md](docs/specs/simulation_rules.md) |
| Time split backtest of the churn signal (design, results, data) | [docs/backtest/](docs/backtest/) |
| Source of every number in the plan | [docs/evidence_log.md](docs/evidence_log.md) |
| Every experiment run, with its design and outcome | [docs/experiments/](docs/experiments/README.md) |
| Decisions and why they were taken | [docs/decisions.md](docs/decisions.md) |
| Where the project stands against the plan | [docs/status.md](docs/status.md) |
| How we work (branches, commits, what never to commit) | [docs/team_workflow.md](docs/team_workflow.md) |

Diagram sources (Mermaid) are in [docs/diagrams/](docs/diagrams/). To re-render one:

```
npx -y @mermaid-js/mermaid-cli@11.4.2 -i docs/diagrams/architecture.mmd -o docs/diagrams/architecture.png -s 2 -b white
```

## Development
Requires Python 3.11+ and Docker.
```sh
cp .env.example .env
make install          # add PYTHON=python3.11 if python3 is older
make test             # unit tests, no Docker needed
make lint             # ruff and mypy
make up               # Redis and PostgreSQL, bound to 127.0.0.1
make db-init          # apply sql/001_init.sql (also runs on first start)
make down
```
Run the consumer with local settings:
```sh
set -a; . ./.env; set +a
.venv/bin/python -m shifting_hulls.consumer
```
The ingestion consumer runs on the host, not as a Compose service. Compose starts only the two stateful services, Redis and PostgreSQL. The consumer is a small synchronous process whose logs are most useful in the terminal, and a host process is easier to restart and inspect while the pipeline is being built. It retries the initial PostgreSQL connection and Redis reads with backoff, uses socket timeouts, and handles SIGTERM by finishing the current record and stopping; unacknowledged messages stay in the Redis pending list for the next start. `CONSUMER_MIN_IDLE_MS` (default 60000) and `CONSUMER_PENDING_WARN_S` (default 300) control stale-entry recovery and the pending-age warning.

Run Simulator v1 (fleet and AIS stream only; see `docs/specs/simulation_rules.md`) to publish simulated AIS messages for the consumer above to pick up:
```sh
set -a; . ./.env; set +a
.venv/bin/python -m shifting_hulls.simulator --seed 2001 --days 30
```
`--seed` should be one of the development seeds (1001-1005) or evaluation seeds (2001-2010) fixed in `docs/specs/simulation_rules.md` Section 6.1. `--config` points at a YAML file like `config/simulator.yaml`; omitting it uses the same defaults as that file. `--redis-url` defaults to `$REDIS_URL`. Before day 0 the simulator publishes each hull's warm-start identity history, dated in the past, so the churn baseline has something to rank on from the first day; `--no-history` skips it. This command publishes the AIS stream only, with no inspections; the three-stream loop below adds the compliance and inspection-result streams and the daily decision.

Once AIS data for a day has reached `clean_ais`, turn it into a logged plan - Week 2's thin vertical slice:
```sh
set -a; . ./.env; set +a
.venv/bin/python -I scripts/pipeline/run_day.py --day 0 --budget 20
```
This ranks hulls with the churn-rule baseline (`shifting_hulls.baselines`), kept as the reference row (`--method scorer --model ...` uses the risk scorer instead, see below), and writes its top-K eligible hulls to the `plans`/`plan_items` tables. Eligibility comes from what the system has stored for earlier days: a caught hull (a `shadow` outcome in `clean_results`) has left the fleet, a clean hull is on cooldown for 7 days, and a hull with no `clean_ais` rows in the 3 days before the plan's day is treated as having left. The plan goes through the plan validator first (see below); `plans.status` says whether it was `accepted`, or `rejected` and replaced by a `fallback`. If fewer than K eligible hulls are known the fallback is stored as `short`, nothing is executed and the script exits with status 1. `--config` takes K and the cooldown from a simulator config. Rerunning the same `--day` is safe when nothing changed: it writes the same plan ids and does not duplicate rows. If the inputs changed since the first run and the plan would differ, it fails with `PlanConflict` instead of leaving two plans for the day.

### Inspections, catches and cooldown

The rules of `docs/specs/simulation_rules.md` Section 1 live in `shifting_hulls.simulator_world.SimulatedWorld`. Each simulated day runs `start_day(d)` (replacements enter and their warm-start history is returned, to publish before the decision), `inspect(d, imos, plan_id)` (exactly K hulls, one `InspectionResult` each, `shadow` or `clean`), `generate_ais(d)` and `end_day(d)` (caught hulls leave and stop sending AIS; a warm-started replacement shadow hull enters before the decision on day d + 1). A clean hull inspected on day d is eligible again from day d + 7. With `clean_turnover: matched` (the default, proposed in spec 1.2 and D15, awaiting team approval) each catch also retires 19 random clean hulls, which stop sending AIS at once, and as many warm-started new clean hulls enter with the replacement, so hulls new to the data are shadow at the fleet's 5% base rate rather than always; `none` is the old behaviour, for sensitivity runs. The settings are `inspection_budget`, `caught_shadow_action` (only `remove_and_replace`), `replacement_delay_days`, `clean_cooldown_days` and `clean_turnover` in `config/simulator.yaml`.

The running system never reads the simulator's labels. The plan validator, `shifting_hulls.plan_validator.decide_plan`, works from the system's own inspection outcomes and the MMSI-to-IMO links it has seen in AIS. It rejects a plan that does not have exactly K items, names an unknown hull, a caught hull, a hull on cooldown or a hull silent in AIS for 3 days, or names one hull twice (also under two MMSIs), and falls back to the scorer's top-K over eligible hulls. A retired clean hull named before its silence shows is inspected by the simulator as `clean` and uses the slot (D12). `run_day.py`, `run_loop.py`, `StreamSystem` and the agent's `submit_inspection_plan` tool all call it.

Measure the random baseline on the simulator, with the daily counts the spec asks to log (eligible hulls, eligible shadow hulls, `active_shadow_count`, catches):
```sh
.venv/bin/python -I scripts/analysis/measure_random_baseline.py --streams 10
.venv/bin/python -I scripts/analysis/measure_random_baseline.py --seeds 1001 --daily
```
It runs the simulator, the random picker and the validator in one process (`shifting_hulls.closed_loop`), with no Redis or database, and should agree with `scripts/analysis/check_simulator_design.py`: about 1.09 catches per day at a 7-day cooldown with matched turnover (1.073 over the 50 development-seed runs above), and 1.12 without it (1.126). These figures are from before hull adaptation (E7); reproduce them with `--config` pointing to a config that sets `adaptation_enabled: false`.

Hull adaptation, the drift of `docs/specs/simulation_rules.md` Section 3, is on by default (`adaptation_enabled: true`, proposed in D35). After a day with a catch, each uncaught shadow hull adapts with probability 0.20 and from two days later is twice as likely to go dark on a given day; a shadow newcomer may enter adapted and then shows only about 30% of its prior MMSIs; at most 80% of the active shadow fleet is adapted at once. The running system is never told; the hidden daily counts gain `adapted_hulls` for the evaluation. Set `adaptation_enabled: false` in the config for the "off" arm. The drift is measured on the development seeds, on and off, by `python -I scripts/analysis/measure_adaptation.py` (E16, in process, a few minutes).

### The three-stream loop

`scripts/pipeline/run_loop.py` runs the closed loop for D days over all three streams: AIS (`ais`), compliance events (`compliance`: listings, port-state detentions and registry changes with their notes) and inspection results (`results`, one per inspected hull per day). Before each day's decision it drains the streams into PostgreSQL with an in-process consumer, then plans from the database only, with data from before the day, exactly as `run_day.py` does, and sends the plan back to the simulator (`shifting_hulls.simulator_loop.run_streams`):
```sh
set -a; . ./.env; set +a
.venv/bin/python -I scripts/pipeline/run_loop.py --seed 1001 --days 30 --method churn_rule
```
Each day's newcomers (shadow replacements and clean newcomers) have their warm-start history published before the decision, the plan's eligibility comes from stored results and AIS liveness, and every batch goes out in an order fixed by its content, so the stream order reveals no label. A day with fewer than K eligible hulls known is logged as a `short` plan and inspects nothing; the run carries on and the script prints which days were skipped. `--method random` uses the random picker instead; `--method scorer`, `stub_agent` and `agent` (with `--model`) plan with the risk scorer, the stub agent and the LLM agent (see below). `--config` takes a simulator YAML; its compliance block sets the event rates and delays, and `text_signal` and `coupling_signal` set the two signal strengths of `docs/specs/simulation_rules.md` Section 4 (0, 0.25, 0.5 or 1; default 0.5). Every compliance rate is an assumption, listed in `docs/evidence_log.md`. Do not run a separate consumer on the same Redis at the same time.

The tables have no column for the seed, so each run needs an empty PostgreSQL database and empty Redis streams, and the script refuses to start otherwise. To produce several seeds, give each its own database and Redis database index:
```sh
set -a; . ./.env; set +a
for seed in 1001 1002 1003 1004 1005; do
  db="shifting_hulls_$seed"
  docker compose exec -T postgres sh -c "createdb -U \"\$POSTGRES_USER\" $db"
  docker compose exec -T postgres sh -c "psql -U \"\$POSTGRES_USER\" -d $db" < sql/001_init.sql
  .venv/bin/python -I scripts/pipeline/run_loop.py --seed "$seed" --days 30 --method random \
    --database-url "postgresql://$POSTGRES_USER:$POSTGRES_PASSWORD@127.0.0.1:${POSTGRES_PORT:-5432}/$db" \
    --redis-url "redis://127.0.0.1:${REDIS_PORT:-6379}/$((seed - 1000))"
done
```
A default run publishes about 20 AIS messages per hull per day, so 30 days at N = 1000 is roughly 600,000 messages, each stored in its own transaction; a config with a lower `messages_per_hull_per_day` is much faster when AIS volume does not matter. What the compliance stream reveals at each strength is measured by `python -I scripts/analysis/measure_compliance_stream.py` (E8, in-process, no database).

### Feature service and risk scorer

`shifting_hulls.features` builds per-hull features as of the start of a day from data published before it: identity churn, AIS silences, ship type and compliance event counts and recency (D27). The scorer uses the AIS features only: text hints and every compliance feature are computed for the agent, and spec 4.1 reserves those channels for it. `load_features(conn, day)` computes them from `clean_ais` and `clean_compliance`; `StreamFeatureStore` computes the same features in process from the published stream records, and an integration test checks they are equal. The risk scorer (`shifting_hulls.scorer`, LightGBM) is trained only on the system's own inspection outcomes joined with the features each plan was made from (selective labels, D28). The split by time and by seed is checked in code, and a scorer refuses to score a seed it was trained on (D29). `tests/test_scorer_leakage.py` shows that the simulator's hidden labels cannot reach training.

Train the scorer on the development seeds, measure it against the churn rule and the random picker (E10 to E12), and save the frozen scorer for the evaluation seeds:
```sh
.venv/bin/python -I scripts/analysis/measure_scorer.py --save models/scorer-dev.txt
```
It runs in process with 2 AIS messages per hull-day by default (`--messages 20` for the configured rate) and takes a few minutes. Then plan with it from the database, for one day or for a whole run; `--retrain-day 15` gives the drift condition, which retrains the scorer on day 15 on its own outcomes:
```sh
.venv/bin/python -I scripts/pipeline/run_day.py --day 3 --method scorer --model models/scorer-dev.txt
.venv/bin/python -I scripts/pipeline/run_loop.py --seed 2001 --method scorer --model models/scorer-dev.txt
```
`models/` is not committed. The churn rule stays available as `--method churn_rule`, as the reference row.

Integration tests exercise the real PostgreSQL and Redis through an isolated Docker Compose project. They use a unique project name and free host ports (override with `IT_REDIS_PORT` and `IT_POSTGRES_PORT`), apply `sql/001_init.sql`, and remove their containers and volumes when they finish:
```sh
make test-integration
```

Every pull request runs `make install`, `make lint`, `make test` and `make test-integration` in CI (`.github/workflows/ci.yml`), so a red check means one of those failed on a clean machine.

The churn backtest in `docs/backtest/` needs two external exports and a Global Fishing Watch token, all of which stay out of the repository. Its unit tests run as part of `make test` and need neither. See [docs/backtest/data_access.md](docs/backtest/data_access.md) for the setup; once the data is in place:
```sh
python -I scripts/backtest/run.py cohort --data-dir data/opensanctions
python -I scripts/backtest/run.py fetch  --work work --cohort work/cohort.json
make backtest
```

Danish AIS noise (missing fields, no-fix rate, gaps and gap lengths, position jumps - see `docs/evidence_log.md`) is measured from a real day file, which also stays out of the repository (`data/` is gitignored). List what the provider actually has before picking a day - real files lag the plan's placeholder dates:
```sh
curl "http://aisdata.ais.dk.s3.eu-central-1.amazonaws.com/?list-type=2&prefix=2025" | grep -o '<Key>[^<]*</Key>'
curl -o data/danish_ais/aisdk-<date>.zip "http://aisdata.ais.dk.s3.eu-central-1.amazonaws.com/<year>/aisdk-<date>.zip"
unzip data/danish_ais/aisdk-<date>.zip -d data/danish_ais/
python -I scripts/analysis/measure_danish_ais_noise.py data/danish_ais/aisdk-<date>.csv --json data/danish_ais/noise-<date>.json
python -I scripts/analysis/fit_ais_noise_model.py data/danish_ais/noise-<date>.json
```
One day is ~550-600 MB zipped, ~3 GB unzipped, and takes several minutes to process (one single pass over 16-17 million rows). The text summary goes to stdout; `--json` (optional) also writes every number plus the sorted gap lengths, jump distances and one record per hull-day. `fit_ais_noise_model.py` reads that JSON in about a second and prints the simulator's AIS noise parameters (gap count and lengths, displaced-position rate and distances, `ais_off_prob`) ready to paste into `config/simulator.yaml`, followed by checks against the measurement; decisions D24 to D26 explain the model. The fit needs JSON written by the current measurement script, which records displaced positions and jump distances: JSON from an earlier version (before issue #14) lacks those fields and is refused with a message naming them, so re-run the measurement first.

### Agent tools (MCP) and the stub agent

The decision agent reads and acts only through an MCP tool server (`shifting_hulls.mcp_server`, official MCP Python SDK), built for one day from that day's view of the data (`shifting_hulls.agent_tools.DayView`: features, the risk scorer's ranking, eligibility, identity links, AIS and compliance aggregates, all from data published before the day). The five tools of plan Section 3.2, plus the exploration queue of D36:

| Tool | Returns |
|---|---|
| `get_shortlist(m=60, eligible_only=false)` | The top-m hulls by risk score (m from 1 to N), each with its rank, score, whether it is eligible today (or why not) and all its features, the agent-only text and compliance ones included; with `eligible_only`, only the hulls that may be inspected today (after a few days the top of the ranking is mostly caught hulls) |
| `get_investigation_queue(n=10)` | The eligible hulls most worth a closer look, best first: the scorer's rank mixed with the evidence it cannot see (compliance, remarks, churn, silence) and with how often the hull was already looked at today. Each entry carries its priority and the reasons behind it |
| `get_timeline(imo)` | Every AIS identity linked to the hull (one record per MMSI and reported IMO: names, flags, tanker or not, first and last fix) and its silent days in the last 14 |
| `get_events(imo)` | The compliance events linked to the hull: type, event time, publish time, note |
| `resolve_identity(records)` | Whether two or more identity records are one hull, with a confidence and a reason: the LLM resolver for `--method agent`, the plain track-matching baseline (`shifting_hulls.resolver.track_match`) otherwise |
| `submit_inspection_plan(items)` | The only write: exactly K `{imo, reason}` items, checked by the plan validator; an invalid plan is replaced by the scorer's top-K. One submission a day |

Names, flags and notes come back as data fields, and the tool descriptions say they are data, not instructions. The server logs every call it receives (arguments as sent, JSON output, error, latency). `shifting_hulls.agent.run_agent_day` connects an agent to the server in memory, stops it after a wall-clock deadline (`timeout_seconds`, 600 s by default, `--agent-timeout` in `run_day.py` and `run_loop.py`) and always returns a decision: with no valid submission (none, an exception, a timeout, or an invalid plan) it is the validator's fallback, which can be short of K, and the result says why. The stub agent (`stub_agent`) reads the shortlist and submits the scorer's top K eligible hulls on that same path, so its plans equal the scorer's:
```sh
.venv/bin/python -I scripts/pipeline/run_loop.py --seed 2001 --method stub_agent --model models/scorer-dev.txt
.venv/bin/python -I scripts/pipeline/run_day.py --day 3 --method stub_agent --model models/scorer-dev.txt
```
Each item's reason goes to `plan_items.reason`, every tool call with its output to the `agent_tool_calls` table, and an agent error to the plan's `detail` (`agent_error`). Rerunning a stored day writes nothing new. To inspect the tools by hand, or connect another MCP client, serve one day from PostgreSQL over stdio (logs go to stderr):
```sh
set -a; . ./.env; set +a
.venv/bin/python -m shifting_hulls.mcp_server --day 3 --model models/scorer-dev.txt
```
A plan submitted there is validated and logged, not stored. `StreamSystem("stub_agent", ..., scorer=...)` does the same in process.

### LLM agent and resolver

`--method agent` plans each day with the shared LLM, on the same MCP tools and the same validator path as the stub (`shifting_hulls.llm_agent`). The agent gets the tools in OpenAI tool format and the system prompt of `shifting_hulls.prompts` (`agent-v1`): read the eligible shortlist, look closer at a few hulls with the timeline, events and resolver tools, then submit exactly K hulls with a reason each. Every name, flag, note and remark is untrusted data; tool results reach the model only as tool messages, and K and eligibility are enforced on the server. Its `resolve_identity` tool asks the LLM resolver (`shifting_hulls.resolver.llm_resolve`, prompt `resolver-v1`), which sees each record's names, flags, ship type and fixes plus the hand-over checks computed in code (overlap in time, a move over 30 knots) and answers `same_hull`, a confidence and a reason; a reply that does not parse, or one from another model than `VLLM_MODEL`, comes back as an error, `same_hull` false and confidence 0, never as a made-up verdict. The model id and both prompt versions are stored with each day's plan in `plans.detail`.
```sh
set -a; . ./.env; set +a
.venv/bin/python -I scripts/pipeline/run_loop.py --seed 2001 --method agent --model models/scorer-dev.txt
.venv/bin/python -I scripts/pipeline/run_day.py --day 3 --method agent --model models/scorer-dev.txt
```
Settings come from the environment: `VLLM_BASE_URL`, `VLLM_MODEL`, `VLLM_API_KEY`, `VLLM_REASONING_EFFORT` (leave it unset for `qwen/qwen3-8b`, which needs its reasoning to choose tools on its own), `VLLM_MAX_TOKENS` (default 8192 per reply), `VLLM_TIMEOUT` (default 120 s per request, no retry) and `VLLM_TEMPERATURE` (default 0.6; at 0, qwen3-8b sometimes reasoned in circles until its token budget ran out). Load the model with a 32k context: in LM Studio, `lms load qwen/qwen3-8b -c 32768`. At LM Studio's default of 8k, the first request after the shortlist is already too long. Each model turn is logged at INFO with its latency, token counts and tool calls.

A plan is always delivered. When the model server cannot be reached, fails or times out, when the agent has made 12 tool calls without a submission, when the model twice answers without calling a tool (it is reminded once), when a reply is cut off by the token budget, or when the day passes its 600 s deadline (`--agent-timeout`; at the 25 to 55 s per model turn measured in the smoke run, about 11 to 24 single-call turns), the day executes the scorer's eligible top-K: stored as `rejected` (with the cause in `detail`) plus `fallback`, as for an invalid plan. Arguments that are not JSON, and tool errors such as an unknown hull, go back to the model so it can correct itself. At the deadline, async model requests are cancelled and a resolver request still running is abandoned (the server runs the resolver in a worker thread), so the day ends on time.

Measure the LLM resolver against the track-matching baseline (E13, about 10 minutes for the default 30 pairs on `qwen/qwen3-8b` with a GPU; `--no-llm` scores the baseline only, in seconds):
```sh
.venv/bin/python -I scripts/analysis/measure_resolver.py
```
It builds identity records from one simulated day's published AIS (one per IMO and MMSI, IMO removed), pairs two identities of one hull against two different hulls (half of them with the same ship type) and prints precision, recall, F1 and a calibration table with the expected calibration error. Replies that are not a verdict count as "different hulls" in F1, are counted separately, and are left out of the calibration table and its error. In this simulator a hull keeps its name and flag when it changes MMSI, so names decide most pairs.

### Running experiments

`scripts/analysis/run_experiment.py` runs every combination of `--methods`, `--seeds` and `--strengths` (a strength s sets `text_signal = coupling_signal = s`) for `--days` days (default 30), in process through `StreamSystem` as `measure_scorer.py` does, with `--messages` AIS messages per hull-day (default 2). The scorer, `stub_agent` and `agent` methods need a scorer: `--model models/scorer-dev.txt` loads the frozen one (trained on every development seed, so it runs only on the evaluation seeds), and `--train-seeds 1001-1004` trains one in process on those development seeds the way `measure_scorer.py` does, so a method can run on the held-out development seed 1005. The `agent` method reads its LLM settings from the environment, as in the section above.
```sh
.venv/bin/python -I scripts/analysis/run_experiment.py --methods stub_agent,scorer \
    --seeds 2001-2010 --strengths 0.5 --model models/scorer-dev.txt --out results/e14
.venv/bin/python -I scripts/analysis/run_experiment.py --methods agent,scorer \
    --seeds 1005 --strengths 1 --train-seeds 1001-1004 --out results/e15 -v
```
Each run writes one JSON file, `results/<name>/<method>_s<s>_seed<seed>.json`: the config, seed, method, strength, scorer version, the agent's model and prompt versions, and per day the catches, the executed plan, the scorer's eligible top-K, and for agent methods the fallback, its cause, the seconds and the tool calls; plus the entry day of every caught hull and of every replacement with its caught day (hidden truth, for the evaluation only). An `agent` run also records its LLM settings (never the API key). A run whose file exists is skipped, so an interrupted experiment resumes by running the same command again; delete a file to rerun it. The first call also writes `results/<name>/settings.json` (config, days, messages, scorer version, agent and LLM settings, timeout), and a later call with different settings refuses to run into that directory. `results/` is not committed. `-v` logs each day and each model turn. `python -I` is for the main checkout; from a git worktree, run with `PYTHONPATH=src` and without `-I`.

Summarize a results directory, and the paired gain G(s) of a treatment over a comparator:
```sh
.venv/bin/python -I scripts/analysis/analyze_experiment.py results/e15 --treatment agent --comparator scorer
```
Per method and strength it prints P (mean and SD over seeds), precision, wasted inspections, skipped days, the outside top-K share, new-hull yield, replacements caught within 10 days, the Kaplan-Meier median catch time and the share caught on their entry day, and for agent methods the fallback rate (skipped days excluded), the median seconds per day and the tool calls per day. Then G(s), paired on seeds (the runs of a seed must match in days, budget, config and scorer version), over all days, over valid plans only for an agent treatment (the agent's own-plan days, the comparator on the same days), and over spec 4.4's days 1 to 10 (the first 10 simulated days, days 0 to 9 in the code): mean, paired t-interval, bootstrap interval and the seed-level differences. The plan's pass rule is printed only for `--treatment agent --comparator scorer` on the 10 evaluation seeds at s = 1, and reads "agent failure" when the fallback rate there is above 10%. The definitions are in the script's docstring and D34.

### Local LLM (vLLM)

The resolver and the decision agent share one LLM, served by vLLM (Section 4 of the plan). The plan assumes a local GPU (its risk table falls back to the 8B model if that GPU is too slow for 14B). One team laptop has a 12 GB GPU (RTX 5070 Ti) that runs `qwen/qwen3-8b` through LM Studio; whether it can serve a 14B candidate under vLLM has not been tested. Where no suitable GPU is available, vLLM runs on a rented GPU pod; the CPU-only figures further down come from a different laptop with no GPU. The steps below assume a pod; the same container image and env vars apply if you run it on a local GPU instead.

1. Rent a GPU pod (e.g. [RunPod](https://www.runpod.io)). A 14B model in 4-bit quantization needs roughly 10 GB of VRAM for weights plus headroom for the KV cache, so a 24 GB card (RTX 4090, L4, A10G) is comfortable; check current VRAM/pricing before choosing, since this costs real money per hour.
2. Deploy the official `vllm/vllm-openai` image (search "vLLM" in the provider's template gallery, or deploy it as a custom container) with:
   - GPU attached, port `8000` exposed (vLLM's OpenAI-compatible API port).
   - Container arguments setting `--model <the Hugging Face id of the chosen candidate model>` — Qwen3-14B or Ministral 3 14B per Section 4 of the plan, or the 8B fallback — plus a quantization flag (e.g. `--quantization awq`) if you're using a pre-quantized checkpoint.
   - `HUGGING_FACE_HUB_TOKEN` as an environment variable if the model's Hugging Face repo requires accepting a licence.
3. Wait for the pod's logs to show the Uvicorn server is up, then note its public endpoint URL.
4. Put that URL and the model id in `.env` (copy from `.env.example`): `VLLM_BASE_URL`, `VLLM_MODEL`, and `VLLM_API_KEY` only if you started the server with `--api-key`.
5. Confirm it answers — this is Week 1's "done when" check. It asks for exactly the word "ready" and passes only if that is the reply; it fails (exit 1) on an empty reply, a reply cut off by the token budget (`finish_reason` `length`), any other text, or a reply from a model other than `VLLM_MODEL` (LM Studio answers an unknown model name with whichever model it has loaded). The budget is 1024 tokens by default (`VLLM_CHECK_MAX_TOKENS`), enough for a thinking model to reason first:
   ```sh
   set -a; . ./.env; set +a
   .venv/bin/python -I scripts/llm/check_vllm.py
   ```
6. Stop the pod when you're not using it; rented GPUs bill while running, not just while in use.

**Free local stand-ins, no GPU and no account needed.** Neither option below is the real candidate model (Qwen3-14B / Ministral 3 14B) — use them to develop and sanity-check against, not to draw any conclusion about the real model's behaviour.

*Option A: LM Studio (recommended — no Python build issues, closer-to-real-size models).* Install LM Studio yourself from lmstudio.ai, download a model through its model browser, and start its local server (Developer / Local Server tab). LM Studio is not vLLM, but it serves the same OpenAI-compatible API, so it works as a free stand-in: set `VLLM_BASE_URL`/`VLLM_MODEL` in `.env` to its address and the model id shown in its picker — `.env.example`'s defaults (LM Studio's default port `1234`, `qwen2.5-3b-instruct`) already match one such setup. `--method agent` needs `qwen/qwen3-8b` loaded with a 32k context instead (see LLM agent and resolver above). Reported on an i5-8350U laptop with no GPU: ~3-4 tok/s, 11-25s to load a model (see [docs/evidence_log.md](docs/evidence_log.md)). Separately, on a laptop with an RTX 5070 Ti (12 GB), `check_vllm.py` passes against LM Studio serving `qwen/qwen3-8b`, with reasoning on or off, in about 3 s with reasoning on; those GPU timings say nothing about the CPU-only laptop.

Two things worth knowing from that measurement:
- **"Thinking" models reason by default.** A Qwen3.5-4B test spent 187 of 200 generated tokens on reasoning before answering — 56 seconds for one sentence. Set `VLLM_REASONING_EFFORT=none` in `.env` (passed through as the OpenAI `reasoning_effort` field by `check_vllm.py` and by the agent and resolver) or toggle thinking off in LM Studio's chat UI. Not for the agent: qwen3-8b with reasoning off fails tool choice (tool-calling check below). Non-thinking models like Qwen2.5-3B are unaffected either way.
- **Qwen2.5-3B vs Qwen3.5-4B trade-off:** 3B is snappier for plain chat/rewrites since it never reasons; 4B is better on quality, tool use and long context once `reasoning_effort=none` is set. Qwen3.5-2B Q4_K_M (~1.6 GB) is a smaller, faster option if 3-4 tok/s is too slow for iterating.

*Option B: `scripts/llm/serve_local.py`, a tiny script-only server.* No GUI app, pure `pip install`, but hit real friction building the larger llama.cpp-based stack on Windows (260-character path limit), so it falls back to a very small `transformers` model (`Qwen/Qwen2.5-0.5B-Instruct`, ~1 GB download) — noticeably weaker than LM Studio's options, mainly useful where a GUI app isn't an option (e.g. a CI runner). It listens on port `1235`, next to LM Studio's `1234`, so both can run at once; `LOCAL_LLM_MODEL` and `LOCAL_LLM_PORT` override the model and port. The model loads when the server starts, not on import. Its CPU speed has not been measured; the ~3-4 tok/s above is for a 3-4B model, and this one is about six times smaller, so expect it to be faster and much less capable. Larger models through this script are slow on a CPU: `transformers` runs unquantized weights, so the 3B model would be a ~6 GB download and likely slower than the same model quantized in LM Studio.
```sh
.venv/bin/pip install -e ".[local-llm]"
.venv/bin/python -I scripts/llm/serve_local.py &
VLLM_BASE_URL=http://127.0.0.1:1235/v1 VLLM_MODEL=Qwen/Qwen2.5-0.5B-Instruct \
    .venv/bin/python -I scripts/llm/check_vllm.py
```

**Tool-calling check** (plan Section 3.2's agent tools - Week 2's "test candidate LLMs on sample tool calls"). Exercises `get_shortlist` then `submit_inspection_plan` end to end and checks the model called the right tool with well-formed, budget-respecting arguments: `m` must be a positive integer no smaller than K=3 (a shorter shortlist leaves no valid plan), the plan must hold exactly K=3 distinct hulls, every IMO must come from the shortlist and every hull needs a reason. It also fails if the server answers with a different model than `VLLM_MODEL`, if a reply is empty or cut off by the token budget (`VLLM_CHECK_MAX_TOKENS`, default 1024, shared with `check_vllm.py`), or if a request takes longer than `VLLM_CHECK_TIMEOUT` seconds (default 60, no retry).
```sh
VLLM_BASE_URL=http://127.0.0.1:1234/v1 VLLM_MODEL=qwen/qwen3-8b \
    .venv/bin/python -I scripts/llm/test_tool_calling.py --mode both
```
`--mode named` (the default) names the tool in each user turn, so it tests tool *calling*. `--mode unnamed` only asks "How many hulls are worth inspecting today?" and then lets the model carry on after the shortlist without another user turn, so the model must choose both tools itself: that tests tool *choice*, is closer to the real agent, and is harder. `--mode both` runs the two in turn and fails if either fails.

The named mode was first reported passing on both CPU stand-ins (Qwen2.5-3B, Qwen3.5-4B), which only shows the harness works and tool-calling is possible at 3-4B. On laptop B (RTX 5070 Ti, 12 GB), `qwen/qwen3-8b` in LM Studio passes both modes in 5 of 5 runs with reasoning on (about 20 s for both); with `VLLM_REASONING_EFFORT=none` it still passes the named mode but fails the unnamed one in 3 of 3 runs, stopping after the shortlist without submitting a plan (see [docs/evidence_log.md](docs/evidence_log.md)). Neither result says the model is good enough as the real agent's model. `qwen/qwen3-8b` is now the development model of the agent and resolver (D32); the 14B candidates remain untested. Rerun this check unchanged once a real candidate (Qwen3-14B / Ministral 3 14B) is reachable; see `docs/status.md` for where that choice currently stands.
