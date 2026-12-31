# Clean-clone checklist

Run on a machine without an existing checkout. It needs Python 3.11+, Docker and Git. Without `make`, use the equivalent commands in the README and the `Makefile`.

- [ ] `git clone` the repository and enter it
- [ ] `cp .env.example .env`
- [ ] `make install` finishes without errors
- [ ] `make lint` and `make test` pass
- [ ] `make test-integration` passes
- [ ] `make up`, then `set -a; . ./.env; set +a`
- [ ] `measure_scorer.py --save models/scorer-dev.txt` writes the model (command in the [README](../../README.md#quick-start))
- [ ] The five-day run of the [demo script](demo_script.md) prints its catches per day
- [ ] The dashboard shows the plans, a hull's history, the fallback on day 3 and the metrics
- [ ] With a model server: `check_vllm.py` answers and one day with `--method agent` stores a plan
- [ ] `docker compose down -v` cleans up
