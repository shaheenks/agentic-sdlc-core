"""Runs ci_workflow_agent's recorded cases with the real models on Vertex AI (DEC-0031).

    uv run python event_based_agents/ci_workflow_agent/evals/run.py --project <project>          # every case, 3 runs
    uv run python event_based_agents/ci_workflow_agent/evals/run.py --project <project> --case seeded-vulnerability

`--model` is the implementer's model; the reviewers use SDLC_REVIEW_MODEL (default the agent's review model). The
options and exit status are sdlc_evals.cli's. Uses Application Default Credentials (gcloud locally, Workload Identity
Federation in CI) for Vertex AI and the upload; nothing else is called.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import harness  # noqa: E402
from ci_workflow_agent.agent import DEFAULT_MODEL, DEFAULT_MODEL_LOCATION  # noqa: E402
from sdlc_evals.cli import main  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]

if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(harness, ROOT, DEFAULT_MODEL, DEFAULT_MODEL_LOCATION)))
