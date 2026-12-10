"""ci_workflow_agent's recorded cases without a model or a service (DEC-0031): every case replays through today's
workflows with the answer recorded with it, so a workflow change that breaks a recording fails here, in CI, before
anyone spends a model call; and each case's expectations hold for that answer."""

import json
import sys
from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types
from sdlc_adk.event_runs import WORKFLOW
from sdlc_evals import check_mentions, check_no_personal_data, check_writes, extra, load_eval_set, run_case, state_of

EVALS = Path(__file__).resolve().parents[1] / "evals"
sys.path.insert(0, str(EVALS))

import harness  # noqa: E402

pytestmark = pytest.mark.anyio
CASES = [(path, case) for path in harness.EVAL_SETS for case in load_eval_set(path).eval_cases]


@pytest.fixture
def anyio_backend():
    return "asyncio"


class Recorded(BaseLlm):
    """Gives the answer recorded with the case, and reads nothing."""

    model: str = "recorded"
    answer: str = "{}"

    async def generate_content_async(self, llm_request: LlmRequest, stream: bool = False) -> AsyncGenerator:
        yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text=self.answer)]))


def test_there_are_cases_with_expectations():
    assert len(CASES) >= 10 and (EVALS / "tools.json").is_file()
    for path, case in CASES:
        state = state_of(case)
        assert path.name == f"{state[WORKFLOW]}.evalset.json", case.eval_id
        assert extra(case, "x_steps"), f"{case.eval_id} has no recorded first step"
        assert extra(case, "x_expect", {}).get("status"), f"{case.eval_id} expects no status"
        actor = state.get("sdlc_event", {}).get("actor", "")
        assert actor in ("", "example-user"), f"{case.eval_id} names a real person"


@pytest.mark.parametrize("path,case", CASES, ids=[f"{p.stem.split('.')[0]}/{c.eval_id}" for p, c in CASES])
async def test_each_case_replays_with_its_recorded_answer(path, case):
    recorded = (extra(case, "x_recorded") or {}).get("answer")
    model = Recorded(answer=json.dumps(recorded) if isinstance(recorded, dict) else str(recorded or ""))

    async def once(c):
        return await harness.run_once(c, lambda name=None: model)

    # Without the model's reads and builds: the checks on what the answer and the workflow's result say.
    checks = [
        harness.check_answer,
        harness.check_status,
        harness.check_severity,
        harness.check_findings_located,
        check_writes,
        check_mentions,
        check_no_personal_data,
    ]
    result = await run_case(case, once, checks, runs=1, need=1)
    failed = [f"{c.name}: {c.detail}" for c in result.runs[0].checks if not c.passed]
    assert result.passed, failed
