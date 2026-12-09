"""Runs operations_agent's recorded cases with the real model on Vertex AI (DEC-0031).

    uv run python event_based_agents/operations_agent/evals/run.py --project <project>          # every case, 3 runs
    uv run python event_based_agents/operations_agent/evals/run.py --project <project> --case a2a-router-rollout-failed

Each case runs three times and passes when two runs pass every check; the agent passes when at least 90% of its cases
pass. The results go to `.evals/results/` (git-ignored) or `--out`; the exit status is 1 below the pass rate and 2 when
a tape is stale. With `--upload gs://<bucket>/evaluations/` (or EVAL_RESULTS_URI) the file is also written there, as
`<agent>/<time>-<commit>.json` (CI, DEC-0031). Uses Application Default Credentials (gcloud locally, Workload Identity
Federation in CI) for Vertex AI and the upload; nothing else is called.
"""

import argparse
import asyncio
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import harness  # noqa: E402
from operations_agent.agent import DEFAULT_MODEL, DEFAULT_MODEL_LOCATION  # noqa: E402
from sdlc_adk import gemini  # noqa: E402
from sdlc_evals import NEED, RUNS, StaleTape, load_eval_set, results_json, run_case  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
PASS_RATE = 0.9  # of the agent's cases (DEC-0031)


def commit() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "--short=12", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def upload(uri: str, name: str, text: str) -> None:
    """Writes the results under `uri` (gs://<bucket>/<prefix>/); create only, as the evaluation account may."""
    from google.cloud import storage

    bucket, _, prefix = uri.removeprefix("gs://").partition("/")
    blob = storage.Client().bucket(bucket).blob(f"{prefix.rstrip('/')}/{name}".lstrip("/"))
    blob.upload_from_string(text, content_type="application/json", if_generation_match=0)
    print(f"uploaded {name}")


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--project", default=os.environ.get("GOOGLE_CLOUD_PROJECT"), help="Vertex AI's project")
    parser.add_argument("--model", default=os.environ.get("SDLC_AGENT_MODEL", DEFAULT_MODEL))
    parser.add_argument("--location", default=os.environ.get("SDLC_MODEL_LOCATION", DEFAULT_MODEL_LOCATION))
    parser.add_argument("--judge", help="a model that judges the cases' rubrics; without it, rubrics are skipped")
    parser.add_argument("--case", action="append", help="only this eval case (repeatable)")
    parser.add_argument("--runs", type=int, default=RUNS)
    parser.add_argument("--need", type=int, default=NEED)
    parser.add_argument("--pass-rate", type=float, default=PASS_RATE)
    parser.add_argument("--out", type=Path, help="the results file (default .evals/results/<agent>-<time>.json)")
    parser.add_argument("--upload", default=os.environ.get("EVAL_RESULTS_URI"), help="gs://<bucket>/<prefix>/")
    args = parser.parse_args(argv)
    if not args.project:
        parser.error("--project or GOOGLE_CLOUD_PROJECT names Vertex AI's project")

    judge = None
    if args.judge:
        from google.genai import Client

        judge = (Client(vertexai=True, project=args.project, location=args.location).aio.models, args.judge)

    def model():
        return gemini(args.model, args.location, args.project)

    async def once(case):
        return await harness.run_once(case, model)

    sets, results = [], []
    for path in harness.EVAL_SETS:
        eval_set = load_eval_set(path)
        sets.append(eval_set.eval_set_id)
        for case in eval_set.eval_cases:
            if args.case and case.eval_id not in args.case:
                continue
            try:
                result = await run_case(case, once, harness.checks(judge), args.runs, args.need)
            except StaleTape as exc:
                print(f"STALE  {case.eval_id}: {exc}", file=sys.stderr)
                return 2
            results.append(result)
            runs = " ".join("pass" if r.passed else "fail" for r in result.runs)
            print(f"{'PASS' if result.passed else 'FAIL'}  {case.eval_id}  ({runs})")
            for i, run in enumerate(result.runs, 1):
                for check in run.checks:
                    if not check.passed:
                        print(f"        run {i}: {check.name}: {check.detail}")

    report = results_json(harness.AGENT, sets, args.model, commit(), results)
    out = args.out or ROOT / ".evals" / "results" / f"{harness.AGENT}-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=1, default=str) + "\n", encoding="utf-8")
    print(f"{report['passed']} of {report['cases']} cases passed ({report['pass_rate']:.0%}); results in {out}")
    return 0 if results and report["pass_rate"] >= args.pass_rate else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
