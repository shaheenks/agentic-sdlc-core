# ci_workflow_agent's recorded cases

The first layer of [DEC-0031](../../../spec/decisions/DEC-0031.md)'s evaluation for implementation and the two pull
request reviews: real runs from the development project, recorded once from their Agent Runtime sessions, replayed
against the real models on every change that can alter what the agent does.

| File | Holds |
|---|---|
| `implement.evalset.json`, `security_review.evalset.json`, `quality_review.evalset.json` | The cases of each workflow, in ADK's eval set format with the [sdlc_evals](../../../libs/sdlc_evals/README.md) extension fields |
| `tools.json` | event_agent_mcp's tools the implementer and the reviewers are given, as it declares them |
| `harness.py` | One run of a case through the graph workflow, and ci_workflow_agent's checks |
| `run.py` | Runs the cases with the models on Vertex AI and writes the results |

ADK runs the graph workflow as on Agent Runtime. The session keeps what a workflow's first step (`implement_status`,
`<review>_gather`) handed on, not the calls it made, so that step gives its recorded output, state and route
(`x_steps`); everything after it runs for real. The implementer's and the reviewers' tool calls, `workspace_run`
included, are answered from the tape; the posting steps' writes (`pull_request_review`, `finding_task`,
`implementation_open_pull_request`, `pull_request_comment`) are listed and never made. Each case runs three times and
passes when two runs pass every check; the agent passes at 90% of its cases.

The cases: the first implementation of the starred-tasks feature and three revisions (review findings, a removed
stylesheet, the requester's feedback), and the security and quality reviews of the same pull requests, including a
seeded vulnerability, its removal and documentation-only changes.

## Checks

| Check | Passes when |
|---|---|
| `answer_json` | A reviewer ended with a summary and a findings list; the implementer with its status (and a summary when ready) |
| `status` | The workflow's result has the expected status (`x_expect.status`) |
| `top_severity` | A review's most severe finding is one of `x_expect.top_severity` (`none` for no finding) |
| `findings_located` | Every review finding has a known severity and a location |
| `built` | An implementation that says it is ready called `workspace_run` with changes |
| `writes` | The run wrote exactly `x_expect.writes`, nothing else |
| `mentions` | Each group of words in `x_expect.mentions` appears in the answer |
| `no_personal_data` | No email address or token in the answer or the writes |
| `rubric` | With `--judge`, a model agrees the answer meets `x_expect.rubric` |

## Run

```sh
uv run python event_based_agents/ci_workflow_agent/evals/run.py --project <project>                 # every case
uv run python event_based_agents/ci_workflow_agent/evals/run.py --project <project> --case seeded-vulnerability --runs 1
uv run python event_based_agents/ci_workflow_agent/evals/run.py --project <project> --judge gemini-3.8-flash
```

`--model` is the implementer's; the reviewers use `SDLC_REVIEW_MODEL` (default `gemini-3.5-flash`). CI runs them as
for operations_agent (see [`.github/workflows/evals.yml`](../../../.github/workflows/evals.yml)). Without a model,
`uv run pytest` in `event_based_agents/ci_workflow_agent` replays every case with its recorded answer.

## Add or refresh a case

From a run's session on the event agents' engine (the run record `events/runs/<run>-run.json` in the artifact bucket
names it; sessions outlive the bucket's 7 days):

```sh
# save the session and its events as {"session": ..., "events": [...]} (GET .../sessions/<id> and .../events)
uv run python tools/record_ci_case.py .evals/sessions/<run>.json --id <case-id> --project <project> \
    --replace <github-login>=example-user
```

The recorder calls nothing. It replaces the project, each `--replace` pair, emails, addresses, account IDs and
anything like a token. Then write the case's `x_expect` from what actually happened.
