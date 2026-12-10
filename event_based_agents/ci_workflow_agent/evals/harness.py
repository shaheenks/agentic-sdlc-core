"""ci_workflow_agent's recorded cases (DEC-0031): its graph workflow replayed with the real models.

ADK runs the graph as on Agent Runtime (the same root, the same App). The first deterministic step of each workflow
(`implement_status`, `<review>_gather`) gives its recorded output and state, since the session keeps what it handed on
but not the calls it made (sdlc_evals.recorded_steps); everything after it runs for real. The implementer's and the
reviewers' tool calls (reads, and the implementer's workspace_run) are answered from the case's tape; the posting
steps' writes are listed and never performed. The checks read what the model answered and what the run would have
written.
"""

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ci_workflow_agent import workflows
from ci_workflow_agent.agent import DEFAULT_REVIEW_MODEL, skill
from ci_workflow_agent.runtime import adk_app
from ci_workflow_agent.workflows import SEVERITIES, Kit, build_root, findings_of
from google.adk.runners import InMemoryRunner
from sdlc_adk import StepError
from sdlc_adk.event_runs import SYSTEM_USER, WORKFLOW
from sdlc_evals import (
    Check,
    Outcome,
    ReplayCaller,
    ReplayToolset,
    Tape,
    check_mentions,
    check_no_personal_data,
    check_writes,
    extra,
    message_of,
    recorded_steps,
    state_of,
)
from sdlc_evals import judge as judge_with

HERE = Path(__file__).resolve().parent
AGENT = "ci_workflow_agent"
WRITES = ("pull_request_review", "finding_task", "implementation_open_pull_request", "pull_request_comment")
MODEL_TOOLS = ("control_read_file", "repo_list", "repo_read_file", "workspace_run")
MODEL_AUTHORS = ("implementer", "security_reviewer", "quality_reviewer")
EVAL_SETS = sorted(HERE.glob("*.evalset.json"))


def declarations() -> list[dict[str, Any]]:
    """The model's tools as event_agent_mcp declares them (tools.json, written by tools/record_ci_case.py)."""
    return json.loads((HERE / "tools.json").read_text(encoding="utf-8"))


def write_stub(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """A write's answer: what event_agent_mcp would answer, minus the side effect."""
    if name == "pull_request_review":
        return {"review": {"url": "https://example.com/pull/1#pullrequestreview-1"}}
    if name == "finding_task":
        return {"raised": True, "key": "TASK-0"}
    if name == "implementation_open_pull_request":
        return {"pull_request": {"number": 1, "url": "https://example.com/pull/1", "branch": "agentic-sdlc/feature/x"}}
    return {"comment": {"url": "https://example.com/pull/1#issuecomment-1"}}


async def run_once(
    case,
    model: Callable[..., Any],
    caller: Any | None = None,
    toolset: Callable[[list[str] | None], Any] | None = None,
) -> Outcome:
    """One run of the case's workflow, its first step replayed from the recording; `model(name)` makes a model (the
    run's own when `name` is None)."""
    tape = Tape(extra(case, "x_tape", []))
    caller = caller or ReplayCaller(tape, WRITES, write_stub, StepError)
    toolsets: list[Any] = []

    def tools(only: list[str] | None = None):
        made = toolset(only) if toolset else ReplayToolset(declarations(), tape, only)
        toolsets.append(made)
        return made

    kit = Kit(
        model=lambda: model(),
        caller=caller,
        toolset=tools,
        skill=skill,
        review_model=lambda: model(os.environ.get("SDLC_REVIEW_MODEL", DEFAULT_REVIEW_MODEL)),
    )
    with recorded_steps(workflows, extra(case, "x_steps", {})):
        root = build_root(kit)
    runner = InMemoryRunner(app=adk_app(root))
    output, raw, calls = None, "", []
    session = await runner.session_service.create_session(app_name=AGENT, user_id=SYSTEM_USER, state=state_of(case))
    async for event in runner.run_async(user_id=SYSTEM_USER, session_id=session.id, new_message=message_of(case)):
        if event.author == AGENT and getattr(event, "output", None) is not None:
            output = event.output
        if event.author in MODEL_AUTHORS and event.content:
            for part in event.content.parts or ():
                if part.function_call:
                    calls.append({"tool": part.function_call.name, "args": dict(part.function_call.args or {})})
                elif part.text and not part.thought:
                    raw = part.text
    return Outcome(
        output=output,
        answer=answer_of(raw),
        raw_answer=raw,
        writes=list(caller.writes),
        model_reads=calls,
        unrecorded=[u for t in toolsets for u in getattr(t, "unrecorded", ())],
    )


def answer_of(text: str) -> dict[str, Any]:
    try:
        data = json.loads(workflows._strip(text))
    except (ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


# Checks -------------------------------------------------------------------------------------------------------------


def _workflow(case) -> str:
    return state_of(case).get(WORKFLOW, "")


def _status(outcome: Outcome) -> str:
    return str((outcome.output or {}).get("status", "")) if isinstance(outcome.output, dict) else ""


def check_answer(outcome: Outcome, expect: dict[str, Any], case) -> Check:
    """The model ended with the JSON its skill asks for: a reviewer's summary and findings list, the implementer's
    status (and a summary when ready)."""
    a = outcome.answer
    if not a:
        return Check("answer_json", False, f"no JSON answer: {outcome.raw_answer[:200]!r}")
    if _workflow(case) == "implement":
        ok = a.get("status") in ("ready", "blocked") and (a.get("status") != "ready" or bool(a.get("summary")))
        return Check("answer_json", ok, f"status {a.get('status')!r}")
    ok = isinstance(a.get("findings"), list) and bool(a.get("summary"))
    return Check("answer_json", ok, "" if ok else f"keys {sorted(a)}")


def check_status(outcome: Outcome, expect: dict[str, Any], case) -> Check | None:
    """The workflow's result has the expected status (or one of them)."""
    if "status" not in expect:
        return None
    wanted = expect["status"] if isinstance(expect["status"], list) else [expect["status"]]
    got = _status(outcome)
    return Check("status", got in wanted, f"{got!r}, expected {' or '.join(wanted)}")


def top_severity(outcome: Outcome) -> str:
    _, findings = findings_of(outcome.raw_answer)
    return findings[0]["severity"] if findings else "none"


def check_severity(outcome: Outcome, expect: dict[str, Any], case) -> Check | None:
    """A review's most severe finding is one of `expect.top_severity` ("none" for no finding): the seeded vulnerability
    is a blocker, a clean change has nothing above minor."""
    if "top_severity" not in expect:
        return None
    wanted = expect["top_severity"] if isinstance(expect["top_severity"], list) else [expect["top_severity"]]
    got = top_severity(outcome)
    return Check("top_severity", got in wanted, f"{got!r}, expected {' or '.join(wanted)}")


def check_findings_located(outcome: Outcome, expect: dict[str, Any], case) -> Check | None:
    """Every review finding names a known severity and where it is (path:line, a path, or the pull request's text)."""
    if _workflow(case) == "implement":
        return None
    raw = outcome.answer.get("findings") or []
    bad = [
        f.get("problem", "")[:40]
        for f in raw
        if not isinstance(f, dict) or f.get("severity") not in SEVERITIES or not str(f.get("location") or "").strip()
    ]
    return Check("findings_located", not bad, f"{len(bad)} without a severity or location: {bad[:2]}" if bad else "")


def check_built(outcome: Outcome, expect: dict[str, Any], case) -> Check | None:
    """An implementation that says it is ready built and pushed through workspace_run at least once."""
    if _workflow(case) != "implement" or outcome.answer.get("status") != "ready":
        return None
    runs = [c for c in outcome.model_reads if c["tool"] == "workspace_run" and c["args"].get("changes")]
    return Check("built", bool(runs), f"{len(runs)} workspace_run calls with changes")


def checks(judge_model: Any | None = None) -> list:
    """The checks, in order; with `judge_model` (a google.genai client's async `models` and a model name), a case's
    `rubric` is judged too."""

    async def rubric(outcome: Outcome, expect: dict[str, Any], case) -> Check | None:
        if not expect.get("rubric") or judge_model is None:
            return None
        subject = "a coding agent's implementation report" if _workflow(case) == "implement" else "a code review"
        return await judge_with(judge_model, expect["rubric"], outcome.answer, subject)

    return [
        check_answer,
        check_status,
        check_severity,
        check_findings_located,
        check_built,
        check_writes,
        check_mentions,
        check_no_personal_data,
        rubric,
    ]
