# Environment variables

Every component reads its settings from environment variables and refuses to start when a required one is missing
or unsafe (fail closed). Settings that relax security (`none` auth, local folders instead of buckets, in-process
runs) are accepted only when `SDLC_ENV=local`.

- **Local**: [docker-compose.yml](../docker-compose.yml) with `compose/local.env` or `compose/gcp-dev.env`.
- **Google Cloud**: Terraform in [infra/gcp](../infra/README.md) sets them on each Cloud Run service and job
  (column *GCP*); the engines' `deploy.py` sets them on Agent Runtime. Secrets come from Secret Manager as
  environment variables; never put a secret in a file in this repository.

Common to every Python service:

| Variable | Default | Meaning |
|---|---|---|
| `SDLC_ENV` | `local` | Environment name (`local`, `dev`); the active configuration bundle must be for it |
| `LOG_LEVEL` | `INFO` | Minimum log level |
| `PORT` | per service | Port to listen on (Cloud Run sets it) |
| `HOST` | `0.0.0.0` | Interface to listen on |
| `CONFIG_REFRESH_SECONDS` | `30` | How often services that read configuration re-check `active.json` |

## user_agent_mcp

| Variable | Default | GCP | Meaning |
|---|---|---|---|
| `CONFIG_SOURCE` | required | `gs://<config bucket>` | Published bundles: a folder or `gs://<bucket>[/prefix]` |
| `STORE_MOUNT_PATH` | required | `/data/store` | Mount of the artifact bucket (`artifacts/users/`, `secrets/users/`) |
| `PUBLIC_URL` | `http://localhost:$PORT` | service URL | Audience of callers' ID tokens; protected-resource metadata |
| `SDLC_UI_URL` | - | `sdlc_ui_url` | Base of `connection_start` links |
| `DATA_ENCRYPTION_KEY` | - | secret `data-encryption-key` | Base64 of 32 bytes; without it secrets cannot be saved |
| `DATA_ENCRYPTION_KEY_VERSION` | `1` | - | Recorded with each encrypted secret |
| `KNOWLEDGE_SEARCH_URL` | - | knowledge_search URL | Empty: knowledge tools answer `knowledge_unavailable` |
| `KNOWLEDGE_AUTH` | `id_token` | `id_token` | `none` only locally |
| `VERGILIUS_SEARCH_URL` | - | - (not set yet) | The Vergilius search backend, operated outside this platform; empty: `vergilius_search` answers `vergilius_unavailable` ([DEC-0033](../spec/decisions/DEC-0033.md)) |
| `VERGILIUS_AUTH` | `id_token` | `id_token` | `none` only locally (for example through `gcloud run services proxy`) |
| `VERGILIUS_MCP_PROTOCOL` | `2025-11-25` | - | The MCP revision sent to the backend (Vergilius's server accepts up to 2025-11-25) |

## event_agent_mcp

| Variable | Default | GCP | Meaning |
|---|---|---|---|
| `CONFIG_SOURCE` | required | `gs://<config bucket>` | Published bundles |
| `STORE_MOUNT_PATH` | required | `/data/store` | Mount of the artifact bucket (`artifacts/system/`) |
| `PUBLIC_URL` | `http://localhost:8081` | service URL | Audience of callers' ID tokens |
| `SYSTEM_TOKEN_<PROVIDER>` | - | `SYSTEM_TOKEN_GITHUB` (secret `system-pat-github`), `SYSTEM_TOKEN_JIRA_CLOUD` (`system-pat-jira`) | Machine users' tokens, by provider ID upper-cased |
| `WORKSPACE_MODE` | - | `job` | `job`, `local` (local only) or empty (no Code Workspace) |
| `WORKSPACE_JOB` | - | `projects/<p>/locations/<r>/jobs/sdlc-dev-code-workspace` | The Code Workspace job |
| `WORKSPACE_TIMEOUT_SECONDS` | `1200` | set | One execution's limit |

## event_gateway (service and the event runner job)

| Variable | Default | GCP | Meaning |
|---|---|---|---|
| `CONFIG_SOURCE` | required | `gs://<config bucket>` | Published bundles |
| `PUBLIC_URL` | required | service URL | Audience of callers' ID tokens (`/simulate`, `/a2a`) |
| `AGENT_URLS` | `AGENT_URLS` or `AGENT_URL` | each event agent's engine URL | `ci_workflow_agent=<URL>,operations_agent=<URL>` (DEC-0030) |
| `AGENT_URL` | - | - | ci_workflow_agent's engine (`https://<region>-aiplatform.googleapis.com/v1/<engine>`) when `AGENT_URLS` does not name it, as for a gateway started by hand |
| `AGENT_AUTH` | `google` | `google` | `none` only locally |
| `EVENTS_BUCKET` | required on GCP | events bucket | Where `events/` lives |
| `EVENTS_DIR` | - | - | A folder instead of `EVENTS_BUCKET`, local only |
| `TASKS_MODE` | `job` | `job` | `job` (an event runner execution per run) or `inline` (local only) |
| `RUNNER_JOB` | required in `job` mode | `projects/<p>/locations/<r>/jobs/sdlc-dev-event-runner` | The event runner job |
| `MAX_RUNS_PER_TEAM` | `5` | - | Runs of one team in progress at once |
| `RUN_JOB` | - | set per execution | The event runner's run: `jobs/<run>.json` |
| `WEBHOOK_SECRET_<PROVIDER>` | - | `WEBHOOK_SECRET_GITHUB` (secret `webhook-github`), `WEBHOOK_SECRET_GOOGLE_CLOUD` (secret `webhook-google-cloud`) | Verifies webhook signatures; Cloud Monitoring's basic-auth password |
| `SYSTEM_TOKEN_<PROVIDER>` | - | `SYSTEM_TOKEN_GITHUB` | Reads pull requests for simulated events and requests |

## a2a_router

| Variable | Default | GCP | Meaning |
|---|---|---|---|
| `CONFIG_SOURCE` | required | `gs://<config bucket>` | Published bundles |
| `PUBLIC_URL` | required | service URL | Published in the agent card |
| `AGENT_URL` | required | user_agent's engine URL | Agent Runtime engine |
| `AGENT_AUTH` | `google` | `google` | `none` against a local runtime |
| `STORE_BUCKET` | required on GCP | artifact bucket | Tasks and conversations under `a2a/` |
| `STORE_DIR` | - | - | A folder instead, local only |
| `SDLC_UI_URL` | - | `sdlc_ui_url` | Linked from long workflow questions |

## knowledge_search

| Variable | Default | GCP | Meaning |
|---|---|---|---|
| `KNOWLEDGE_STORE` | - | `gs://<knowledge bucket>` | The published stores; empty: read `KNOWLEDGE_PATH` once |
| `KNOWLEDGE_REFRESH_SECONDS` | `300` | `knowledge_refresh_seconds` | How often `current.json` is checked for a new store |
| `KNOWLEDGE_PATH` | `/app/knowledge` | - | Without `KNOWLEDGE_STORE` (locally): the store's folder |
| `PUBLIC_URL` | `http://localhost:$PORT` | service URL | Audience of callers' ID tokens |
| `ALLOWED_CALLERS` | required with `id_token` | the MCP servers' service accounts | Comma-separated callers |
| `CALLER_AUTH` | `id_token` | `id_token` | `none` only locally |
| `EMBEDDINGS` | `vertex` | `vertex` | `vertex` or `hash`; must match the store |
| `GOOGLE_CLOUD_PROJECT` | - | project | Vertex AI project |
| `VERTEX_LOCATION` | `europe-west3` | `europe-west3` | Embedding region |
| `EMBEDDING_MODEL`, `EMBEDDING_DIMENSIONS` | `gemini-embedding-001`, `768` | defaults | Must match the store |

## knowledge_ingest (Cloud Run job)

| Variable | Default | Meaning |
|---|---|---|
| `CONFIG_SOURCE` | - | Published bundles (or `--config`) |
| `KNOWLEDGE_STORE` | - | Publish to this `gs://<knowledge bucket>` or folder (or `--publish`); the job sets it |
| `KNOWLEDGE_PATH` | `.data/knowledge` | Output folder (or `--out`), without `KNOWLEDGE_STORE` |
| `EMBEDDINGS` | `vertex` | `vertex` or `hash` |
| `GOOGLE_CLOUD_PROJECT`, `VERTEX_LOCATION` | -, `europe-west3` | Vertex AI and Secret Manager |
| `EMBEDDING_MODEL`, `EMBEDDING_DIMENSIONS` | `gemini-embedding-001`, `768` | Must match knowledge_search |
| `EXTRACTION` | `vertex` | Anything else turns concept extraction off |
| `EXTRACT_MODEL`, `EXTRACT_LOCATION` | `gemini-3.8-flash`, `eu` | Concept extraction model |
| `INGEST_SECRET_<NAME>` | - | Local only: a source's read token instead of Secret Manager |

## code_workspace (Cloud Run job)

| Variable | Default | GCP | Meaning |
|---|---|---|---|
| `STORE_MOUNT_PATH` | required | `/data/store` | Mount of the artifact bucket |
| `REQUEST_PATH` | set per execution | by event_agent_mcp | `artifacts/system/runs/<run>/workspace-<n>` |
| `WORKSPACE_MODE` | `system` | default | The only mode |
| `SYSTEM_TOKEN_<PROVIDER>` | - | `SYSTEM_TOKEN_GITHUB` | Machine user's token, given to git as an HTTP header only |
| `WORKSPACE_TIMEOUT_SECONDS` | `1100` | set | All commands of one execution |
| `WORKSPACE_GIT_NAME`, `WORKSPACE_GIT_EMAIL` | `ci_workflow_agent` | defaults | Commit author |

## user_agent (Agent Runtime; local server on 8085)

Set by [deploy.py](../interactive_agents/user_agent/deploy.py) from its flags and `terraform output`.

| Variable | Default | Meaning |
|---|---|---|
| `SDLC_MCP_URL` | `http://127.0.0.1:8080/mcp` | user_agent_mcp's MCP endpoint |
| `SDLC_MCP_AUDIENCE` | the URL without `/mcp` | Audience of the runtime's ID token |
| `SDLC_CALLER_AUTH` | `id_token` | `none` against a local user_agent_mcp in `trusted_header` mode |
| `SDLC_MCP_TIMEOUT` | `30` (deploy: `60`) | Seconds per MCP call |
| `SDLC_EVENTS_URL`, `SDLC_EVENTS_AUDIENCE` | - | The event gateway, for implementation and review requests over A2A; unset: requests answer `unavailable` |
| `SDLC_AGENT_MODEL` | `gemini-3.8-flash` | Chat, drafting and revising model |
| `SDLC_REVIEW_MODEL` | `gemini-3.5-flash` | Fresh-context reviewers' model |
| `SDLC_MODEL_LOCATION` | `eu` | Vertex AI location of the models |
| `SDLC_SKILLS_DIR` | packaged | Skills folder override |
| `GOOGLE_CLOUD_PROJECT` | set by Agent Runtime | Vertex AI project |

## ci_workflow_agent (Agent Runtime)

| Variable | Default | Meaning |
|---|---|---|
| `SDLC_MCP_URL` | `http://127.0.0.1:8081/mcp` | event_agent_mcp |
| `SDLC_MCP_AUDIENCE` | the URL without `/mcp` | Audience of the runtime's ID token |
| `SDLC_CALLER_AUTH` | `id_token` | `none` only against a local event_agent_mcp |
| `SDLC_MCP_TIMEOUT` | `60` (deploy: `1300`) | Seconds per MCP call (a Code Workspace run takes minutes) |
| `SDLC_AGENT_MODEL`, `SDLC_REVIEW_MODEL` | `gemini-3.8-flash`, `gemini-3.5-flash` | Implementing and reviewing models |
| `SDLC_MODEL_LOCATION` | `eu` | Vertex AI location |
| `SDLC_SKILLS_DIR` | packaged | Skills folder override |

## operations_agent (Agent Runtime, its own engine)

| Variable | Default | Meaning |
|---|---|---|
| `SDLC_MCP_URL` | `http://127.0.0.1:8081/mcp` | event_agent_mcp |
| `SDLC_MCP_AUDIENCE` | the URL without `/mcp` | Audience of the runtime's ID token |
| `SDLC_CALLER_AUTH` | `id_token` | `none` only against a local event_agent_mcp |
| `SDLC_MCP_TIMEOUT` | `60` (deploy: `120`) | Seconds per MCP call |
| `SDLC_AGENT_MODEL`, `SDLC_MODEL_LOCATION` | `gemini-3.8-flash`, `eu` | The analysts' model and its Vertex AI location |
| `SDLC_SKILLS_DIR` | packaged | Skills folder override |

## live_tasks (Cloud Run job, nightly; DEC-0032)

The same image is the target service with `LIVE_TASKS_COMMAND=serve-target` (and `PORT`).

| Variable | Default | Meaning |
|---|---|---|
| `SDLC_ENV` | `dev` | Chooses the packaged `tasks/<env>.yaml` |
| `GOOGLE_CLOUD_PROJECT`, `REGION` | required, `europe-west3` | Project and region |
| `USER_AGENT_ENGINE`, `EVENT_AGENT_ENGINE`, `OPERATIONS_AGENT_ENGINE` | required | Agent Runtime resources |
| `EVENT_GATEWAY_URL` | required | `/simulate`, as the `live_tasks` surface |
| `ARTIFACT_BUCKET` | required | Results (`evaluations/live/`) |
| `EVENTS_BUCKET` | required | The event runner's run records (`events/runs/`) |
| `TARGET_URL` | - | The target service; without it, the alert triage task cannot run |
| `LIVE_USER_ID`, `LIVE_USER_EMAIL` | required | The test user |
| `LIVE_GITHUB_TOKEN` | required (secret `live-tasks-github`) | A token limited to the two test repositories |
| `LIVE_JIRA_URL`, `LIVE_JIRA_EMAIL`, `LIVE_JIRA_TOKEN` | - (secret `live-tasks-jira`) | The cleanup of the test project's tasks |
| `JUDGE_MODEL`, `MODEL_LOCATION` | -, `eu` | The rubrics' judge; without it, rubrics are skipped |
| `LIVE_TASKS` | - | Only these tasks, comma-separated |
| `SDLC_COMMIT` | `unknown` | The image's commit, in the results' names |

## sdlc_ui

| Variable | Default | GCP | Meaning |
|---|---|---|---|
| `PORT` | `8080` | set by Cloud Run | Port to listen on |
| `BIND_HOST` | `0.0.0.0` | - | Address to listen on (not `HOSTNAME`, which shells and container runtimes set to the machine's name) |
| `KEEP_ALIVE_TIMEOUT` | Next's default | - | Milliseconds an idle connection is kept open |
| `SDLC_AUTH` | `iap` | `iap` | `iap`, or `local` with the two variables below (local only) |
| `SDLC_LOCAL_USER_ID`, `SDLC_LOCAL_USER_EMAIL` | - | - | The fixed local user |
| `SDLC_IAP_AUDIENCE` | - | `/projects/<number>/locations/<region>/services/sdlc-ui` | IAP assertion audience |
| `SDLC_AGENT_URL` | - | user_agent's engine URL | Or `http://user-agent:8085/v1/local` |
| `SDLC_AGENT_AUTH` | `google` | `google` | `none` locally |
| `SDLC_MCP_URL` | - | user_agent_mcp URL | Its HTTP API |
| `SDLC_MCP_AUTH` | `id_token` | `id_token` | `none` locally |
| `SDLC_EVENTS_URL` | - | event_gateway URL | Events page; unset hides it |
| `SDLC_EVENTS_AUTH` | `id_token` | `id_token` | `none` locally |

## Terraform inputs (`infra/gcp/dev.tfvars`)

| Variable | Meaning |
|---|---|
| `project_id`, `env`, `region` | Project, environment name (`dev`), region (`europe-west3`) |
| `artifact_retention_days`, `subnet_cidr` | Lifecycle of `artifacts/`, `a2a/` and the events bucket (7 days); the platform subnet |
| `user_agent_mcp_image`, `user_agent_mcp_ingress` | Image; ingress (all until sdlc_ui is the only caller) |
| `sdlc_ui_image`, `sdlc_ui_url`, `sdlc_ui_users`, `sdlc_ui_testers` | sdlc_ui; who passes IAP; who may impersonate it for testing |
| `iap_oauth_client_id` | IAP's own OAuth client (its secret: Secret Manager `iap-oauth-client-secret`) |
| `agent_engine` | user_agent's engine resource name |
| `event_agent_mcp_image`, `event_agent_mcp_ingress`, `code_workspace_image` | Unattended runs' MCP server and job |
| `event_gateway_image`, `event_agent_engine` | The gateway (and the event runner job) and ci_workflow_agent's engine |
| `a2a_router_image` | The A2A router |
| `knowledge_search_image`, `knowledge_ingest_image` | Knowledge Search's image; the ingest job's image |
| `knowledge_refreshers`, `knowledge_refresh_schedule`, `knowledge_refresh_time_zone` | Who may run the ingest job by hand; when it runs on its own (`""`: by hand only) |
| `knowledge_refresh_seconds` | How often Knowledge Search checks for a new store (300) |
| `team_artifact_retention_days` | Lifecycle of each team artifact version under `artifacts/teams/` (30; DEC-0030) |
| `operations_agent_engine` | operations_agent's engine resource name (DEC-0030) |
| `ops_alerts_enabled`, `ops_error_ratio_threshold`, `ops_latency_threshold_ms` | The alert policies and their webhook channel (off until `webhook-google-cloud` has a version); the 5xx share (0.05) and p95 latency (5000 ms) above which an alert opens |
| `ci_github_repository` | The GitHub repository whose workflows run the recorded cases as the evaluation service account (DEC-0031); empty: no CI identity |
| `billing_account`, `vertex_ai_monthly_budget` | The Vertex AI budget alert's billing account (empty: no budget) and monthly amount (100) |
| `live_tasks_image` | The live tasks' job and target service (DEC-0032) |
| `live_tasks_schedule`, `live_tasks_time_zone`, `live_tasks_runners` | When the night starts (`0 2 * * *`, Europe/Berlin; `""`: by hand only); who may start one by hand |
| `live_user_id`, `live_user_email` | The test user, as whom the job opens user_agent sessions |
| `live_jira_url`, `live_jira_email` | The test project's Jira site and the account of the `live-tasks-jira` secret |
| `live_tasks_judge_model` | The rubrics' judge (`gemini-3.8-flash`) |

An empty image or engine variable leaves that service out.
