"""`sdlc-live-tasks run`: one night of live tasks (DEC-0032); `sdlc-live-tasks serve-target`: the target service.
Without an argument, LIVE_TASKS_COMMAND chooses (default run).

`run` reads its settings from the environment (live_tasks/README.md), writes the night's results to
`evaluations/live/<time>-<commit>.json` of the artifact bucket and logs one audit record per task
(`live_task.finished`). It exits 0 when every task ran (passed, failed or skipped) and 1 when a task could not run:
live tasks are tracked, never gating.
"""

import argparse
import asyncio
import json
import os
import sys
from importlib import resources
from pathlib import Path
from typing import Any

import httpx
import yaml
from sdlc_logging import audit, configure_logging

from live_tasks.clients import Bucket, CloudRun, Engine, Gateway, GitHub, Jira
from live_tasks.night import Clients, Night, Settings, report

SERVICE = "live-tasks"


def need(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise SystemExit(f"{name} is not set")
    return value


def plan_of(path: str | None, env: str) -> dict[str, Any]:
    if path:
        return yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return yaml.safe_load(resources.files("live_tasks").joinpath(f"tasks/{env}.yaml").read_text(encoding="utf-8"))


class GoogleTokens:
    """The job's own access token and ID tokens (its service account on Cloud Run; ADC elsewhere)."""

    def __init__(self) -> None:
        self._credentials = None
        self._ids: dict[str, Any] = {}

    async def access(self) -> str:
        import google.auth
        import google.auth.transport.requests

        if self._credentials is None:
            self._credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
        if not self._credentials.valid:
            await asyncio.to_thread(self._credentials.refresh, google.auth.transport.requests.Request())
        return self._credentials.token

    def id_for(self, audience: str):
        async def token() -> str:
            import google.auth.transport.requests
            import google.oauth2.id_token

            request = google.auth.transport.requests.Request()
            return await asyncio.to_thread(google.oauth2.id_token.fetch_id_token, request, audience)

        return token


def commit() -> str:
    return os.environ.get("SDLC_COMMIT", "unknown")[:12]


async def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="sdlc-live-tasks run")
    parser.add_argument("--tasks", help="the tasks file (default: the packaged tasks/<SDLC_ENV>.yaml)")
    parser.add_argument("--only", action="append", help="only this task (repeatable); also LIVE_TASKS=a,b")
    args = parser.parse_args(argv)
    env = os.environ.get("SDLC_ENV", "dev")
    plan = plan_of(args.tasks, env)
    only = args.only or [t for t in os.environ.get("LIVE_TASKS", "").split(",") if t]
    region = os.environ.get("REGION", "europe-west3")
    project = need("GOOGLE_CLOUD_PROJECT")
    tokens = GoogleTokens()
    target_url = os.environ.get("TARGET_URL", "")
    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, read=300.0)) as http:
        target_token = tokens.id_for(target_url) if target_url else None

        async def hit(path: str) -> int:
            headers = {"Authorization": f"Bearer {await target_token()}"} if target_token else {}
            try:
                return (await http.get(f"{target_url}{path}", headers=headers, timeout=10.0)).status_code
            except httpx.HTTPError:
                return 0

        judge = None
        genai = None  # kept for the whole night: a collected Client closes the HTTP client its models use
        if os.environ.get("JUDGE_MODEL"):
            from google.genai import Client

            genai = Client(vertexai=True, project=project, location=os.environ.get("MODEL_LOCATION", "eu"))
            judge = (genai.aio.models, os.environ["JUDGE_MODEL"])
        jira = None
        if os.environ.get("LIVE_JIRA_TOKEN"):
            jira = Jira(http, need("LIVE_JIRA_URL"), need("LIVE_JIRA_EMAIL"), os.environ["LIVE_JIRA_TOKEN"])
        gateway_url = need("EVENT_GATEWAY_URL")
        clients = Clients(
            user_agent=Engine(http, need("USER_AGENT_ENGINE"), region, tokens.access),
            engines={
                "ci_workflow_agent": Engine(http, need("EVENT_AGENT_ENGINE"), region, tokens.access),
                "operations_agent": Engine(http, need("OPERATIONS_AGENT_ENGINE"), region, tokens.access),
            },
            gateway=Gateway(
                http, gateway_url, tokens.id_for(gateway_url), need("LIVE_USER_ID"), need("LIVE_USER_EMAIL")
            ),
            github=GitHub(http, need("LIVE_GITHUB_TOKEN")),
            bucket=Bucket(http, need("ARTIFACT_BUCKET"), tokens.access),
            events=Bucket(http, need("EVENTS_BUCKET"), tokens.access),
            cloud_run=CloudRun(http, tokens.access),
            jira=jira,
            hit=hit if target_url else None,
            judge=judge,
        )
        settings = Settings(os.environ["LIVE_USER_ID"], os.environ["LIVE_USER_EMAIL"], project, region, target_url)
        night = Night(plan, clients, settings)
        results = await night.run(only)
        body = report(results, night, commit())
        for result in results:
            audit(
                "live_task.finished",
                task=result.id,
                stage=result.stage,
                status=result.status,
                seconds=result.seconds,
                night=night.night,
            )
        text = json.dumps(body, indent=1, default=str) + "\n"
        await clients.bucket.create(f"evaluations/live/{night.start:%Y%m%dT%H%M%SZ}-{body['commit']}.json", text)
    for result in results:
        failed = [c["name"] for c in result.checks if not c["passed"]]
        print(f"{result.status.upper():8} {result.id}  {result.detail or ', '.join(failed)}", flush=True)
    print(f"{body['passed']} of {body['ran']} tasks passed that ran, {len(results)} in all", flush=True)
    return 1 if any(r.status == "error" for r in results) else 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    configure_logging(SERVICE)
    # The command: the first argument, else LIVE_TASKS_COMMAND (how the image's target service is chosen), else run.
    command, rest = (argv[0], argv[1:]) if argv else (os.environ.get("LIVE_TASKS_COMMAND", "run"), [])
    if command == "run":
        return asyncio.run(run(rest))
    if command == "serve-target":
        from live_tasks.target import serve

        serve(int(os.environ.get("PORT", "8080")))
        return 0
    print("usage: sdlc-live-tasks run [--tasks FILE] [--only ID] | serve-target", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
