---
type: Component
title: "Live tasks"
description: "A nightly Cloud Run job in development that runs each SDLC stage from a fixed input on the test team live-tasks as its test user, follows each run to its end, checks it as the recorded cases are checked, writes the results under evaluations/live/ and cleans up; with a small target service for the operations stages. Tracked, never gating."
tags: [component, evaluation, quality, platform]
status: draft
x-layer: platform
x-folder: live_tasks/
x-depends-on: [/components/user-agent, /components/event-gateway, /components/ci-workflow-agent, /components/operations-agent, /components/agent-runtime, /components/artifact-store, /components/secrets, /components/observability]
x-satisfies: [/requirements/non-functional/NFR-HOST-001, /requirements/non-functional/NFR-ARCH-003, /requirements/non-functional/NFR-SEC-006]
---

# Purpose

Recorded cases replay fixed tool results, so they cannot see a changed model, tool, provider or deployment. The live
tasks run the real platform end to end each night in development and say when a stage stopped working or got worse
([DEC-0031](../decisions/DEC-0031.md), [DEC-0032](../decisions/DEC-0032.md)).

# Responsibilities

- Run each task of the night from its fixed input, independently of the others:
  - features and stories, design, plan: a session on the user_agent engine opened as the test user with the team set,
    the workflow run with fixed arguments, each review round answered "keep";
  - implementation: a feature pull request on the test control repository merged in place of the test team's person,
    carrying the fixed plan unchanged, and its merge simulated;
  - security and quality reviews: an empty commit on the seeded review pull request and a simulated `synchronize`;
  - deployment check and alert triage: a new revision of the target service and a burst of 5xx from it, followed by
    the real Cloud Monitoring events.
- Find each event agent's run among its engine's sessions of the system user and follow it until the event runner's
  record says it ended.
- Check each run with the recorded cases' checks that hold for a live run, a rubric judged by a model included.
- Write the night's results to `evaluations/live/` of the artifact bucket and one audit record per task.
- Close the night's implementation pull request, delete its branch and resolve the night's Jira tasks.

# Out of scope

- Blocking a merge: the recorded cases do that in CI.
- Approving or merging any agent's work: the agents still never merge.
- Any system outside the test team's.

# Interfaces

- Provides: the job `sdlc-<env>-live-tasks` on a Cloud Scheduler schedule, and the service `sdlc-<env>-live-target`
  (`/` and `/healthz` 200, `/fail` 500), from one image.
- Consumes: the user_agent engine's `:query` and `:streamQuery`; the event engines' sessions (REST); the event
  gateway's `/simulate` as the `live_tasks` surface; GitHub's and Jira's REST APIs with tokens limited to the test
  systems; Cloud Run's Admin API for the target; the judge model on Vertex AI.

# Depends on

- [user_agent](user-agent.md), [ci_workflow_agent](ci-workflow-agent.md) and
  [operations_agent](operations-agent.md), on [Agent Runtime](agent-runtime.md)
- [Event Gateway](event-gateway.md)
- [Artifact Store](artifact-store.md)
- [Secrets](secrets.md)
- [Observability](observability.md)

# Owns

- The night's results under `evaluations/live/`, kept 90 days.

# Requirements

- [NFR-HOST-001: Hosted on Google Cloud](../requirements/non-functional/NFR-HOST-001.md)
- [NFR-ARCH-003: Self-contained components](../requirements/non-functional/NFR-ARCH-003.md)
- [NFR-SEC-006: Least-privilege service identities](../requirements/non-functional/NFR-SEC-006.md)

# Realisation

- Folder `live_tasks/` (phase 7 milestone 4): the tasks of development in `src/live_tasks/tasks/dev.yaml`, with the
  values seeded once by hand on the test systems; `infra/gcp/live_tasks.tf` for the job, its schedule, its service
  account and grants, and the target service. The job's account may name any user on the user_agent engine, as
  sdlc_ui's may, a trust kept to development ([DEC-0032](../decisions/DEC-0032.md)).
