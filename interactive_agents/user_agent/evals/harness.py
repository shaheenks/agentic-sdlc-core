"""user_agent's recorded cases (DEC-0031): a stage workflow (features and stories, design, plan) replayed with the
real models, as the chat agent calls it.

The chat agent's turn is scripted: it calls the case's workflow with the arguments the chat agent gave it in the
recorded session. The workflow runs as on Agent Runtime: its scope and source steps give their recorded output and
state (sdlc_evals.recorded_steps; the session keeps what they handed on, not the calls they made), then the drafter,
the seven fresh-context reviewers and, if the user asked for it, the reviser run with the real models. Their reads
(knowledge, repositories, Jira) are answered from the case's tape, and each pause for the user gets the answer the user
gave (`x_answers`). The checks read the document and the first round's findings.
"""

import json
import os
from collections.abc import AsyncGenerator, Callable
from pathlib import Path
from typing import Any

from google.adk.agents import LlmAgent
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import InMemoryRunner
from google.genai import types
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
    recorded_steps,
    state_of,
)
from sdlc_evals import judge as judge_with
from user_agent import implementation, workflows
from user_agent.agent import DEFAULT_REVIEW_MODEL
from user_agent.knowledge import KNOWLEDGE_TOOLS, STEP_SKILLS, global_skill
from user_agent.mcp_client import StepError
from user_agent.runtime import adk_app
from user_agent.skills import skill
from user_agent.team import TeamSkills
from user_agent.workflows import Kit, build_workflows

HERE = Path(__file__).resolve().parent
AGENT = "user_agent"
USER = "eval-user"
WRITES = ("artifact_save",)  # a drafting workflow writes nothing; a write here fails the case
STAGES = {"features_and_stories": "features", "design_specification": "design", "implementation_plan": "plan"}
SECTIONS = {
    "features_and_stories": ("# Feature:", "## User stories", "Acceptance criteria", "## Open questions"),
    "design_specification": (
        "## Goals",
        "## Design",
        "## Security and privacy",
        "## Test approach",
        "## Story coverage",
        "## Open questions",
    ),
    "implementation_plan": ("## Summary", "## Changes", "## Order of work", "## Tests"),
}
SUBJECTS = {
    "features_and_stories": "a feature with its user stories",
    "design_specification": "a design specification",
    "implementation_plan": "an implementation plan",
}
EVAL_SETS = sorted(HERE.glob("*.evalset.json"))


def declarations() -> list[dict[str, Any]]:
    """The read tools as user_agent_mcp declares them (tools.json, written by tools/record_ua_case.py)."""
    return json.loads((HERE / "tools.json").read_text(encoding="utf-8"))


def write_stub(name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {"saved": True}


class ScriptedChat(BaseLlm):
    """The chat agent's model: calls the case's workflow once with its recorded arguments, then says it is done."""

    model: str = "scripted-chat"
    tool: str = ""
    args: dict[str, Any] = {}

    async def generate_content_async(self, llm_request: LlmRequest, stream: bool = False) -> AsyncGenerator:
        answered = any(
            p.function_response and p.function_response.name == self.tool
            for c in llm_request.contents
            for p in c.parts or ()
        )
        part = (
            types.Part(text="Done.")
            if answered
            else types.Part(function_call=types.FunctionCall(name=self.tool, args=self.args))
        )
        yield LlmResponse(content=types.Content(role="model", parts=[part]))


def workflow_of(case) -> str:
    return (extra(case, "x_call") or {}).get("tool", "")


async def run_once(case, model: Callable[..., Any]) -> Outcome:
    """One run of the case's workflow; `model(name)` makes a model (the run's own when `name` is None)."""
    call = extra(case, "x_call")
    tape = Tape(extra(case, "x_tape", []))
    caller = ReplayCaller(tape, WRITES, write_stub, StepError)
    toolsets: list[Any] = []

    def tools(only: list[str] | None = None):
        made = ReplayToolset(declarations(), tape, only)
        toolsets.append(made)
        return made

    kit = Kit(
        model=lambda: model(),
        caller=caller,
        toolset=tools,
        skill=skill,
        review_model=lambda: model(os.environ.get("SDLC_REVIEW_MODEL", DEFAULT_REVIEW_MODEL)),
    )
    step_skills = TeamSkills([global_skill(n) for n in STEP_SKILLS], [tools(KNOWLEDGE_TOOLS)], caller.call)
    kit.skills = lambda: step_skills
    steps = extra(case, "x_steps", {})
    with recorded_steps(workflows, steps), recorded_steps(implementation, steps):
        chosen = [w for w in build_workflows(kit) if w.name == call["tool"]]
    chat = LlmAgent(name=AGENT, model=ScriptedChat(tool=call["tool"], args=call["args"]), tools=chosen)
    runner = InMemoryRunner(app=adk_app(chat))
    session = await runner.session_service.create_session(app_name=AGENT, user_id=USER, state=state_of(case))

    answers = list(extra(case, "x_answers", []))
    message = types.Content(role="user", parts=[types.Part(text="Run the workflow.")])
    result: Any = None
    first_round: list[dict[str, Any]] | None = None
    calls: list[dict[str, Any]] = []
    for _ in range(12):  # each pass answers one pause
        pending = None
        async for event in runner.run_async(user_id=USER, session_id=session.id, new_message=message):
            for part in (event.content.parts if event.content else None) or ():
                fc, fr = part.function_call, part.function_response
                if fc and fc.name == "adk_request_input":
                    pending = fc
                    payload = (fc.args or {}).get("payload") or {}
                    if payload.get("kind") == "review_findings" and first_round is None:
                        first_round = list(payload.get("findings") or [])
                elif fc and event.author != AGENT:
                    calls.append({"tool": fc.name, "args": dict(fc.args or {})})
                elif fr and fr.name == call["tool"]:
                    result = fr.response
        if pending is None:
            break
        answer = answers.pop(0) if answers else "keep"
        response = types.FunctionResponse(id=pending.id, name="adk_request_input", response={"result": answer})
        message = types.Content(role="user", parts=[types.Part(function_response=response)])
    result = result if isinstance(result, dict) else {}
    answer = {**result, "first_round_findings": first_round or []}
    return Outcome(
        output=result,
        answer=answer,
        raw_answer=str(result.get("document") or ""),
        writes=list(caller.writes),
        model_reads=calls,
        unrecorded=[u for t in toolsets for u in getattr(t, "unrecorded", ())],
    )


# Checks -------------------------------------------------------------------------------------------------------------


def check_drafted(outcome: Outcome, expect: dict[str, Any], case) -> Check:
    """The workflow returned a drafted document."""
    ok = outcome.output.get("status") == "drafted" and bool(outcome.raw_answer.strip())
    return Check("drafted", ok, f"status {outcome.output.get('status')!r}, {len(outcome.raw_answer)} characters")


def check_sections(outcome: Outcome, expect: dict[str, Any], case) -> Check:
    """The document has the sections its skill's template asks for."""
    missing = [s for s in SECTIONS.get(workflow_of(case), ()) if s.lower() not in outcome.raw_answer.lower()]
    return Check("sections", not missing, f"missing {missing}" if missing else "")


def check_reviewers_answered(outcome: Outcome, expect: dict[str, Any], case) -> Check | None:
    """Every reviewer of the first round returned the findings JSON its skill asks for (an unreadable answer is
    recorded as a finding of its own)."""
    findings = outcome.answer.get("first_round_findings") or []
    bad = sorted({f.get("reviewer", "?") for f in findings if f.get("problem") == "unreadable review"})
    return Check("reviewers_answered", not bad, f"unreadable: {bad}" if bad else f"{len(findings)} findings")


def check_mentions_document(outcome: Outcome, expect: dict[str, Any], case) -> Check | None:
    """Each group in `expect.mentions` has at least one word in the document."""
    return check_mentions(Outcome(answer={"document": outcome.raw_answer}), expect, case)


def checks(judge_model: Any | None = None) -> list:
    """The checks, in order; with `judge_model`, a case's `rubric` is judged against the document."""

    async def rubric(outcome: Outcome, expect: dict[str, Any], case) -> Check | None:
        if not expect.get("rubric") or judge_model is None:
            return None
        return await judge_with(judge_model, expect["rubric"], outcome.raw_answer, SUBJECTS[workflow_of(case)])

    return [
        check_drafted,
        check_sections,
        check_reviewers_answered,
        check_writes,
        check_mentions_document,
        check_no_personal_data,
        rubric,
    ]
