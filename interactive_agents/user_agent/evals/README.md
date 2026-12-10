# user_agent's recorded cases

The first layer of [DEC-0031](../../../spec/decisions/DEC-0031.md)'s evaluation for the stages user_agent drafts:
features and stories, the design specification and the implementation plan, each with its fresh-context reviewers.
Real workflow runs from chat sessions on the development project, recorded once, replayed against the real models on
every change that can alter what the agent does.

| File | Holds |
|---|---|
| `features_and_stories.evalset.json`, `design_specification.evalset.json`, `implementation_plan.evalset.json` | The cases of each workflow, in ADK's eval set format with the [sdlc_evals](../../../libs/sdlc_evals/README.md) extension fields |
| `tools.json` | user_agent_mcp's read tools as it declares them to the drafters and reviewers |
| `harness.py` | One run of a case's workflow as the chat agent calls it, and user_agent's checks |
| `run.py` | Runs the cases with the models on Vertex AI and writes the results |

The chat agent's turn is scripted: it calls the case's workflow with the recorded arguments (`x_call`). The workflow
runs as on Agent Runtime. Its scope and source steps give their recorded output, state and route (`x_steps`), since
the session keeps what they handed on, not their calls to user_agent_mcp. The drafter, the seven reviewers and, if
the user asked for a revision, the reviser then run with the real models. Their reads (knowledge, Jira, repositories)
come from the tape, and each pause for the user gets the user's recorded answer (`x_answers`; `keep` after them).
Each case runs three times and passes when two runs pass every check; the agent passes at 90% of its cases.

## Checks

| Check | Passes when |
|---|---|
| `drafted` | The workflow returned a drafted document |
| `sections` | The document has the sections its skill's template asks for |
| `reviewers_answered` | Every reviewer of the first round returned its findings JSON |
| `writes` | Nothing was written (`x_expect.writes` is empty: a drafting workflow writes nothing) |
| `mentions` | Each group of words in `x_expect.mentions` appears in the document |
| `no_personal_data` | No email address or token in the result |
| `rubric` | With `--judge`, a model agrees the document meets `x_expect.rubric` |

## Run

```sh
uv run python interactive_agents/user_agent/evals/run.py --project <project>                 # every case
uv run python interactive_agents/user_agent/evals/run.py --project <project> --case openapi-spec-and-docs --runs 1
```

`--model` is the drafter's and the reviser's; the reviewers use `SDLC_REVIEW_MODEL` (default `gemini-3.5-flash`).
Without a model, `uv run pytest` in `interactive_agents/user_agent` replays every case: the drafter gives the
recorded document and the reviewers find nothing.

## Add or refresh a case

From a chat session on user_agent's engine, saved as `{"session": ..., "events": [...]}`. A session is its user's
own: record only your own, or with its owner's agreement.

```sh
uv run python tools/record_ua_case.py .evals/ua_sessions/<session>.json        # lists the session's stage runs
uv run python tools/record_ua_case.py .evals/ua_sessions/<session>.json --call <call-id> --id <case-id> \
    --project <project> --replace <login>=example-user
```

The recorder calls nothing. It replaces the project, each `--replace` pair, emails, addresses, account IDs and
anything like a token. Then write the case's `x_expect`.
