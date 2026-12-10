"""Records a user_agent eval case from one stage workflow run in a real chat session (DEC-0031).

    uv run python tools/record_ua_case.py <session.json> --call <call-id> --id <case-id> --project <project> \
        [--replace old=new ...]

The session file is the engine's session and its events, as saved from the Agent Runtime API
(`{"session": {...}, "events": [...]}`); `--call` is the ID of the chat agent's call to features_and_stories,
design_specification or implementation_plan (omit it to list the session's calls). Nothing is called: the case takes
the call's arguments (`x_call`), its scope and source steps' recorded output, state and route (`x_steps`), the user's
answers to its pauses (`x_answers`) and every read its models made, with the result (`x_tape`). The project's ID and
number, each `--replace` pair (a person's login, say), emails, IP addresses, account IDs and anything like a token are
replaced. The case goes into `evals/<workflow>.evalset.json`, replacing one with the same ID and keeping its
`x_expect`.
"""

import argparse
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
EVALS = ROOT / "interactive_agents" / "user_agent" / "evals"
sys.path.insert(0, str(EVALS))

import harness  # noqa: E402
from google.adk.evaluation.eval_case import EvalCase, Invocation, SessionInput  # noqa: E402
from google.adk.evaluation.eval_set import EvalSet  # noqa: E402
from google.genai import types  # noqa: E402
from sdlc_evals import Call, Scrubber, load_eval_set, save_eval_set  # noqa: E402
from user_agent.identity import EMAIL_KEY  # noqa: E402
from user_agent.workflows import READ_TOOLS  # noqa: E402
from user_agent_mcp.tools import TOOLS  # noqa: E402


def project_number(project: str) -> str:
    out = subprocess.run(
        f"gcloud projects describe {project} --format=value(projectNumber)", shell=True, capture_output=True, text=True
    )
    return out.stdout.strip()


def raw(event: dict[str, Any]) -> dict[str, Any]:
    value = event.get("rawEvent")
    return json.loads(value) if isinstance(value, str) else (value or {})


def parts(event: dict[str, Any]) -> list[dict[str, Any]]:
    return (event.get("content") or {}).get("parts") or []


def workflow_calls(events: list[dict[str, Any]]) -> list[tuple[str, str, dict[str, Any]]]:
    """The chat agent's calls to the stage workflows: (call ID, workflow, arguments)."""
    return [
        (p["functionCall"]["id"], p["functionCall"]["name"], p["functionCall"].get("args") or {})
        for e in events
        if e.get("author") == harness.AGENT
        for p in parts(e)
        if "functionCall" in p and p["functionCall"]["name"] in harness.STAGES
    ]


def in_run(event: dict[str, Any], prefix: str) -> bool:
    return ((raw(event).get("nodeInfo") or {}).get("path") or "").startswith(prefix)


def steps_of(events: list[dict[str, Any]], prefix: str, stage: str) -> dict[str, dict[str, Any]]:
    """The scope and source steps' state writes, route and output, from their first pass (a resumed run passes them
    again without doing anything)."""
    names = (f"{stage}_scope", f"{stage}_source")
    steps: dict[str, dict[str, Any]] = {}
    done: set[str] = set()
    for event in map(raw, events):
        info = event.get("nodeInfo") or {}
        path = info.get("path") or ""
        name = next((n for n in names if path.startswith(prefix) and path.endswith(f"/{n}@1")), None)
        if name is None or name in done:
            continue
        step = steps.setdefault(name, {"state": {}, "route": None, "output": None})
        actions = event.get("actions") or {}
        step["state"].update(actions.get("stateDelta") or {})
        if path in (info.get("outputFor") or []):
            step["output"] = event.get("output")
        if actions.get("route") is not None:
            step["route"] = actions["route"]
            done.add(name)
    return steps


def answers_of(events: list[dict[str, Any]], prefix: str) -> list[Any]:
    """The user's answers to the run's pauses, in order."""
    asked = {
        p["functionCall"]["id"]
        for e in events
        if in_run(e, prefix)
        for p in parts(e)
        if "functionCall" in p and p["functionCall"]["name"] == "adk_request_input"
    }
    return [
        (p["functionResponse"].get("response") or {}).get("result")
        for e in events
        if e.get("author") == "user"
        for p in parts(e)
        if "functionResponse" in p and p["functionResponse"].get("id") in asked
    ]


def tape_of(events: list[dict[str, Any]], prefix: str) -> list[Call]:
    """The run's models' reads of user_agent_mcp, each with the result it got, in order."""
    calls: dict[str, Call] = {}
    order: list[str] = []
    for event in events:
        if not in_run(event, prefix):
            continue
        for part in parts(event):
            if "functionCall" in part and part["functionCall"]["name"] in READ_TOOLS:
                fc = part["functionCall"]
                calls[fc["id"]] = Call(fc["name"], fc.get("args") or {}, None, by="model")
                order.append(fc["id"])
            elif "functionResponse" in part and part["functionResponse"].get("id") in calls:
                calls[part["functionResponse"]["id"]].result = part["functionResponse"].get("response")
    return [calls[i] for i in order if calls[i].result is not None]


def result_of(events: list[dict[str, Any]], call_id: str) -> Any:
    for event in events:
        for part in parts(event):
            fr = part.get("functionResponse")
            if fr and fr.get("id") == call_id:
                return fr.get("response")
    return None


def write_declarations() -> None:
    found = [
        {"name": t.name, "description": t.description, "input_schema": t.input_schema}
        for name, t in TOOLS.items()
        if name in READ_TOOLS
    ]
    (EVALS / "tools.json").write_text(json.dumps(found, indent=1) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("session", type=Path, help="the saved session ({session, events})")
    parser.add_argument("--call", help="the chat agent's call ID of the workflow run (omit to list them)")
    parser.add_argument("--id", help="the eval case's ID")
    parser.add_argument("--project", help="the project the run happened in (replaced)")
    parser.add_argument("--replace", action="append", default=[], help="old=new, replaced everywhere (repeatable)")
    args = parser.parse_args(argv)

    saved = json.loads(args.session.read_text(encoding="utf-8"))
    events = saved["events"]
    found = workflow_calls(events)
    if not args.call:
        for call_id, tool, call_args in found:
            print(call_id, tool, json.dumps(call_args)[:160])
        return 0
    if not (args.id and args.project):
        parser.error("--id and --project are needed to record")
    call_id, tool, call_args = next(c for c in found if c[0] == args.call)
    prefix = f"{harness.AGENT}@1/{tool}@{call_id}/"
    stage = harness.STAGES[tool]

    pairs = [(args.project, "example-project"), (project_number(args.project), "000000000000")]
    scrub = Scrubber(pairs + [tuple(r.split("=", 1)) for r in args.replace])
    started = next(e for e in events if any(p.get("functionCall", {}).get("id") == call_id for p in parts(e)))
    at = raw(started).get("timestamp") or started.get("timestamp")
    if isinstance(at, int | float):
        at = datetime.fromtimestamp(at, UTC)
    else:
        at = datetime.fromisoformat(str(at).replace("Z", "+00:00"))
    steps, tape, answers = steps_of(events, prefix, stage), tape_of(events, prefix), answers_of(events, prefix)
    write_declarations()

    message = types.Content(role="user", parts=[types.Part(text="Run the workflow.")])
    recorded = {
        "recorded": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "result": scrub(result_of(events, call_id)),
    }
    case = EvalCase(
        eval_id=args.id,
        conversation=[Invocation(user_content=message)],
        session_input=SessionInput(app_name=harness.AGENT, user_id=harness.USER, state={EMAIL_KEY: "user@example.com"}),
        x_frozen_at=at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        x_call=scrub({"tool": tool, "args": call_args}),
        x_steps=scrub(steps),
        x_answers=scrub(answers),
        x_tape=[scrub(c.to_json()) for c in tape],
        x_expect={},
        x_recorded=recorded,
    )
    path = EVALS / f"{tool}.evalset.json"
    if path.exists():
        eval_set = load_eval_set(path)
        old = next((c for c in eval_set.eval_cases if c.eval_id == args.id), None)
        if old is not None:
            case.model_extra["x_expect"] = (old.model_extra or {}).get("x_expect") or {}
        eval_set.eval_cases = [c for c in eval_set.eval_cases if c.eval_id != args.id] + [case]
    else:
        eval_set = EvalSet(
            eval_set_id=f"{harness.AGENT}-{tool}",
            name=f"user_agent: {tool}",
            description="Recorded cases from real chat sessions (DEC-0031); tools/record_ua_case.py writes them.",
            eval_cases=[case],
        )
    save_eval_set(eval_set, path)
    print(f"{args.id}: steps {sorted(steps)}, answers {answers}, {len(tape)} reads, into {path.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
