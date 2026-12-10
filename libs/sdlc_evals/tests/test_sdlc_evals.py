"""sdlc_evals without a model or a service: tapes replay by tool and arguments, a deterministic step asking for an
unrecorded call fails loudly, writes are listed and never made, the clock freezes, and a case passes on two runs of
three (DEC-0031)."""

import json
import types as pytypes
from datetime import UTC, datetime

import pytest
from google.adk.evaluation.eval_case import EvalCase, Invocation, SessionInput
from google.genai import types
from sdlc_evals import (
    NOT_RECORDED,
    Check,
    Outcome,
    ReplayCaller,
    ReplayToolset,
    Scrubber,
    StaleTape,
    Tape,
    check_mentions,
    check_no_personal_data,
    check_writes,
    extra,
    frozen_at,
    frozen_clock,
    load_eval_set,
    mentions,
    recorded_steps,
    results_json,
    run_case,
    save_eval_set,
    text_of,
)

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


class Refused(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


TAPE = [
    {"tool": "ops_logs", "args": {"service": "a", "minutes": 60}, "result": {"entries": [1]}},
    {"tool": "ops_logs", "args": {"service": "a", "minutes": 30}, "result": {"entries": [2]}},
    {"tool": "ops_metrics", "args": {"service": "a"}, "result": {"error": "downstream_forbidden", "message": "403"}},
    {"tool": "incident_record", "args": {"title": "x"}, "result": {"fingerprint": "f-1"}, "by": "step"},
]


def case(**extras) -> EvalCase:
    return EvalCase(
        eval_id="c1",
        conversation=[Invocation(user_content=types.Content(role="user", parts=[types.Part(text="{}")]))],
        session_input=SessionInput(app_name="a", user_id="system", state={"sdlc_workflow": "alert_triage"}),
        **extras,
    )


async def test_the_caller_replays_by_arguments_and_fails_loudly_on_a_call_it_does_not_hold():
    caller = ReplayCaller(Tape(TAPE), ["incident_record"], lambda n, a: {"stub": n}, Refused)
    assert await caller.call(None, "ops_logs", {"service": "a", "minutes": 30}) == {"entries": [2]}
    assert await caller.call(None, "ops_logs", {"service": "a", "minutes": 60}) == {"entries": [1]}
    with pytest.raises(StaleTape, match="no ops_logs call"):
        await caller.call(None, "ops_logs", {"service": "a", "minutes": 60})  # each call replays once
    with pytest.raises(Refused) as refused:
        await caller.call(None, "ops_metrics", {"service": "a"})
    assert refused.value.code == "downstream_forbidden"


async def test_writes_are_listed_and_answered_from_the_tape_or_the_stub():
    caller = ReplayCaller(Tape(TAPE), ["incident_record", "commit_comment"], lambda n, a: {"stub": n}, Refused)
    assert await caller.call(None, "incident_record", {"title": "another"}) == {"fingerprint": "f-1"}
    assert await caller.call(None, "commit_comment", {"body": "b"}) == {"stub": "commit_comment"}
    assert caller.writes == [("incident_record", {"title": "another"}), ("commit_comment", {"body": "b"})]


async def test_the_models_reads_get_the_nearest_recorded_call_or_not_recorded():
    declarations = [
        {"name": "ops_logs", "description": "logs", "input_schema": {"type": "object", "properties": {}}},
        {"name": "ops_traces", "description": "traces", "input_schema": {"type": "object", "properties": {}}},
    ]
    toolset = ReplayToolset(declarations, Tape(TAPE), only=["ops_logs", "ops_traces"])
    logs, traces = await toolset.get_tools()
    assert logs._get_declaration().name == "ops_logs"
    assert await logs.run_async(args={"service": "a", "minutes": 5}, tool_context=None) == {"entries": [1]}
    assert await traces.run_async(args={"service": "a"}, tool_context=None) == NOT_RECORDED
    assert toolset.unrecorded == [{"tool": "ops_traces", "args": {"service": "a"}}]


def test_the_clock_freezes_in_the_given_modules_only():
    module = pytypes.SimpleNamespace(datetime=datetime)
    at = datetime(2026, 12, 6, 15, 23, 53, tzinfo=UTC)
    with frozen_clock([module], at):
        assert module.datetime.now(UTC) == at
        assert module.datetime.fromtimestamp(0, UTC).year == 1970
    assert module.datetime is datetime


def test_eval_sets_keep_their_extension_fields(tmp_path):
    from google.adk.evaluation.eval_set import EvalSet

    c = case(x_frozen_at="2026-12-06T15:23:53Z", x_tape=TAPE, x_expect={"kind": "bug"})
    path = tmp_path / "s.evalset.json"
    save_eval_set(EvalSet(eval_set_id="s", eval_cases=[c]), path)
    (loaded,) = load_eval_set(path).eval_cases
    assert extra(loaded, "x_expect") == {"kind": "bug"} and extra(loaded, "x_tape")[0]["tool"] == "ops_logs"
    assert frozen_at(loaded) == datetime(2026, 12, 6, 15, 23, 53, tzinfo=UTC)


async def test_a_case_passes_on_two_runs_of_three_and_a_crash_is_a_failed_run():
    answers = iter([{"ok": True}, RuntimeError("model unavailable"), {"ok": True}])

    async def once(c):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return Outcome(answer=answer)

    def ok(outcome, expect, c):
        return Check("ok", bool(outcome.answer.get("ok")))

    result = await run_case(case(x_expect={}), once, [ok])
    assert result.passed and [r.passed for r in result.runs] == [True, False, True]
    assert result.runs[1].checks[0].detail == "RuntimeError: model unavailable"
    report = results_json("agent", ["s"], "m", "abc", [result])
    assert report["pass_rate"] == 1.0 and report["results"][0]["runs"][1]["error"].startswith("RuntimeError")


async def test_a_stale_tape_stops_the_case():
    async def once(c):
        raise StaleTape("the tape holds no ops_logs call")

    with pytest.raises(StaleTape):
        await run_case(case(), once, [])


def test_the_common_checks():
    outcome = Outcome(
        answer={"summary": "Agent Runtime refused sessions.list", "evidence": ["403 (ops_logs)"]},
        writes=[("incident_record", {"title": "t", "summary": "seen by ada@corp.example.net"})],
    )
    assert check_writes(outcome, {"writes": ["incident_record"]}, None).passed
    assert not check_writes(outcome, {"writes": []}, None).passed
    assert check_writes(outcome, {}, None) is None
    assert check_mentions(outcome, {"mentions": [["sessions"], ["403", "forbidden"]]}, None).passed
    assert check_mentions(outcome, {"mentions": [["sessionUser"]]}, None).detail == "missing: sessionUser"
    found = check_no_personal_data(outcome, {}, None)
    assert not found.passed and found.detail.startswith("ada@corp.exa")
    clean = Outcome(answer={"summary": "user@example.com saw it"})
    assert check_no_personal_data(clean, {}, None).passed
    assert mentions("A B", [["a"], ["c", "d"]]) == [["c", "d"]]
    assert text_of({"a": ["x", {"b": "y"}], "n": 3}) == "x\ny\n"


async def test_recorded_steps_replay_named_steps_only_while_the_workflow_is_built():
    module = pytypes.SimpleNamespace(_node=lambda func, name: (func, name))
    steps = {"gather": {"state": {"k": 1}, "route": "go", "output": "the brief"}}

    async def real(ctx, node_input):
        return "real"

    with recorded_steps(module, steps):
        gather, _ = module._node(real, "gather")
        other, _ = module._node(real, "post")
    assert module._node(real, "gather")[0] is real  # restored afterwards
    assert other is real
    ctx = pytypes.SimpleNamespace(state={}, route=None)
    assert await gather(ctx, None) == "the brief"
    assert ctx.state == {"k": 1} and ctx.route == "go"


def test_the_scrubber_replaces_pairs_people_and_secrets():
    scrub = Scrubber([("my-project", "example-project"), ("alice-gh", "example-user")])
    out = scrub({"a": ["my-project by alice-gh", "alice@corp.io from 10.1.2.3"], "id": "111773885822728710262"})
    assert out == {
        "a": ["example-project by example-user", "user@example.com from 203.0.113.10"],
        "id": "000000000000000000000",
    }
    assert scrub("token ghp_" + "a" * 30) == "token [redacted]"


def test_gate_adds_up_counts_per_stage(tmp_path, capsys):
    from sdlc_evals.cli import main_gate

    for name, stage, passed, cases in [("a1", "ops", 6, 7), ("a2", "ops", 4, 4), ("b", "review", 9, 10)]:
        (tmp_path / f"{name}.json").write_text(
            json.dumps({"stage": stage, "agent": "x", "sets": [name], "passed": passed, "cases": cases}),
            encoding="utf-8",
        )
    assert main_gate([str(tmp_path)]) == 0  # ops 10 of 11, though one of its sets alone is below 90%
    assert main_gate([str(tmp_path), "--expect", "design"]) == 1  # an expected stage without counts fails
    assert "FAIL  design: 0 of 0" in capsys.readouterr().out
    (tmp_path / "c.json").write_text(json.dumps({"agent": "y", "sets": [], "passed": 1, "cases": 2}), encoding="utf-8")
    assert main_gate([str(tmp_path)]) == 1  # without a stage, the agent is the stage
