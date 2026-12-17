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

The running system never reads the simulator's labels. The plan validator, `shifting_hulls.plan_validator.decide_plan`, works from the system's own inspection outcomes and the MMSI-to-IMO links it has seen in AIS. It rejects a plan that does not have exactly K items, names an unknown hull, a caught hull, a hull on cooldown or a hull silent in AIS for 3 days, or names one hull twice (also under two MMSIs), and falls back to the scorer's top-K over eligible hulls. A retired clean hull named before its silence shows is inspected by the simulator as `clean` and uses the slot (D12). `run_day.py` uses it today and the agent's `submit_inspection_plan` tool is meant to.

Measure the random baseline on the simulator, with the daily counts the spec asks to log (eligible hulls, eligible shadow hulls, `active_shadow_count`, catches):
```sh
.venv/bin/python -I scripts/analysis/measure_random_baseline.py --streams 10
.venv/bin/python -I scripts/analysis/measure_random_baseline.py --seeds 1001 --daily
```
It runs the simulator, the random picker and the validator in one process (`shifting_hulls.closed_loop`), with no Redis or database, and should agree with `scripts/analysis/check_simulator_design.py`: about 1.09 catches per day at a 7-day cooldown with matched turnover (1.073 over the 50 development-seed runs above), and 1.12 without it (1.126).

### The three-stream loop

`scripts/pipeline/run_loop.py` runs the closed loop for D days over all three streams: AIS (`ais`), compliance events (`compliance`: listings, port-state detentions and registry changes with their notes) and inspection results (`results`, one per inspected hull per day). Before each day's decision it drains the streams into PostgreSQL with an in-process consumer, then plans from the database only, with data from before the day, exactly as `run_day.py` does, and sends the plan back to the simulator (`shifting_hulls.simulator_loop.run_streams`):
```sh
set -a; . ./.env; set +a
.venv/bin/python -I scripts/pipeline/run_loop.py --seed 1001 --days 30 --method churn_rule
```
Each day's newcomers (shadow replacements and clean newcomers) have their warm-start history published before the decision, the plan's eligibility comes from stored results and AIS liveness, and every batch goes out in an order fixed by its content, so the stream order reveals no label. A day with fewer than K eligible hulls known is logged as a `short` plan and inspects nothing; the run carries on and the script prints which days were skipped. `--method random` uses the random picker instead. `--config` takes a simulator YAML; its compliance block sets the event rates and delays, and `text_signal` and `coupling_signal` set the two signal strengths of `docs/specs/simulation_rules.md` Section 4 (0, 0.25, 0.5 or 1; default 0.5). Every compliance rate is an assumption, listed in `docs/evidence_log.md`. Do not run a separate consumer on the same Redis at the same time.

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
