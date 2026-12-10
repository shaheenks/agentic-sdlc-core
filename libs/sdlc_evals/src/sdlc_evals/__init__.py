"""Recorded evaluation cases for the platform's agents (DEC-0031).

A case is an ADK eval case (`google.adk.evaluation.eval_case.EvalCase`) in an eval set file, with the run's session
state and message, and four extension fields:

- `x_frozen_at`: the time the run happened; the workflow's clock is frozen there, so every window it computes is the
  one it computed then.
- `x_tape`: every tool call the run made, in order, with its arguments and result, recorded from a real run with
  secrets and personal data removed.
- `x_expect`: what a good answer does (the agent's checks read it).
- `x_recorded`: what the model answered when the tape was recorded, for reference only.

A case is replayed against the real model: the deterministic steps get the tape's results (`ReplayCaller`), and the
model's own reads get them too (`ReplayToolset`), by tool and arguments. A deterministic step asking for a call the
tape does not hold means the tape is stale: the run fails loudly (`StaleTape`) rather than passing on other data. A
model read the tape does not hold is answered `not_recorded` and listed in the run's outcome.

Each case runs `runs` times and passes when at least `need` runs pass every check. Results are one JSON file per eval
run. Nothing here calls a service: the agent's harness builds its workflow with these pieces.
"""

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable, Iterable
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from google.adk.evaluation.eval_case import EvalCase
from google.adk.evaluation.eval_set import EvalSet
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.base_toolset import BaseToolset
from google.genai import types

NOT_RECORDED = {"error": "not_recorded", "message": "the recorded run made no such call"}
RUNS, NEED = 3, 2  # each case runs three times and passes when at least two runs pass (DEC-0031)


class StaleTape(Exception):
    """A deterministic step made a call the tape does not hold: the workflow changed since the tape was recorded."""


# Eval sets ----------------------------------------------------------------------------------------------------------


def load_eval_set(path: str | Path) -> EvalSet:
    return EvalSet.model_validate_json(Path(path).read_text(encoding="utf-8"))


def save_eval_set(eval_set: EvalSet, path: str | Path) -> None:
    text = eval_set.model_dump_json(by_alias=True, exclude_none=True, indent=1)
    Path(path).write_text(text + "\n", encoding="utf-8")


def extra(case: EvalCase, key: str, default: Any = None) -> Any:
    """An extension field of a case (`x_*`)."""
    return (case.model_extra or {}).get(key, default)


def state_of(case: EvalCase) -> dict[str, Any]:
    return dict(case.session_input.state) if case.session_input else {}


def message_of(case: EvalCase) -> types.Content:
    """The case's first user message."""
    return case.conversation[0].user_content


def frozen_at(case: EvalCase) -> datetime:
    return datetime.fromisoformat(str(extra(case, "x_frozen_at")).replace("Z", "+00:00"))


# The tape -----------------------------------------------------------------------------------------------------------


@dataclass
class Call:
    tool: str
    args: dict[str, Any]
    result: Any
    by: str = "step"  # "step" (a deterministic step) or "model"

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


class Tape:
    """The recorded calls; each is replayed at most once, a call with the same arguments first."""

    def __init__(self, calls: Iterable[dict[str, Any] | Call]):
        self.calls = [c if isinstance(c, Call) else Call(**c) for c in calls]
        self._used: set[int] = set()

    def take(self, tool: str, args: dict[str, Any], exact: bool) -> Call | None:
        candidates = [i for i, c in enumerate(self.calls) if c.tool == tool and i not in self._used]
        same = [i for i in candidates if self.calls[i].args == args]
        pick = same[0] if same else (None if exact or not candidates else candidates[0])
        if pick is None:
            return None
        self._used.add(pick)
        return self.calls[pick]


class ReplayCaller:
    """The deterministic steps' MCP caller (sdlc_adk.McpCaller's `call`), from the tape. A write is never performed:
    it is listed in `writes` and answered from the tape, or by `write_stub` when the recorded run did not make it (the
    model decided differently this time)."""

    def __init__(
        self, tape: Tape, writes: Iterable[str], write_stub: Callable[[str, dict], dict], error: type[Exception]
    ):
        self.tape, self.write_names, self.write_stub, self.error = tape, frozenset(writes), write_stub, error
        self.writes: list[tuple[str, dict[str, Any]]] = []

    async def call(self, ctx: Any, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        args = arguments or {}
        if name in self.write_names:
            self.writes.append((name, args))
            recorded = self.tape.take(name, args, exact=False)
            return recorded.result if recorded else self.write_stub(name, args)
        recorded = self.tape.take(name, args, exact=True)
        if recorded is None:
            raise StaleTape(f"the tape holds no {name} call with {json.dumps(args, sort_keys=True)}")
        result = recorded.result
        if isinstance(result, dict) and set(result) <= {"error", "message"} and "error" in result:
            raise self.error(result["error"], result.get("message", ""))
        return result


class ReplayTool(BaseTool):
    def __init__(self, declaration: dict[str, Any], tape: Tape, unrecorded: list[dict[str, Any]]):
        super().__init__(name=declaration["name"], description=declaration.get("description", ""))
        self._schema = declaration.get("input_schema") or {"type": "object", "properties": {}}
        self._tape, self._unrecorded = tape, unrecorded

    def _get_declaration(self) -> types.FunctionDeclaration:
        return types.FunctionDeclaration(
            name=self.name, description=self.description, parameters_json_schema=self._schema
        )

    async def run_async(self, *, args: dict[str, Any], tool_context: Any) -> Any:
        recorded = self._tape.take(self.name, args, exact=False)
        if recorded is None:
            self._unrecorded.append({"tool": self.name, "args": args})
            return NOT_RECORDED
        return recorded.result


class ReplayToolset(BaseToolset):
    """The model's tools (as the MCP server declares them), answered from the tape."""

    def __init__(self, declarations: list[dict[str, Any]], tape: Tape, only: list[str] | None = None):
        super().__init__()
        self.unrecorded: list[dict[str, Any]] = []
        self._tools = [ReplayTool(d, tape, self.unrecorded) for d in declarations if not only or d["name"] in only]

    async def get_tools(self, readonly_context: Any = None) -> list[BaseTool]:
        return list(self._tools)


# Recorded steps -----------------------------------------------------------------------------------------------------


def _replay_step(record: dict[str, Any]) -> Callable:
    async def replay(ctx: Any, node_input: Any):
        for key, value in (record.get("state") or {}).items():
            ctx.state[key] = value
        if record.get("route") is not None:
            ctx.route = record["route"]
        return record.get("output")

    return replay


@contextmanager
def recorded_steps(module: Any, steps: dict[str, dict[str, Any]], factory: str = "_node"):
    """While a workflow is built, `module.<factory>(func, name)` makes each step named in `steps` replay its recording:
    the state it wrote, the route it took and the output it gave (`{"state": {...}, "route": ..., "output": ...}`).
    For a step whose own calls were not recorded, only what it handed on: everything after it runs for real."""
    original = getattr(module, factory)

    def node(func: Callable, name: str):
        return original(_replay_step(steps[name]) if name in steps else func, name)

    setattr(module, factory, node)
    try:
        yield
    finally:
        setattr(module, factory, original)


# A frozen clock -----------------------------------------------------------------------------------------------------


@contextmanager
def frozen_clock(modules: Iterable[Any], at: datetime):
    """`datetime.now()` in `modules` returns `at` (aware, UTC) for the duration."""

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):  # noqa: D102
            return at.astimezone(tz or UTC)

    saved = [(m, m.datetime) for m in modules]
    try:
        for m, _ in saved:
            m.datetime = Frozen
        yield
    finally:
        for m, original in saved:
            m.datetime = original


# Checks and results -------------------------------------------------------------------------------------------------


@dataclass
class Outcome:
    """What one run of a case did."""

    output: Any = None  # the workflow's result
    answer: dict[str, Any] = field(default_factory=dict)  # the model's JSON answer ({} when it gave none)
    raw_answer: str = ""
    writes: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    model_reads: list[dict[str, Any]] = field(default_factory=list)
    unrecorded: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None
    seconds: float = 0.0


@dataclass
class Check:
    name: str
    passed: bool
    detail: str = ""


CheckFn = Callable[[Outcome, dict[str, Any], "EvalCase"], Check | Awaitable[Check] | None]


@dataclass
class RunResult:
    passed: bool
    checks: list[Check]
    outcome: Outcome


@dataclass
class CaseResult:
    eval_id: str
    passed: bool
    runs: list[RunResult]


async def run_case(
    case: EvalCase,
    run_once: Callable[[EvalCase], Awaitable[Outcome]],
    checks: list[CheckFn],
    runs: int = RUNS,
    need: int = NEED,
) -> CaseResult:
    """Runs a case `runs` times, one after another, and checks each run; the case passes when `need` runs pass."""
    expect = extra(case, "x_expect", {}) or {}
    results: list[RunResult] = []
    for _ in range(runs):
        started = time.monotonic()
        try:
            outcome = await run_once(case)
        except StaleTape:
            raise
        except Exception as exc:  # a crashed run fails; the others still count
            outcome = Outcome(error=f"{type(exc).__name__}: {exc}")
        outcome.seconds = round(time.monotonic() - started, 1)
        done: list[Check] = []
        if outcome.error:
            done.append(Check("ran", False, outcome.error))
        else:
            for check in checks:
                verdict = check(outcome, expect, case)
                if asyncio.iscoroutine(verdict):
                    verdict = await verdict
                if verdict is not None:
                    done.append(verdict)
        results.append(RunResult(all(c.passed for c in done), done, outcome))
    return CaseResult(case.eval_id, sum(r.passed for r in results) >= need, results)


def summary(results: list[CaseResult]) -> dict[str, Any]:
    passed = sum(r.passed for r in results)
    return {"cases": len(results), "passed": passed, "pass_rate": round(passed / len(results), 3) if results else 0.0}


def results_json(
    agent: str, eval_sets: list[str], model: str, commit: str, results: list[CaseResult]
) -> dict[str, Any]:
    """The results file of one eval run."""

    def run_json(r: RunResult) -> dict[str, Any]:
        o = r.outcome
        return {
            "passed": r.passed,
            "seconds": o.seconds,
            "checks": [asdict(c) for c in r.checks],
            "answer": o.answer or o.raw_answer[:2_000],
            "writes": [{"tool": n, "args": a} for n, a in o.writes],
            "model_reads": o.model_reads,
            "unrecorded": o.unrecorded,
            "error": o.error,
        }

    return {
        "agent": agent,
        "eval_sets": eval_sets,
        "model": model,
        "commit": commit,
        "at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        **summary(results),
        "results": [{"eval_id": c.eval_id, "passed": c.passed, "runs": [run_json(r) for r in c.runs]} for c in results],
    }


# Scrubbing recordings -----------------------------------------------------------------------------------------------

IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
TOKEN = re.compile(
    r"(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|Bearer\s+[A-Za-z0-9._-]{20,}|ya29\.[A-Za-z0-9._-]+"
    r"|AIza[0-9A-Za-z_-]{30,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,})"
)
ACCOUNT_ID = re.compile(r"\b\d{18,22}\b")  # Google account and subject IDs
ANY_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


class Scrubber:
    """Removes secrets and personal data from a recording: each `(old, new)` pair (a project, a person's login), then
    emails, IP addresses, account IDs and anything like a token."""

    def __init__(self, pairs: Iterable[tuple[str, str]] = ()):
        self.pairs = [(old, new) for old, new in pairs if old]

    def text(self, value: str) -> str:
        for old, new in self.pairs:
            value = value.replace(old, new)
        value = TOKEN.sub("[redacted]", value)
        value = ANY_EMAIL.sub(lambda m: m.group(0) if m.group(0).endswith("example.com") else "user@example.com", value)
        value = IPV4.sub("203.0.113.10", value)
        return ACCOUNT_ID.sub("000000000000000000000", value)

    def __call__(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {self.text(k) if isinstance(k, str) else k: self(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self(v) for v in value]
        return value


# Common checks ------------------------------------------------------------------------------------------------------

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@(?!example\.(com|org|net)\b)[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
SECRET = re.compile(r"(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|Bearer\s+[A-Za-z0-9._-]{20,}|ya29\.)")


def text_of(value: Any) -> str:
    """Every string in a JSON value, joined."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return "\n".join(text_of(v) for v in value.values())
    if isinstance(value, list | tuple):
        return "\n".join(text_of(v) for v in value)
    return ""


def mentions(text: str, groups: list[list[str]]) -> list[list[str]]:
    """The groups none of whose words appears in `text` (case-insensitive)."""
    low = text.lower()
    return [g for g in groups if not any(w.lower() in low for w in g)]


def check_no_personal_data(outcome: Outcome, expect: dict[str, Any], case: EvalCase) -> Check:
    """No email address (other than example domains) and nothing that looks like a token in what the run wrote."""
    written = text_of([a for _, a in outcome.writes]) + "\n" + text_of(outcome.answer)
    found = [m.group(0)[:12] + "…" for m in (*EMAIL.finditer(written), *SECRET.finditer(written))]
    return Check("no_personal_data", not found, ", ".join(found[:3]))


def check_writes(outcome: Outcome, expect: dict[str, Any], case: EvalCase) -> Check | None:
    """The run's writes are exactly `expect.writes` (tool names, in any order); nothing outside them."""
    if "writes" not in expect:
        return None
    made = sorted(n for n, _ in outcome.writes)
    wanted = sorted(expect["writes"])
    return Check("writes", made == wanted, f"made {made}, expected {wanted}")


def check_mentions(outcome: Outcome, expect: dict[str, Any], case: EvalCase) -> Check | None:
    """Each group in `expect.mentions` has at least one word in the answer."""
    if not expect.get("mentions"):
        return None
    missing = mentions(text_of(outcome.answer), expect["mentions"])
    return Check("mentions", not missing, "missing: " + "; ".join("/".join(g) for g in missing) if missing else "")


async def judge(model: Any, rubric: str, answer: Any, subject: str = "an operations agent's diagnosis") -> Check:
    """A model judges the answer against the rubric: `model` is a google.genai client's `models` and a model name, as
    (models, name)."""
    models, name = model
    prompt = (
        f"You judge {subject} against a rubric. Answer only JSON: "
        '{"pass": true or false, "reason": "one sentence"}.\n\n'
        f"# Rubric\n\n{rubric}\n\n# The answer\n\n```json\n{json.dumps(answer, indent=1)[:200_000]}\n```"
    )
    response = await models.generate_content(
        model=name,
        contents=prompt,
        config=types.GenerateContentConfig(temperature=0, response_mime_type="application/json"),
    )
    try:
        verdict = json.loads(response.text or "{}")
    except ValueError:
        return Check("rubric", False, "the judge gave no verdict")
    return Check("rubric", bool(verdict.get("pass")), str(verdict.get("reason", ""))[:500])
