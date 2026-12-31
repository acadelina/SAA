# Shifting Hulls

A budgeted decision agent for a fleet that changes its identity.
AI for Connected Industries · Anda Chiorean, Adelina Acsinte, Mocan Sergiu

Ships that carry sanctioned oil avoid detection by changing their name, flag and radio identity (MMSI). A port-state-control office can inspect only a few of them each day. This project simulates such an office: every simulated day, a local LLM agent chooses which K = 20 of N = 1000 vessels to inspect and gives a reason for each. It works from two data streams (vessel positions and compliance events), a gradient-boosted risk scorer and an identity resolver. The fleet reacts to the inspections, so the next day looks different.

## Documents

| Document | Content |
|---|---|
| [Final report](docs/Final_Report.md) | What was built, how it was evaluated, results and limitations |
| [Architecture and implementation plan](docs/Milestone_2_Architecture_and_Plan.md) | Problem, data, architecture and evaluation design (Milestone 2) |
| [RFC](docs/Shifting_Hulls_RFC.pdf) | The original proposal (Milestone 1) |
| [Simulator rules](docs/specs/simulation_rules.md) | Catches, adaptation, signal strength, seeds, scenarios |
| [Experiments](docs/experiments/README.md) | Every experiment with its setup and result |
| [Evidence log](docs/evidence_log.md) | The source of every number |
| [Time split backtest](docs/backtest/time_split_results.md) | The churn signal on real data |
| [Presentation](docs/presentation/) | Slides, demo script and clean-clone checklist |

## Quick start

Requires Python 3.11+ and Docker. The commands are for Linux, macOS or Git Bash; on Windows the interpreter is `.venv/Scripts/python`.

```sh
cp .env.example .env
make install                 # virtual environment and dependencies
make up                      # Redis and PostgreSQL on 127.0.0.1
set -a; . ./.env; set +a
```

Without `make` (it is not part of Git Bash), use these instead of `make install` and `make up`:
```sh
python -m venv .venv
.venv/Scripts/python -m pip install -e ".[dev]"
docker compose up -d
```

Train the risk scorer on the development seeds (a few minutes, in process):
```sh
.venv/bin/python -I scripts/analysis/measure_scorer.py --save models/scorer-dev.txt
```

Run five simulated days through Redis and PostgreSQL. `stub_agent` uses the agent's tools without a language model, so it needs no GPU:
```sh
.venv/bin/python -I scripts/pipeline/run_loop.py --seed 2001 --days 5 \
    --method stub_agent --model models/scorer-dev.txt --config config/demo.yaml
```

Open the dashboard at http://127.0.0.1:8080 (the REST API is documented at `/docs`):
```sh
.venv/bin/uvicorn --factory shifting_hulls.api:create_app --port 8080
```

Each run needs an empty database. Before the next one, run `docker compose down -v` and `make up`.

## How it works

1. The **simulator** publishes AIS messages, compliance events and inspection results to Redis Streams.
2. The **ingestion consumer** validates every message and stores it in PostgreSQL. Invalid messages go to a quarantine table.
3. The **feature service** builds each hull's identity timeline from data published before the day being planned.
4. The **decision agent** works only through an MCP tool server. The **plan validator** checks its plan. If there is no valid plan, the scorer's top K is used, so a plan is always delivered.
5. The plan goes back to the simulator, which inspects the hulls and publishes the outcomes.

| Tool | Returns |
|---|---|
| `get_shortlist` | The riskiest hulls, with score, features and whether each may be inspected today |
| `get_investigation_queue` | The hulls most worth a closer look, given the evidence the scorer cannot see |
| `get_timeline` | Every AIS identity linked to a hull, with dates |
| `get_events` | The compliance events linked to a hull |
| `resolve_identity` | Whether several identity records belong to one hull, with a confidence |
| `submit_inspection_plan` | The only write: exactly K hulls, each with a reason |

`run_loop.py` accepts these methods with `--method`:

| Method | Description |
|---|---|
| `random` | K random eligible hulls |
| `churn_rule` | Most distinct MMSIs first |
| `scorer` | The LightGBM risk scorer's top K. `--retrain-day 15` retrains it during the run |
| `stub_agent` | The scorer's top K, submitted through the agent's tools |
| `agent` | The LLM agent with the LLM resolver |

A scorer passed with `--model` is recorded in the `models` table. Without `--model`, the current version in that table is used. A database created before that table existed needs `make db-init` once.

### API

| Endpoint | Returns |
|---|---|
| `GET /plans?day=` | Stored plans, for one day or the whole run |
| `GET /plans/{plan_id}` | One plan: hulls, scores, reasons, outcomes |
| `GET /hulls/{imo}` | A hull's AIS identities and compliance events |
| `GET /metrics` | Catches per 20 inspections, fallback rate and tool time per method |

## Language model

The agent and the resolver share one model behind an OpenAI-compatible API. The final model is **gemma-4-E4B-it** served by vLLM on one GPU with a 128k context and vLLM's `gemma4` tool and reasoning parsers. The prompts are `agent-v2` and `resolver-v1` (`src/shifting_hulls/prompts.py`). Set the address and model in `.env`:

| Variable | Meaning |
|---|---|
| `VLLM_BASE_URL`, `VLLM_MODEL` | Server address and model id |
| `VLLM_API_KEY` | Only if the server checks one |
| `VLLM_MAX_TOKENS`, `VLLM_TIMEOUT`, `VLLM_TEMPERATURE` | Per reply; defaults 8192, 120 s, 0.6 |
| `VLLM_REASONING_EFFORT` | Leave unset for the agent |

Check the server, then run the agent:
```sh
.venv/bin/python -I scripts/llm/check_vllm.py
.venv/bin/python -I scripts/llm/test_tool_calling.py --mode both
.venv/bin/python -I scripts/pipeline/run_loop.py --seed 2001 --days 5 --method agent --model models/scorer-dev.txt
```
For development without a GPU server, LM Studio works with `qwen/qwen3-8b` and a 32k context (`lms load qwen/qwen3-8b -c 32768`).

## Experiments

`run_experiment.py` runs methods, seeds and signal strengths in process and writes one JSON file per run. An interrupted experiment resumes with the same command. `analyze_experiment.py` prints the metrics and the paired gain with its intervals.
```sh
.venv/bin/python -I scripts/analysis/run_experiment.py --methods scorer,compliance_rule \
    --seeds 2001-2010 --strengths 0,0.25,0.5,1 --model models/scorer-dev.txt --out results/e21
.venv/bin/python -I scripts/analysis/analyze_experiment.py results/e21 \
    --treatment compliance_rule --comparator scorer
```
Development seeds are 1001 to 1005 and evaluation seeds 2001 to 2010. A scorer refuses to run on a seed it was trained on; use `--train-seeds 1001-1004` to run a method on seed 1005.

### Scenarios

| Scenario | Switch |
|---|---|
| Drift | `adaptation_enabled` in the simulator config, on by default |
| Load | `ais_burst_multiplier`, `ais_burst_first_day`, `ais_burst_days` |
| Late data | `compliance_extra_delay_hours` |
| Prompt injection | `injection_rate` |
| Model server down | `--llm-down-from-day` of `run_loop.py` and `run_experiment.py` |

Config switches go in a YAML file passed with `--config`; it only needs the values it changes. All settings are in [config/simulator.yaml](config/simulator.yaml).

## Development

```sh
make lint               # ruff and mypy
make test               # unit tests
make test-integration   # real Redis and PostgreSQL in Docker
```
The same commands run in CI on every push to `main`.

## Data

Raw data stays out of the repository. The scripts that read it are `scripts/analysis/measure_danish_ais_noise.py` (AIS noise) and `scripts/backtest/` (see [data access](docs/backtest/data_access.md)).

- Danish Maritime Authority, AIS data, http://aisdata.ais.dk/
- OpenSanctions, maritime dataset, https://www.opensanctions.org/datasets/maritime/ (CC BY-NC 4.0)
- Global Fishing Watch, Vessels API, https://globalfishingwatch.org/our-apis/ (CC BY-NC 4.0)
