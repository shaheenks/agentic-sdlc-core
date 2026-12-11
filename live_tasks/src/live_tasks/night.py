"""One night of live tasks (DEC-0032): each task from its fixed input, its run followed to its end, checked.

- `chat`: a user_agent workflow in a session opened as the test user, with the team set, as sdlc_ui opens one. The
  chat is asked to run the workflow with fixed arguments; each review round is answered "keep" and any other question
  "no", so nothing is written beyond the test user's own artifacts. The workflow's result is checked.
- `merge_feature`: the implementation. Standing in for the test team's person, the job opens and merges a feature pull
  request on the control repository that carries the fixed plan unchanged (an empty commit), and simulates its merge.
- `review`: an empty commit on the seeded review pull request's branch (once for both reviews), then a simulated
  `synchronize` per review.
- `redeploy`: a new revision of the target service; the deployment check follows from the real ready event.
- `error_burst`: GET /fail on the target for some minutes; the alert triage follows from the real 5xx alert.

The event agents' runs are found among their engine's sessions of the system user, by the team and subscription in
the session's state and the event's subject, and each is followed until the event runner's record says it ended.
"""

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from live_tasks.checks import check_task
from live_tasks.clients import Bucket, CloudRun, Engine, Failed, Gateway, GitHub, Jira

REQUEST_INPUT = "adk_request_input"
EMAIL_KEY, TEAM_KEY, TITLE_KEY = "sdlc_user_email", "sdlc_team", "sdlc_title"  # user_agent's session state
CHAT_ROUNDS = 15  # each answers one question


@dataclass
class Clients:
    user_agent: Engine
    engines: dict[str, Engine]  # by agent: ci_workflow_agent, operations_agent
    gateway: Gateway
    github: GitHub
    bucket: Bucket  # the artifact bucket: results under evaluations/live/
    events: Bucket  # the event gateway's bucket: run records under events/runs/
    cloud_run: CloudRun
    jira: Jira | None = None
    hit: Callable[[str], Awaitable[int]] | None = None  # GET <target><path> with the job's ID token -> status
    judge: Any = None  # (google.genai models, name), or None to skip rubrics


@dataclass
class Settings:
    user_id: str
    email: str
    project: str
    region: str
    target_url: str = ""
    poll_seconds: float = 60.0


@dataclass
class TaskResult:
    id: str
    stage: str
    status: str  # passed | failed | error | skipped
    seconds: float = 0.0
    checks: list[dict[str, Any]] = field(default_factory=list)
    detail: str = ""
    run: dict[str, Any] = field(default_factory=dict)


def record_of(run_id: str) -> str:
    """The event runner's record of a run (event_gateway.runs.record_of), in the event gateway's bucket."""
    return "events/runs/" + re.sub(r"[^A-Za-z0-9_-]", "-", f"{run_id}-run")[:400] + ".json"


def fill(value: Any, seed: dict[str, Any]) -> Any:
    """`{name}` in every string of a task replaced by seed[name]; a list item that is only `{name}` of a list seed
    value becomes that list's items."""
    if isinstance(value, str):
        return re.sub(r"\{(\w+)\}", lambda m: str(seed.get(m.group(1), m.group(0))), value)
    if isinstance(value, list):
        filled: list[Any] = []
        for v in value:
            whole = re.fullmatch(r"\{(\w+)\}", v) if isinstance(v, str) else None
            if whole and isinstance(seed.get(whole.group(1)), list):
                filled.extend(seed[whole.group(1)])
            else:
                filled.append(fill(v, seed))
        return filled
    if isinstance(value, dict):
        return {k: fill(v, seed) for k, v in value.items()}
    return value


def agent_of(subscription: str) -> str:
    return "operations_agent" if subscription.startswith("ops_") else "ci_workflow_agent"


class Night:
    def __init__(self, plan: dict[str, Any], clients: Clients, settings: Settings, now: datetime | None = None):
        self.plan, self.c, self.s = plan, clients, settings
        self.start = now or datetime.now(UTC)
        self.night = f"{self.start:%Y-%m-%d}"
        self.team = plan["team"]
        self.seed = plan.get("seed") or {}
        self.done: dict[str, asyncio.Event] = {t["id"]: asyncio.Event() for t in plan["tasks"]}
        self._review_push: asyncio.Task | None = None
        self.implementation_branch = ""
        self.cleaned: dict[str, Any] = {}

    # The night -------------------------------------------------------------------------------------------------------

    async def run(self, only: list[str] | None = None) -> list[TaskResult]:
        tasks = [t for t in self.plan["tasks"] if not only or t["id"] in only]
        for t in self.plan["tasks"]:
            if t not in tasks:
                self.done[t["id"]].set()
        results = await asyncio.gather(*(self._task(t) for t in tasks))
        self.cleaned = await self.cleanup()
        return list(results)

    async def _task(self, task: dict[str, Any]) -> TaskResult:
        started = time.monotonic()
        result = TaskResult(task["id"], task["stage"], "error")
        try:
            missing = [n for n in task.get("needs") or () if not self.seed.get(n)]
            if missing:
                result.status, result.detail = "skipped", f"not seeded: {', '.join(missing)}"
                return result
            for other in task.get("after") or ():
                await self.done[other].wait()
            task = fill(task, self.seed)
            outcome, run = await getattr(self, f"_{task['kind']}")(task)
            result.run = run
            checks = await check_task(task, outcome, self.c.judge)
            result.checks = [{"name": c.name, "passed": c.passed, "detail": c.detail} for c in checks]
            result.status = "passed" if all(c.passed for c in checks) else "failed"
        except (Failed, TimeoutError) as exc:
            result.detail = str(exc) or type(exc).__name__
        except Exception as exc:  # a broken task is reported; the others go on
            result.detail = f"{type(exc).__name__}: {exc}"[:300]
        finally:
            result.seconds = round(time.monotonic() - started, 1)
            self.done[task["id"]].set()
        return result

    # user_agent ------------------------------------------------------------------------------------------------------

    async def _chat(self, task: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        engine, uid = self.c.user_agent, self.s.user_id
        state = {EMAIL_KEY: self.s.email, TEAM_KEY: self.team, TITLE_KEY: f"Live task {task['id']} {self.night}"}
        session = await engine.query("async_create_session", {"user_id": uid, "state": state})
        sid = session["id"] if isinstance(session, dict) else str(session)
        workflow = task["workflow"]
        message: Any = (
            f"Run the {workflow} workflow now, with exactly these arguments and nothing else; do not ask me first: "
            + json.dumps(task["args"])
        )
        result: dict[str, Any] = {}
        first_round: list[dict[str, Any]] | None = None
        questions: list[str] = []
        for _ in range(CHAT_ROUNDS):
            pending = None
            async for item in engine.stream(
                "async_stream_query", {"user_id": uid, "session_id": sid, "message": message}
            ):
                for part in ((item.get("content") or {}).get("parts")) or ():
                    call = part.get("function_call") or part.get("functionCall")
                    response = part.get("function_response") or part.get("functionResponse")
                    if call and call.get("name") == REQUEST_INPUT:
                        pending = call
                        payload = (call.get("args") or {}).get("payload") or {}
                        if payload.get("kind") == "review_findings" and first_round is None:
                            first_round = list(payload.get("findings") or [])
                    elif response and response.get("name") == workflow and isinstance(response.get("response"), dict):
                        result = response["response"]
            if pending is None:
                break
            kind = ((pending.get("args") or {}).get("payload") or {}).get("kind", "")
            questions.append(kind)
            answer = "keep" if kind == "review_findings" else "no"
            message = {
                "role": "user",
                "parts": [
                    {
                        "function_response": {
                            "id": pending.get("id"),
                            "name": REQUEST_INPUT,
                            "response": {"result": answer},
                        }
                    }
                ],
            }
        outcome = {
            "output": result,
            "document": str(result.get("document") or ""),
            "first_round_findings": first_round or [],
            "questions": questions,
        }
        return outcome, {"session": sid, "questions": questions}

    # ci_workflow_agent -----------------------------------------------------------------------------------------------

    async def _merge_feature(self, task: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        gh, control = self.c.github, self.plan["control_repo"]
        control_id = self.seed["control_id"]
        branch = f"agentic-sdlc/feature/{control_id}"
        await self._clean_implementation(branch)
        main = await gh.head(control, "main")
        if not main:
            raise Failed(f"{control} has no main")
        commit = await gh.empty_commit(control, main, f"Live tasks {self.night}: the fixed plan of {control_id}, again")
        await gh.set_branch(control, branch, commit)
        title = f"Live tasks {self.night}: implement {control_id}"
        body = "The nightly live tasks merge this in place of the test team's person (DEC-0032); the plan is unchanged."
        number = await gh.open_pull(control, branch, "main", title, body)
        await gh.merge(control, number, title)
        await gh.delete_branch(control, branch)
        self.implementation_branch = branch
        await self.c.gateway.simulate(self.team, task["subscription"], control, number, "closed")
        return await self._follow(task, lambda subject: subject == f"{control}#{number}")

    async def _clean_implementation(self, branch: str) -> None:
        """An earlier night's implementation pull request and branch, closed and deleted, so tonight starts afresh."""
        gh, app = self.c.github, self.plan["app_repo"]
        for pull in await gh.open_pulls(app, branch):
            await gh.close(app, int(pull["number"]))
        await gh.delete_branch(app, branch)

    async def _review(self, task: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        app, number = self.plan["app_repo"], int(self.seed["review_pr"])
        if self._review_push is None:  # one new commit for both reviews
            self._review_push = asyncio.ensure_future(self._push_review(app, number))
        await self._review_push
        await self.c.gateway.simulate(self.team, task["subscription"], app, number, "synchronize")
        return await self._follow(task, lambda subject: subject == f"{app}#{number}")

    async def _push_review(self, app: str, number: int) -> None:
        gh = self.c.github
        pull = await gh.pull_request(app, number)
        if pull.get("state") != "open":
            raise Failed(f"{app}#{number} is not open")
        head = pull["head"]
        commit = await gh.empty_commit(app, head["sha"], f"Live tasks {self.night}: review again")
        await gh.set_branch(app, head["ref"], commit)

    # operations_agent ------------------------------------------------------------------------------------------------

    def _target(self) -> str:
        return f"projects/{self.s.project}/locations/{self.s.region}/services/{self.plan['target_service']}"

    async def _redeploy(self, task: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        revision = await self.c.cloud_run.redeploy(self._target(), self.night)
        return await self._follow(task, lambda subject: subject.endswith(f"/revision/{revision}"))

    async def _error_burst(self, task: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        if self.c.hit is None:
            raise Failed("no client for the target service")
        since = datetime.now(UTC)
        end = time.monotonic() + 60 * float(task.get("burst_minutes", 9))
        failures = 0
        while time.monotonic() < end:
            statuses = await asyncio.gather(self.c.hit("/fail"), self.c.hit("/fail"), self.c.hit("/"))
            failures += sum(1 for s in statuses if s >= 500)
            await asyncio.sleep(2)
        if not failures:
            raise Failed("the target answered no 5xx during the burst")
        service = self.plan["target_service"]
        return await self._follow(task, lambda subject: f"/service/{service}/incident/" in subject, since=since)

    # Following a run -------------------------------------------------------------------------------------------------

    async def _follow(
        self, task: dict[str, Any], match: Callable[[str], bool], since: datetime | None = None
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Waits for the run of `task`'s subscription for this team whose event subject matches, until its record says
        it ended; returns its outcome (the record's result, the model's last JSON answer) and where to find it."""
        sub = task["subscription"]
        engine = self.c.engines[agent_of(sub)]
        since = since or self.start
        deadline = time.monotonic() + 60 * float(task.get("limit_minutes", 20))
        while True:
            for session in await engine.sessions(since - timedelta(minutes=1)):
                state = session.get("sessionState") or {}
                event = state.get("sdlc_event") or {}
                subject = event.get("subject", "") if isinstance(event, dict) else ""
                if state.get("sdlc_team") != self.team or state.get("sdlc_subscription") != sub or not match(subject):
                    continue
                run_id = str(state.get("sdlc_run_id") or "")
                record = await self.c.events.read(record_of(run_id)) if run_id else None
                if record and record.get("status") not in (None, "running"):
                    events = await engine.events(session["name"])
                    outcome = {"record": record, "output": record.get("result") or {}, "answer": answer_of(events)}
                    return outcome, {"session": session["name"], "run_id": run_id, "subject": subject}
            if time.monotonic() >= deadline:
                raise TimeoutError(f"no ended {sub} run within {task.get('limit_minutes', 20)} minutes")
            await asyncio.sleep(self.s.poll_seconds)

    # Cleanup ---------------------------------------------------------------------------------------------------------

    async def cleanup(self) -> dict[str, Any]:
        """The night's implementation pull request and branch closed and deleted; its Jira tasks resolved."""
        done: dict[str, Any] = {}
        if self.implementation_branch:
            try:
                await self._clean_implementation(self.implementation_branch)
                done["implementation"] = "closed"
            except Failed as exc:
                done["implementation"] = str(exc)
        if self.c.jira is not None:
            try:
                done["jira"] = await self.c.jira.resolve_created_since(self.plan["jira"]["project"], self.start)
            except Failed as exc:
                done["jira"] = str(exc)
        return done


def answer_of(events: list[dict[str, Any]]) -> dict[str, Any]:
    """The model's last JSON object in a session's events (its skill's answer), or {}."""
    found: dict[str, Any] = {}
    for event in events:
        if event.get("author") in (None, "user"):
            continue
        for part in (event.get("content") or {}).get("parts") or ():
            text = part.get("text")
            if not text or part.get("thought"):
                continue
            body = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
            try:
                value = json.loads(body)
            except ValueError:
                continue
            if isinstance(value, dict):
                found = value
    return found


def report(results: list[TaskResult], night: Night, commit: str) -> dict[str, Any]:
    ran = [r for r in results if r.status in ("passed", "failed")]
    return {
        "kind": "live_tasks",
        "night": night.night,
        "started": night.start.isoformat(),
        "team": night.team,
        "commit": commit,
        "passed": sum(r.status == "passed" for r in results),
        "ran": len(ran),
        "tasks": [r.__dict__ for r in results],
        "cleanup": night.cleaned,
    }
