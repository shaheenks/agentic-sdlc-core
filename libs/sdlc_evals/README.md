# sdlc_evals

Recorded evaluation cases for the platform's agents ([DEC-0031](../../spec/decisions/DEC-0031.md)). Each agent's
`evals/` folder uses it; no agent imports it at runtime, so it never ships in an engine.

A case is an ADK eval case in an eval set file (`*.evalset.json`, ADK's format): the run's session state and message,
plus four extension fields:

| Field | Holds |
|---|---|
| `x_frozen_at` | When the recorded run happened; the workflow's clock is frozen there (`frozen_clock`) |
| `x_tape` | Every tool call the run made, in order: tool, arguments, result, and whether a deterministic step (`step`) or the model (`model`) made it |
| `x_expect` | What a good answer does; the agent's checks read it |
| `x_recorded` | What the model answered when the tape was recorded, for reference |

Replaying a case runs the agent's real workflow with the real model:

- `ReplayCaller` answers the deterministic steps from the tape, by tool and exact arguments. A call the tape does not
  hold raises `StaleTape`: the workflow changed since the recording, and the run stops rather than pass on other data.
  Writes are listed and never made, answered from the tape or by the agent's stub.
- `ReplayToolset` gives the model the MCP server's tool declarations and answers its reads from the tape, the same
  arguments first, then the next recorded call of that tool; a tool the tape never called answers `not_recorded`, and
  the run lists it.
- `run_case` runs a case three times and passes it when two runs pass every check; a crashed run is a failed run.
- `results_json` is one eval run's results file: every run's checks, answer, writes and reads.

Common checks: `check_writes` (exactly the expected writes), `check_mentions` (each group of words is mentioned),
`check_no_personal_data` (no email address or token in what the run wrote), and `judge` (a model judges a rubric).

```sh
cd libs/sdlc_evals && uv run pytest
```
