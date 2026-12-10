"""Records a ci_workflow_agent eval case from a real run's Agent Runtime session (DEC-0031).

    uv run python tools/record_ci_case.py <session.json> --id <case-id> --project <project> [--replace old=new ...]

The session file is the engine's session and its events, as saved from the Agent Runtime API
(`{"session": {...}, "events": [...]}`). Nothing is called: the case takes the run's starting state and message, the
first step's recorded output, state and route (`x_steps`), and every tool call the model made with its result
(`x_tape`). The project's ID and number, each `--replace` pair (a person's login, say), emails, IP addresses, account
IDs and anything like a token are replaced. The case goes into `evals/<workflow>.evalset.json`, replacing one with the
same ID and keeping its `x_expect`.
"""

import argparse
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
EVALS = ROOT / "event_based_agents" / "ci_workflow_agent" / "evals"
sys.path.insert(0, str(EVALS))

import harness  # noqa: E402
from event_agent_mcp.tools import TOOLS  # noqa: E402
from google.adk.evaluation.eval_case import EvalCase, Invocation, SessionInput  # noqa: E402
from google.adk.evaluation.eval_set import EvalSet  # noqa: E402
from google.genai import types  # noqa: E402
from sdlc_evals import Call, Scrubber, load_eval_set, save_eval_set  # noqa: E402

FIRST_STEPS = ("implement_status", "security_review_gather", "quality_review_gather")


def project_number(project: str) -> str:
    out = subprocess.run(
        f"gcloud projects describe {project} --format=value(projectNumber)", shell=True, capture_output=True, text=True
    )
    return out.stdout.strip()


def raw(event: dict[str, Any]) -> dict[str, Any]:
    value = event.get("rawEvent")
    return json.loads(value) if isinstance(value, str) else (value or {})


def steps_of(events: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Each first step's state writes, route and output, from the session's raw events."""
    steps: dict[str, dict[str, Any]] = {}
    for event in map(raw, events):
        info = event.get("nodeInfo") or {}
        path = info.get("path", "")
        name = next((n for n in FIRST_STEPS if path.endswith(f"/{n}@1")), None)
        if name is None:
            continue
        step = steps.setdefault(name, {"state": {}, "route": None, "output": None})
        actions = event.get("actions") or {}
        step["state"].update(actions.get("stateDelta") or {})
        if actions.get("route") is not None:
            step["route"] = actions["route"]
        if path in (info.get("outputFor") or []):
            step["output"] = event.get("output")
    return steps


def tape_of(events: list[dict[str, Any]]) -> list[Call]:
    """The model's tool calls, each with the result it got, in order."""
    calls: dict[str, Call] = {}
    order: list[str] = []
    for event in events:
        if event.get("author") not in harness.MODEL_AUTHORS:
            continue
        for part in (event.get("content") or {}).get("parts") or ():
            if "functionCall" in part:
                fc = part["functionCall"]
                calls[fc["id"]] = Call(fc["name"], fc.get("args") or {}, None, by="model")
                order.append(fc["id"])
            elif "functionResponse" in part and part["functionResponse"].get("id") in calls:
                calls[part["functionResponse"]["id"]].result = part["functionResponse"].get("response")
    return [calls[i] for i in order if calls[i].result is not None]


def final_of(events: list[dict[str, Any]]) -> tuple[Any, str]:
    output, answer = None, ""
    for event in events:
        r = raw(event)
        if f"{harness.AGENT}@1" in ((r.get("nodeInfo") or {}).get("outputFor") or []):
            output = r.get("output")
        if event.get("author") in harness.MODEL_AUTHORS:
            for part in (event.get("content") or {}).get("parts") or ():
                if part.get("text") and not part.get("thought"):
                    answer = part["text"]
    return output, answer


def write_declarations() -> None:
    found = [
        {"name": t.name, "description": t.description, "input_schema": t.input_schema}
        for name, t in TOOLS.items()
        if name in harness.MODEL_TOOLS
    ]
    (EVALS / "tools.json").write_text(json.dumps(found, indent=1) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("session", type=Path, help="the saved session ({session, events})")
    parser.add_argument("--id", required=True, help="the eval case's ID")
    parser.add_argument("--project", required=True, help="the project the run happened in (replaced)")
    parser.add_argument("--replace", action="append", default=[], help="old=new, replaced everywhere (repeatable)")
    args = parser.parse_args(argv)

    saved = json.loads(args.session.read_text(encoding="utf-8"))
    events = saved["events"]
    pairs = [(args.project, "example-project"), (project_number(args.project), "000000000000")]
    pairs += [tuple(r.split("=", 1)) for r in args.replace]
    scrub = Scrubber(pairs)

    state = {k: v for k, v in (saved["session"].get("sessionState") or {}).items() if k.startswith("sdlc_")}
    workflow = state["sdlc_workflow"]
    text = events[0]["content"]["parts"][0]["text"]
    at = raw(events[0]).get("timestamp") or events[0].get("timestamp")
    if isinstance(at, int | float):
        at = datetime.fromtimestamp(at, UTC)
    else:
        at = datetime.fromisoformat(str(at).replace("Z", "+00:00"))
    steps, tape = steps_of(events), tape_of(events)
    output, answer = final_of(events)
    write_declarations()

    case = EvalCase(
        eval_id=args.id,
        conversation=[Invocation(user_content=types.Content(role="user", parts=[types.Part(text=scrub(text))]))],
        session_input=SessionInput(app_name=harness.AGENT, user_id="system", state=scrub(state)),
        x_frozen_at=at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        x_steps=scrub(steps),
        x_tape=[scrub(c.to_json()) for c in tape],
        x_expect={},
        x_recorded={
            "run_id": state.get("sdlc_run_id"),
            "recorded": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "output": scrub(output),
            "answer": scrub(harness.answer_of(answer) or answer),
        },
    )
    path = EVALS / f"{workflow}.evalset.json"
    if path.exists():
        eval_set = load_eval_set(path)
        old = next((c for c in eval_set.eval_cases if c.eval_id == args.id), None)
        if old is not None:
            case.model_extra["x_expect"] = (old.model_extra or {}).get("x_expect") or {}
        eval_set.eval_cases = [c for c in eval_set.eval_cases if c.eval_id != args.id] + [case]
    else:
        eval_set = EvalSet(
            eval_set_id=f"{harness.AGENT}-{workflow}",
            name=f"ci_workflow_agent: {workflow}",
            description="Recorded cases from real runs (DEC-0031); tools/record_ci_case.py writes them.",
            eval_cases=[case],
        )
    save_eval_set(eval_set, path)
    print(f"{args.id}: steps {sorted(steps)}, {len(tape)} model calls, into {path.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
