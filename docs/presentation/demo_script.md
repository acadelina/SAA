# Demo script

About five minutes. No GPU is needed: `stub_agent` uses the agent's tools without a language model.

## Before the talk

```sh
docker compose down -v          # deletes the local demo database
docker compose up -d
set -a; . ./.env; set +a
```
`models/scorer-dev.txt` must exist (see the [README](../../README.md#quick-start)).

## Live

1. **Run five days.** The model server "fails" on day 3.
   ```sh
   .venv/bin/python -I scripts/pipeline/run_loop.py --seed 2001 --days 5 --method stub_agent \
       --model models/scorer-dev.txt --config config/demo.yaml --llm-down-from-day 3
   ```
   Point out the queue size and the decision time of each day in the log.
2. **Open the dashboard** in a second terminal, then go to http://127.0.0.1:8080.
   ```sh
   .venv/bin/uvicorn --factory shifting_hulls.api:create_app --port 8080
   ```
3. **Read a plan.** Open day 1: 20 hulls, each with a score, a reason and the outcome of the inspection.
4. **Follow a hull.** Open one that was caught: its MMSIs, names and flags, and its compliance events.
5. **Show the failure.** Open day 3: the plan is marked as a fallback and still has 20 hulls.
6. **Show the metrics:** catches per 20 inspections and the fallback rate.

With a model server available, replace `stub_agent` with `agent` and leave out `--llm-down-from-day` to show the model's own reasons.

## If something fails

Play the recording of the same steps.
