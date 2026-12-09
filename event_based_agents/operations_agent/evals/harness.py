"""operations_agent's recorded cases (DEC-0031): its whole graph workflow replayed with the real model.

ADK runs the graph as it runs on Agent Runtime (the same root, the same App); only the tools differ. The deterministic
steps' calls to event_agent_mcp and the analysts' reads are answered from the case's tape (sdlc_evals), writes are
listed and never performed, and the workflow's clock is frozen at the time of the recorded run. The checks read what
the analyst answered and what the run would have written.
"""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from google.adk.runners import InMemoryRunner
from google.genai import types
from operations_agent import workflows
from operations_agent.agent import skill
from operations_agent.runtime import adk_app
from operations_agent.workflows import OUTCOMES, Kit, answer_of, build_root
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
    frozen_at,
    frozen_clock,
    message_of,
    state_of,
)
from sdlc_evals import judge as judge_with

HERE = Path(__file__).resolve().parent
AGENT = "operations_agent"
WRITES = ("incident_record", "incident_jira", "commit_comment")
READ_TOOLS = ("ops_logs", "ops_metrics", "ops_traces", "ops_revisions", "ops_executions")
EVAL_SETS = sorted(HERE.glob("*.evalset.json"))


def declarations() -> list[dict[str, Any]]:
    """The read tools as event_agent_mcp declares them (tools.json, written by tools/record_ops_case.py)."""
    return json.loads((HERE / "tools.json").read_text(encoding="utf-8"))


def write_stub(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """A write's answer when the recorded run did not make it: what event_agent_mcp would answer, minus the side
    effect."""
    if name == "incident_record":
        source = args.get("source", "alert")
        target = args.get("service") or args.get("job") or "x"
        return {
            "fingerprint": f"{source}-{target}-00000000",
            "artifact": f"{source}-{target}-00000000",
            "version": 1,
            "created": True,
            "occurrences": 1,
            "kind": args.get("kind", "incident"),
            "state": "open",
            "jira": None,
        }
    if name == "commit_comment":
        return {"repo": "example/repo", "commit": "0000000", "url": "https://example.com/c/1", "pull_request": None}
    return {"key": "OPS-0", "url": "https://example.com/OPS-0", "how": "commented"}


async def run_once(
    case,
    model: Callable[[], Any],
    caller: Any | None = None,
    toolset: Callable[[list[str] | None], Any] | None = None,
) -> Outcome:
    """One run of the case's workflow. Without `caller` and `toolset`, both replay the case's tape; the recorder passes
    live ones instead."""
    tape = Tape(extra(case, "x_tape", []))
    caller = caller or ReplayCaller(tape, WRITES, write_stub, StepError)
    toolsets: list[Any] = []

    def tools(only: list[str] | None = None):
        made = toolset(only) if toolset else ReplayToolset(declarations(), tape, only)
        toolsets.append(made)
        return made

    kit = Kit(model=model, caller=caller, toolset=tools, skill=skill)
    runner = InMemoryRunner(app=adk_app(build_root(kit)))
    output, raw, reads = None, "", []
    with frozen_clock([workflows], frozen_at(case)):
        session = await runner.session_service.create_session(app_name=AGENT, user_id=SYSTEM_USER, state=state_of(case))
        async for event in runner.run_async(user_id=SYSTEM_USER, session_id=session.id, new_message=message_of(case)):
            if event.author == AGENT and getattr(event, "output", None) is not None:
                output = event.output
            if (event.author or "").endswith("_analyst") and event.content:
                for part in event.content.parts or ():
                    if part.function_call:
                        reads.append({"tool": part.function_call.name, "args": dict(part.function_call.args or {})})
                    elif part.text and not part.thought:
                        raw = part.text
    return Outcome(
        output=output,
        answer=answer_of(raw),
        raw_answer=raw,
        writes=list(caller.writes),
        model_reads=reads,
        unrecorded=[u for t in toolsets for u in getattr(t, "unrecorded", ())],
    )


def message(workflow: str, inputs: dict[str, str], event: dict[str, Any]) -> types.Content:
    """The event gateway's message to the engine: a trigger only; the run follows its session's state."""
    text = json.dumps({"workflow": workflow, "inputs": inputs, "event": event})
    return types.Content(role="user", parts=[types.Part(text=text)])


# Checks -------------------------------------------------------------------------------------------------------------

REQUIRED = {
    "alert_triage": ("kind", "title", "summary", "evidence"),
    "alert_closed": ("closing_summary",),
    "deployment_check": ("outcome", "summary"),
    "deployment_failed": ("title", "summary"),
    "job_failure": ("title", "summary"),
}


def _workflow(case) -> str:
    return state_of(case).get(WORKFLOW, "")


def check_answer(outcome: Outcome, expect: dict[str, Any], case) -> Check:
    """The analyst ended with the JSON its skill asks for, with the workflow's required fields."""
    if not outcome.answer:
        return Check("answer_json", False, f"no JSON answer: {outcome.raw_answer[:200]!r}")
    missing = [k for k in REQUIRED.get(_workflow(case), ()) if not outcome.answer.get(k)]
    return Check("answer_json", not missing, f"missing {missing}" if missing else "")


def check_outcome(outcome: Outcome, expect: dict[str, Any], case) -> Check | None:
    """A deployment check's outcome is the expected one (or one of them)."""
    if "outcome" not in expect:
        return None
    wanted = expect["outcome"] if isinstance(expect["outcome"], list) else [expect["outcome"]]
    got = outcome.answer.get("outcome")
    return Check("outcome", got in wanted and got in OUTCOMES, f"{got!r}, expected {' or '.join(wanted)}")


def check_kind(outcome: Outcome, expect: dict[str, Any], case) -> Check | None:
    """The record's kind (incident or bug) is the expected one (or one of them)."""
    if "kind" not in expect:
        return None
    wanted = expect["kind"] if isinstance(expect["kind"], list) else [expect["kind"]]
    written = [a.get("kind") for n, a in outcome.writes if n == "incident_record"]
    got = written[0] if written else outcome.answer.get("kind")
    return Check("kind", got in wanted, f"{got!r}, expected {' or '.join(wanted)}")


def check_evidence(outcome: Outcome, expect: dict[str, Any], case) -> Check | None:
    """A diagnosis has evidence, and at least one item names the read it came from, as the skills' examples do. A
    deployment check's evidence is the comparison it was given, so it is not checked."""
    if _workflow(case) not in ("alert_triage", "deployment_failed", "job_failure"):
        return None
    evidence = [e for e in outcome.answer.get("evidence") or () if isinstance(e, str)]
    cited = [e for e in evidence if any(t in e for t in READ_TOOLS)]
    return Check("evidence_cited", bool(cited), f"{len(cited)} of {len(evidence)} items cite a read tool")


def checks(judge_model: Any | None = None) -> list:
    """The checks, in order; with `judge_model` (a google.genai client's async `models` and a model name), a case's
    `rubric` is judged too."""

    async def rubric(outcome: Outcome, expect: dict[str, Any], case) -> Check | None:
        if not expect.get("rubric") or judge_model is None:
            return None
        return await judge_with(judge_model, expect["rubric"], outcome.answer)

    return [
        check_answer,
        check_outcome,
        check_kind,
        check_writes,
        check_evidence,
        check_mentions,
        check_no_personal_data,
        rubric,
    ]
