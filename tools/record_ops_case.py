"""Records an operations_agent eval case from a real run (DEC-0031).

    gcloud storage cp gs://<artifact bucket>/events/jobs/<run>-task.json .evals/jobs/
    uv run python tools/record_ops_case.py .evals/jobs/<run>-task.json --id a2a-router-rollout-failed --project <p>

It replays the run as it happened: the event runner's job file gives the workflow, team, inputs and event; the
workflow's clock is frozen when the run started (the event's time plus the subscription's delay); every read goes to
Google Cloud through event_agent_mcp's own read code (ops.py) with your Application Default Credentials, each window
ending at that time; and the real model diagnoses. Writes are never made. Every call and its result is kept as the
case's tape, with the project, emails, addresses and anything like a token replaced. The case goes into
`event_based_agents/operations_agent/evals/<workflow>.evalset.json`, replacing one with the same ID but keeping its
`x_expect`, which you write after reading what the model answered (`x_recorded`). `tools.json` is refreshed from
event_agent_mcp's tool declarations.

Revisions and executions created after that time are left out; the traffic split is today's.
"""

import argparse
import asyncio
import json
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
EVALS = ROOT / "event_based_agents" / "operations_agent" / "evals"
sys.path.insert(0, str(EVALS))

import harness  # noqa: E402
from event_agent_mcp import ops  # noqa: E402
from event_agent_mcp.errors import ToolError  # noqa: E402
from event_agent_mcp.tools import TOOLS  # noqa: E402
from google.adk.evaluation.eval_case import EvalCase, Invocation, SessionInput  # noqa: E402
from google.adk.evaluation.eval_set import EvalSet  # noqa: E402
from google.adk.tools.base_tool import BaseTool  # noqa: E402
from google.adk.tools.base_toolset import BaseToolset  # noqa: E402
from google.genai import types  # noqa: E402
from operations_agent.agent import DEFAULT_MODEL, DEFAULT_MODEL_LOCATION  # noqa: E402
from sdlc_adk import StepError, gemini  # noqa: E402
from sdlc_adk.event_runs import EVENT, INPUTS, RUN, SUBSCRIPTION, TEAM, WORKFLOW  # noqa: E402
from sdlc_config.compile import compile_config  # noqa: E402
from sdlc_evals import Call, load_eval_set, save_eval_set  # noqa: E402

WINDOWED = ("ops_logs", "ops_metrics", "ops_traces")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
SECRET = re.compile(
    r"(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|Bearer\s+[A-Za-z0-9._-]{20,}|ya29\.[A-Za-z0-9._-]+"
    r"|AIza[0-9A-Za-z_-]{30,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,})"
)
SUBJECT_ID = re.compile(r"\b\d{18,22}\b")


class Scrubber:
    """Replaces the project (ID and number), emails, IP addresses, account IDs and anything like a token."""

    def __init__(self, project: str, number: str):
        self.pairs = [(project, "example-project")] + ([(number, "000000000000")] if number else [])

    def text(self, value: str) -> str:
        for old, new in self.pairs:
            value = value.replace(old, new)
        value = SECRET.sub("[redacted]", value)
        value = EMAIL.sub(lambda m: m.group(0) if m.group(0).endswith("example.com") else "user@example.com", value)
        value = IPV4.sub("203.0.113.10", value)
        return SUBJECT_ID.sub("000000000000000000000", value)

    def __call__(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {self.text(k) if isinstance(k, str) else k: self(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self(v) for v in value]
        return value


def _before(value: Any, at: datetime) -> bool:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")) <= at
    except ValueError:
        return True


class Live:
    """Reads through event_agent_mcp's ops.py with ADC, windows ending at `at`; writes stubbed. Every call is taped."""

    def __init__(self, team: str, config: dict, at: datetime, scrub: Scrubber):
        self.run = SimpleNamespace(team=team, bundle=SimpleNamespace(config=config))
        self.platform = SimpleNamespace(cloud=ops.GoogleCloud())
        self.at, self.scrub = at, scrub
        self.tape: list[Call] = []
        self.writes: list[tuple[str, dict]] = []

    async def read(self, name: str, args: dict[str, Any], by: str) -> Any:
        given = dict(args)
        if name in WINDOWED and not given.get("end"):
            given["end"] = self.at.strftime("%Y-%m-%dT%H:%M:%SZ")
        if name in ("ops_revisions", "ops_executions"):
            given["limit"] = ops.MAX_ITEMS  # then the ones created after the run are left out
        lookup = ops.commit_of_digest
        if name == "ops_revisions":  # commits only for the revisions kept: each lookup reads the registry

            async def later(cloud, image):
                return None

            ops.commit_of_digest = later
        try:
            result = await getattr(ops, name)(self.platform, self.run, given)
        except ToolError as exc:
            result = {"error": exc.code, "message": exc.message}
        finally:
            ops.commit_of_digest = lookup
        key = {"ops_revisions": "revisions", "ops_executions": "executions"}.get(name)
        if key and isinstance(result.get(key), list):
            kept = [r for r in result[key] if _before(r.get("created"), self.at)]
            result[key] = kept[: int(args.get("limit") or 10)]
            if name == "ops_revisions":
                commits: dict[str, str | None] = {}
                for revision in result[key]:
                    image = revision.get("image") or ""
                    if revision.get("commit") is None and image:
                        if image not in commits:
                            commits[image] = await lookup(self.platform.cloud, image)
                        revision["commit"] = commits[image]
        self.tape.append(Call(name, self.scrub(args), self.scrub(result), by))
        return result

    async def call(self, ctx: Any, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        args = arguments or {}
        if name in harness.WRITES:
            self.writes.append((name, args))
            result = harness.write_stub(name, args)
            self.tape.append(Call(name, self.scrub(args), result, "step"))
            return result
        result = await self.read(name, args, "step")
        if isinstance(result, dict) and "error" in result and set(result) <= {"error", "message"}:
            raise StepError(result["error"], result.get("message", ""))
        return result


class LiveTool(BaseTool):
    def __init__(self, declaration: dict[str, Any], live: Live):
        super().__init__(name=declaration["name"], description=declaration["description"])
        self._schema, self._live = declaration["input_schema"], live

    def _get_declaration(self) -> types.FunctionDeclaration:
        return types.FunctionDeclaration(
            name=self.name, description=self.description, parameters_json_schema=self._schema
        )

    async def run_async(self, *, args: dict[str, Any], tool_context: Any) -> Any:
        return await self._live.read(self.name, args, "model")


class LiveToolset(BaseToolset):
    def __init__(self, declarations: list[dict], live: Live, only: list[str] | None):
        super().__init__()
        self._tools = [LiveTool(d, live) for d in declarations if not only or d["name"] in only]

    async def get_tools(self, readonly_context: Any = None) -> list[BaseTool]:
        return list(self._tools)


def project_number(project: str) -> str:
    try:
        out = subprocess.run(
            ["gcloud", "projects", "describe", project, "--format=value(projectNumber)"],
            capture_output=True,
            text=True,
            check=True,
            shell=sys.platform == "win32",
        )
        return out.stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


def write_declarations() -> list[dict[str, Any]]:
    found = [
        {"name": t.name, "description": t.description, "input_schema": t.input_schema}
        for name, t in TOOLS.items()
        if name in harness.READ_TOOLS
    ]
    (EVALS / "tools.json").write_text(json.dumps(found, indent=1) + "\n", encoding="utf-8")
    return found


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("job", type=Path, help="the event runner's job file (events/jobs/<run>-task.json)")
    parser.add_argument("--id", required=True, help="the eval case's ID")
    parser.add_argument("--env", default="dev", help="the configuration whose team_systems the run used")
    parser.add_argument("--project", required=True, help="Vertex AI's project")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--location", default=DEFAULT_MODEL_LOCATION)
    args = parser.parse_args(argv)

    job = json.loads(args.job.read_text(encoding="utf-8"))
    received = datetime.fromisoformat(job["event"]["received"].replace("Z", "+00:00"))
    at = (received + timedelta(minutes=int(job.get("minutes") or 0))).astimezone(UTC)
    compiled = compile_config(ROOT / "config", args.env)
    if not compiled.ok:
        print("\n".join(compiled.problems), file=sys.stderr)
        return 1
    inputs = job["inputs"]
    scrub = Scrubber(inputs.get("project") or args.project, project_number(inputs.get("project") or args.project))
    event = {k: job["event"][k] for k in ("event_source", "event_type", "delivery_id", "subject") if k in job["event"]}
    state = {
        TEAM: job["team"],
        SUBSCRIPTION: job["subscription"],
        RUN: job["run_id"],
        WORKFLOW: job["workflow"],
        INPUTS: inputs,
        EVENT: event,
    }
    declarations = write_declarations()
    live = Live(job["team"], compiled.config, at, scrub)

    def case_with(state: dict, message: types.Content, tape: list, recorded: dict | None = None) -> EvalCase:
        return EvalCase(
            eval_id=args.id,
            conversation=[Invocation(user_content=message)],
            session_input=SessionInput(app_name=harness.AGENT, user_id="system", state=state),
            x_frozen_at=at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            x_tape=tape,
            x_expect={},
            x_recorded=recorded or {},
        )

    live_case = case_with(state, harness.message(job["workflow"], inputs, event), [])
    outcome = await harness.run_once(
        live_case,
        lambda: gemini(args.model, args.location, args.project),
        caller=live,
        toolset=lambda only=None: LiveToolset(declarations, live, only),
    )
    recorded = {
        "run_id": job["run_id"],
        "recorded": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "model": args.model,
        "answer": scrub(outcome.answer or outcome.raw_answer),
        "writes": [{"tool": n, "args": scrub(a)} for n, a in outcome.writes],
    }
    case = case_with(
        scrub(state),
        harness.message(job["workflow"], scrub(inputs), scrub(event)),
        [c.to_json() for c in live.tape],
        recorded,
    )
    path = EVALS / f"{job['workflow']}.evalset.json"
    if path.exists():
        eval_set = load_eval_set(path)
        old = next((c for c in eval_set.eval_cases if c.eval_id == args.id), None)
        if old is not None:
            case.model_extra["x_expect"] = (old.model_extra or {}).get("x_expect") or {}
        eval_set.eval_cases = [c for c in eval_set.eval_cases if c.eval_id != args.id] + [case]
    else:
        eval_set = EvalSet(
            eval_set_id=f"{harness.AGENT}-{job['workflow']}",
            name=f"operations_agent: {job['workflow']}",
            description="Recorded cases from real runs (DEC-0031); tools/record_ops_case.py writes them.",
            eval_cases=[case],
        )
    save_eval_set(eval_set, path)
    print(f"{args.id}: {len(live.tape)} calls taped at {case.model_extra['x_frozen_at']} into {path.name}")
    print(json.dumps(recorded["answer"], indent=1)[:3_000])
    if outcome.unrecorded:
        print(f"unrecorded: {outcome.unrecorded}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
