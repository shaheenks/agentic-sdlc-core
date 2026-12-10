"""user_agent's recorded cases without a model or a service (DEC-0031): every case replays through today's workflows,
the drafter giving the document recorded with the case and each reviewer finding nothing, so a workflow change that
breaks a recording fails here, in CI, before anyone spends a model call; and each case's expectations hold for the
recorded document."""

import json
import sys
from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types
from sdlc_evals import check_no_personal_data, check_writes, extra, load_eval_set, run_case

EVALS = Path(__file__).resolve().parents[1] / "evals"
sys.path.insert(0, str(EVALS))

import harness  # noqa: E402

pytestmark = pytest.mark.anyio
CASES = [(path, case) for path in harness.EVAL_SETS for case in load_eval_set(path).eval_cases]


@pytest.fixture
def anyio_backend():
    return "asyncio"


class Recorded(BaseLlm):
    """The drafter gives the recorded document; a reviewer finds nothing; nobody reads."""

    model: str = "recorded"
    document: str = ""

    async def generate_content_async(self, llm_request: LlmRequest, stream: bool = False) -> AsyncGenerator:
        reviewing = "You review the document in the message" in str(llm_request.config.system_instruction or "")
        text = json.dumps({"findings": []}) if reviewing else self.document
        yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text=text)]))


def test_there_are_cases_with_expectations():
    assert len(CASES) >= 6 and (EVALS / "tools.json").is_file()
    for path, case in CASES:
        call = extra(case, "x_call")
        assert path.name == f"{call['tool']}.evalset.json", case.eval_id
        assert extra(case, "x_steps") and extra(case, "x_tape"), case.eval_id
        assert extra(case, "x_expect", {}).get("rubric"), f"{case.eval_id} has no rubric"


@pytest.mark.parametrize("path,case", CASES, ids=[f"{p.stem.split('.')[0]}/{c.eval_id}" for p, c in CASES])
async def test_each_case_replays_with_its_recorded_document(path, case):
    model = Recorded(document=extra(case, "x_recorded")["result"]["document"])

    async def once(c):
        return await harness.run_once(c, lambda name=None: model)

    checks = [
        harness.check_drafted,
        harness.check_sections,
        harness.check_reviewers_answered,
        check_writes,
        harness.check_mentions_document,
        check_no_personal_data,
    ]
    result = await run_case(case, once, checks, runs=1, need=1)
    failed = [f"{c.name}: {c.detail}" for c in result.runs[0].checks if not c.passed]
    assert result.passed, failed or result.runs[0].outcome.error
