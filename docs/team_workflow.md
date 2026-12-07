# Team workflow

Working agreement for the three-person Shifting Hulls team. The repository is public. Keep `main` working at all times.

## Branches

- `feature/<short-name>` for new behaviour, `docs/<short-name>` for documents, `fix/<short-name>` for bugs.
- One branch per change, created from an up-to-date `main`. Squash merge, then delete the branch.
- Never commit directly to `main`. Never force push a shared branch.

## Pull requests

- Small: one purpose, reviewable in one sitting. Split a PR that grows past its purpose.
- One reviewer, never the author. Link the issue in the PR description.
- Say what changed and how you checked it. Name the commands or tests you ran.
- Merge only after the reviewer approves. CI must be green: it runs `make lint`, `make test` and `make test-integration` on every pull request.

## Commit messages

- Subject: imperative, under 60 characters, no full stop. Example: `Add stub agent to daily cycle`.
- Blank line, then 1 to 4 plain-English lines on what changed and why.
- One logical change per commit. No filler such as "update" or "fix stuff".

## Plan changes

- Any change to the timeline, scope or "Done when" column in `docs/Milestone_2_Architecture_and_Plan.md` gets its own PR.
- In that PR, update the document and add a row to the plan change log in Section 8 with the date, what changed and why.
- Never change the plan inside a feature PR.

## Never commit

- API keys, tokens, passwords, or `.env` files.
- Raw Global Fishing Watch data, or derived records the licence does not allow us to publish.
- Large AIS files (ZIP or CSV) and database dumps.
- Model weights and generated binary artefacts.

If a secret reaches a commit, rotate it and tell the team. Removing it in a later commit is not enough.

Keep `.gitignore` current. It must cover at least:

```
.env
data/
*.zip
*.csv
models/
*.log
```

If a small fixture CSV is needed, add a narrow exception with a comment. Before every commit, run `git status` and `git diff --cached --stat`. If a data file or a secret appears, stop and remove it from the staged change.

## Issues and labels

Every PR links one issue that states the change and its "Done when" check. Labels:

| Group | Labels |
|---|---|
| Area | `area:simulator`, `area:pipeline`, `area:ai`, `area:eval`, `area:docs`, `area:infra` |
| Type | `type:feature`, `type:bug`, `type:risk`, `type:data`, `type:docs` |
| Priority | `priority:high`, `priority:medium`, `priority:low` |
| Status | `blocked` (waiting on another issue or a spec decision) |

Two labels per issue is usually enough: one area, one type, plus a priority. Use `area:infra` for CI, tooling and repository plumbing rather than stretching `area:pipeline` to cover it.

Milestones follow the week table in the plan. An issue belongs to the week whose "Done when" it serves, and the milestone view is how progress against the plan is read.

## Recording work

Three files carry the project's memory. Update them in the PR that makes them true, not afterwards.

| File | What goes in it | When |
|---|---|---|
| [docs/experiments/](experiments/README.md) | One registry row per experiment: question, design, code, status, outcome. IDs are assigned before the run | When an experiment is registered and again when it finishes |
| [docs/decisions.md](decisions.md) | Decisions with a reason and a status of accepted, proposed or open | When a decision is taken or proposed |
| [docs/status.md](status.md) | Weekly state against the plan's "Done when" column, open PRs and issues | Once a week, newest entry first |

A result with no registry row is a result nobody can find in January. A number in the plan or the evidence log should trace back to a row here.

## Ownership

Three areas, each with an owner and a cover. Use `owner: TBD` until the team agrees.

| Area | Owner | Cover |
|---|---|---|
| Simulator and data | TBD | TBD |
| Ingestion, storage and orchestration | TBD | TBD |
| AI models, evaluation and dashboard | TBD | TBD |

The cover reviews the owner's PRs and can run the component. No area should depend on one person being available.
