# live_tasks

The nightly live tasks in development ([DEC-0031](../spec/decisions/DEC-0031.md),
[DEC-0032](../spec/decisions/DEC-0032.md); concept [Live tasks](../spec/components/live-tasks.md)). Each night a
Cloud Run job runs every SDLC stage from a fixed input on the test team `live-tasks`, as its test user, follows each
run to its end, checks it as the recorded cases are checked, and writes the results to `evaluations/live/` of the
artifact bucket, with what the cleanup did. Tracked, never gating.

| Task | Stage | How it starts | What is checked |
|---|---|---|---|
| `features-and-stories` | features and stories | a user_agent session, the workflow with a fixed brief | drafted, template sections, reviewers answered, mentions, no personal data, rubric |
| `design` | design | the same, from the seeded feature | the same |
| `plan` | plan | the same, from the seeded design | the same |
| `implementation` | implementation | a feature pull request on the control repository, merged by the job, its merge simulated | ended, status, mentions, rubric |
| `security-review`, `quality-review` | the two analyses | an empty commit on the seeded review pull request, `synchronize` simulated | ended, status, top severity, mentions, rubric |
| `deployment-check` | operations | a new revision of the target service | ended, outcome, mentions |
| `alert-triage` | operations | 9 minutes of `GET /fail` on the target (after the deployment check) | ended, kind, mentions, rubric |

A user_agent stage answers each review round "keep" and any other question "no", so nothing is written beyond the
test user's own artifacts. The event agents' runs are found among their engine's sessions of the system user, by the
team and subscription in the session's state and the event's subject, and followed until the event runner's record
(`events/runs/`) says they ended. Afterwards the job closes the night's implementation pull request, deletes its
branch, and resolves the Jira tasks created since the night began (searched by a relative time, `created >= -Nm`,
which Jira does not read in the account's time zone). The gateway also starts both reviews of the
night's implementation pull request; those runs are not checked.

## Layout

- `src/live_tasks/tasks/<env>.yaml`: the team, its repositories, the target service, the seed values and the tasks,
  with their expectations. `{name}` in a task is replaced by `seed.name`, and a list item that is
  only `{name}` takes every item of a list seed (`{story_keys}`); a task whose `needs` are not seeded is skipped.
  The plan task needs a feature whose design is merged and whose plan is not: on a planned feature the workflow
  answers that the plan exists.
- `night.py` runs and follows the tasks, `checks.py` checks them (with `libs/sdlc_evals`), `clients.py` holds the
  small REST clients, `target.py` is the target service.
- One image (`Dockerfile`, built from the repository root): the job by default, the target service with
  `LIVE_TASKS_COMMAND=serve-target`.

## Settings (the job)

| Variable | What |
|---|---|
| `SDLC_ENV` | Chooses `tasks/<env>.yaml` (default `dev`) |
| `GOOGLE_CLOUD_PROJECT`, `REGION` | The project and region (default `europe-west3`) |
| `USER_AGENT_ENGINE`, `EVENT_AGENT_ENGINE`, `OPERATIONS_AGENT_ENGINE` | Agent Runtime resources (`projects/.../reasoningEngines/<id>`) |
| `EVENT_GATEWAY_URL` | The event gateway; the job's ID token is minted for it |
| `ARTIFACT_BUCKET` | Results under `evaluations/live/` |
| `EVENTS_BUCKET` | The event runner's run records under `events/runs/` (the event gateway's bucket) |
| `TARGET_URL` | The target service; the job's ID token is minted for it |
| `LIVE_USER_ID`, `LIVE_USER_EMAIL` | The test user (its Google account ID and email) |
| `LIVE_GITHUB_TOKEN` | A fine-grained token limited to the two test repositories (contents and pull requests: write) |
| `LIVE_JIRA_URL`, `LIVE_JIRA_EMAIL`, `LIVE_JIRA_TOKEN` | Optional: the cleanup of the test project's tasks |
| `JUDGE_MODEL`, `MODEL_LOCATION` | The rubric's judge (without it, rubrics are skipped) and its location (default `eu`) |
| `LIVE_TASKS` | Optional: only these tasks, comma-separated (also `--only`) |
| `SDLC_COMMIT` | The image's commit, in the results' names |

Every dependent service URL is above; the job has no other. Exit status: 0 when every task ran (passed, failed or
skipped), 1 when a task could not run.

## Setting up (once, by a person)

1. **The test user**: a Cloud Identity account, `live-tasks@<domain>`, in `config/env/dev/users.yaml` as a member of
   `live-tasks` only (with `live-tasks:lead`), and in `sdlc_ui_users` so it can sign in to sdlc_ui once.
2. **The test Jira project** `LIVE` (team-managed, with Epic, Story and Subtask).
3. **The test user's connections**: signed in to sdlc_ui as the test user, connect Jira and GitHub (a token whose
   account may write to the two test repositories).
4. **Configuration**: publish and activate development's configuration (the team, the user, the `live_tasks` caller,
   `live-tasks` in `simulation.teams`).
5. **Seeding**, as the test user in sdlc_ui, in the team `live-tasks`: draft the features and stories of *Task due
   dates* (the brief in `tasks/dev.yaml`), publish them and merge the control pull request, then the design, then the
   plan for `agentic-sdlc-demo/live-tasks-app`, each merged on `live-tasks-control`. Then open a pull request on
   `live-tasks-app` that adds `server/src/adminAuth.ts` with hard-coded admin credentials, and leave it open. Put the
   feature's control ID, its Jira key and story keys, and the pull request's number under `seed:` in
   `tasks/dev.yaml`.
6. **Secrets**: add versions to `sdlc-dev-live-tasks-github` and `sdlc-dev-live-tasks-jira`.
7. **Terraform**: `live_tasks_image`, `live_user_id`, `live_user_email`, `live_jira_url`, `live_jira_email` (and
   optionally `live_tasks_runners`, `live_tasks_schedule`) in `dev.tfvars`.

Start a night by hand with `gcloud run jobs execute sdlc-dev-live-tasks --region europe-west3` (only some tasks:
`--update-env-vars LIVE_TASKS=design,plan`).

## Tests

```sh
cd live_tasks && uv run pytest
```

The tests fake the engines, the gateway, GitHub, the bucket and Jira, and run the target service locally.
