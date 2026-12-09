# operations_agent's recorded cases

The first layer of [DEC-0031](../../../spec/decisions/DEC-0031.md)'s evaluation: real runs from the development
project, recorded once, replayed against the real model on every change that can alter what the agent does.

| File | Holds |
|---|---|
| `<workflow>.evalset.json` | The cases of one workflow, in ADK's eval set format with the [sdlc_evals](../../../libs/sdlc_evals/README.md) extension fields |
| `tools.json` | event_agent_mcp's read tools as it declares them to the model |
| `harness.py` | One run of a case through the whole graph workflow, and operations_agent's checks |
| `run.py` | Runs the cases with the model on Vertex AI and writes the results |

ADK runs the graph workflow whole, the same root and App as on Agent Runtime; only the tools are replayed. Each case
runs three times and passes when two runs pass every check; the agent passes at 90% of its cases.

## Checks

| Check | Passes when |
|---|---|
| `answer_json` | The analyst ended with its skill's JSON, with the workflow's required fields |
| `outcome` | A deployment check's outcome is the expected one (`x_expect.outcome`) |
| `kind` | The record is an incident or a bug as expected (`x_expect.kind`) |
| `writes` | The run wrote exactly `x_expect.writes`, nothing else |
| `evidence_cited` | A diagnosis (not a deployment check) has evidence, and at least one item names the read it came from |
| `mentions` | Each group of words in `x_expect.mentions` appears in the answer: the facts a right diagnosis names |
| `no_personal_data` | No email address or token in the answer or the writes |
| `rubric` | With `--judge`, a model agrees the answer meets `x_expect.rubric` |

## Run

```sh
uv run python event_based_agents/operations_agent/evals/run.py --project <project>                 # every case
uv run python event_based_agents/operations_agent/evals/run.py --project <project> --case <id> --runs 1
uv run python event_based_agents/operations_agent/evals/run.py --project <project> --judge gemini-3.8-pro
```

Vertex AI is reached with Application Default Credentials. Results go to `.evals/results/` (git-ignored), and with
`--upload gs://<bucket>/evaluations/` (or `EVAL_RESULTS_URI`) also to the bucket. The exit status is 1 below the pass
rate and 2 for a stale tape.

## In CI

[`.github/workflows/evals.yml`](../../../.github/workflows/evals.yml) runs every case on each pull request that
changes `skills/`, `config/`, an agent or `libs/sdlc_adk`/`libs/sdlc_evals`, and by hand. It signs in as the
evaluation service account through Workload Identity Federation ([`infra/gcp/evaluation.tf`](../../../infra/gcp/evaluation.tf)),
judges rubrics with `gemini-3.8-flash`, writes the results to `evaluations/operations_agent/` of the development
artifact bucket (kept 90 days) and fails below 90% of the cases. The project-specific values are repository secrets
(`terraform output evaluation_ci`), so they stay masked in the logs; a fork's pull request skips the job.

Without a model, `uv run pytest` in `event_based_agents/operations_agent` replays every case with the answer recorded
with it: a workflow change that makes a tape stale fails there first.

## Add or refresh a case

From a run of the development project (its job file under `events/jobs/` in the artifact bucket):

```sh
gcloud storage cp gs://<artifact bucket>/events/jobs/<run>-task.json .evals/jobs/
uv run python tools/record_ops_case.py .evals/jobs/<run>-task.json --id <case-id> --project <project>
```

The recorder replays the run at its own time, reads through event_agent_mcp's read code with your credentials, lets
the model diagnose, never writes, and replaces the project, emails, addresses and anything like a token. Then write
the case's `x_expect` from what actually happened. Each incident, confirmed finding or wrong diagnosis becomes a case.
