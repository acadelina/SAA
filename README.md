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
`--seed` should be one of the development seeds (1001-1005) or evaluation seeds (2001-2010) fixed in `docs/specs/simulation_rules.md` Section 6.1. `--config` points at a YAML file like `config/simulator.yaml`; omitting it uses the same defaults as that file. `--redis-url` defaults to `$REDIS_URL`. Before day 0 the simulator publishes each hull's warm-start identity history, dated in the past, so the churn baseline has something to rank on from the first day; `--no-history` skips it. Only the AIS stream is produced today: the compliance and inspection-result streams, and the daily decision loop, are later milestones.

Once AIS data for a day has reached `clean_ais`, turn it into a logged plan - Week 2's thin vertical slice:
```sh
set -a; . ./.env; set +a
.venv/bin/python -I scripts/pipeline/run_day.py --day 0 --budget 20
```
This ranks hulls with the churn-rule baseline (`shifting_hulls.baselines`) and writes the top-K to the new `plans`/`plan_items` tables. It is a crude stand-in for the real feature service and risk scorer, and it skips the feedback loop entirely: no eligibility, cooldown or catch/replacement logic yet. Rerunning the same `--day` is safe; it writes the same plan id and does not duplicate rows.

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
