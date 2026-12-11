"""The command line of an agent's recorded cases (DEC-0031), shared by each agent's `evals/run.py`.

An agent's harness module provides `AGENT`, `EVAL_SETS`, `run_once(case, model)` and `checks(judge)`; `model(name)`
makes a Vertex AI model (the run's `--model` when `name` is None). Each case runs `--runs` times and passes on
`--need`; the agent passes at `--pass-rate` of its cases. `--set` runs only the named eval sets (the file name before
`.evalset.json`), so CI can run an agent's sets in parallel jobs; `--counts` writes the run's case counts alone under
a `--stage`, which `main_gate` adds up per stage. The results file goes to `.evals/results/` or `--out`, and with
`--upload gs://<bucket>/<prefix>/` (or EVAL_RESULTS_URI) to `<prefix>/<agent>/<time>-<commit>.json` too. Exit status:
0 at or above the pass rate, 1 below it, 2 when a tape is stale.
"""

import argparse
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType

from sdlc_evals import NEED, RUNS, StaleTape, load_eval_set, results_json, run_case

PASS_RATE = 0.9  # of an agent's cases (DEC-0031)


def commit(root: Path) -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "--short=12", "HEAD"], cwd=root, capture_output=True, text=True, check=True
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


def set_name(path: str | Path) -> str:
    return Path(path).name.split(".")[0]


async def main(
    harness: ModuleType, root: Path, default_model: str, default_location: str, argv: list[str] | None = None
) -> int:
    parser = argparse.ArgumentParser(description=harness.__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--project", default=os.environ.get("GOOGLE_CLOUD_PROJECT"), help="Vertex AI's project")
    parser.add_argument("--model", default=os.environ.get("SDLC_AGENT_MODEL", default_model))
    parser.add_argument("--location", default=os.environ.get("SDLC_MODEL_LOCATION", default_location))
    parser.add_argument("--judge", help="a model that judges the cases' rubrics; without it, rubrics are skipped")
    parser.add_argument("--set", action="append", help="only this eval set, such as implement (repeatable)")
    parser.add_argument("--case", action="append", help="only this eval case (repeatable)")
    parser.add_argument("--runs", type=int, default=RUNS)
    parser.add_argument("--need", type=int, default=NEED)
    parser.add_argument("--pass-rate", type=float, default=PASS_RATE)
    parser.add_argument("--out", type=Path, help="the results file (default .evals/results/<agent>-<time>.json)")
    parser.add_argument("--counts", type=Path, help="also write the case counts alone, for main_gate")
    parser.add_argument("--stage", help="the SDLC stage the counts belong to (default: the agent)")
    parser.add_argument("--upload", default=os.environ.get("EVAL_RESULTS_URI"), help="gs://<bucket>/<prefix>/")
    args = parser.parse_args(argv)
    if not args.project:
        parser.error("--project or GOOGLE_CLOUD_PROJECT names Vertex AI's project")

    from sdlc_adk import gemini

    judge = None
    genai = None  # kept for the whole run: a collected Client closes the HTTP client its models use
    if args.judge:
        from google.genai import Client

        genai = Client(vertexai=True, project=args.project, location=args.location)
        judge = (genai.aio.models, args.judge)

    def model(name: str | None = None):
        return gemini(name or args.model, args.location, args.project)

    async def once(case):
        return await harness.run_once(case, model)

    sets, results = [], []
    for path in harness.EVAL_SETS:
        if args.set and set_name(path) not in args.set:
            continue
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
            result.eval_id = f"{set_name(path)}/{case.eval_id}"  # IDs repeat across workflows
            results.append(result)
            runs = " ".join("pass" if r.passed else "fail" for r in result.runs)
            print(f"{'PASS' if result.passed else 'FAIL'}  {result.eval_id}  ({runs})", flush=True)
            for i, run in enumerate(result.runs, 1):
                for check in run.checks:
                    if not check.passed:
                        print(f"        run {i}: {check.name}: {check.detail}", flush=True)

    revision = commit(root)
    report = results_json(harness.AGENT, sets, args.model, revision, results)
    stamp = f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}"
    out = args.out or root / ".evals" / "results" / f"{harness.AGENT}-{stamp}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(report, indent=1, default=str) + "\n"
    out.write_text(text, encoding="utf-8")
    print(f"{report['passed']} of {report['cases']} cases passed ({report['pass_rate']:.0%}); results in {out}")
    if args.counts:
        counts = {"stage": args.stage or harness.AGENT, "agent": harness.AGENT, "sets": sets}
        counts |= {"passed": report["passed"], "cases": report["cases"]}
        args.counts.parent.mkdir(parents=True, exist_ok=True)
        args.counts.write_text(json.dumps(counts) + "\n", encoding="utf-8")
    if args.upload:
        upload(args.upload, f"{harness.AGENT}/{stamp}-{revision}.json", text)
    return 0 if results and report["pass_rate"] >= args.pass_rate else 1


def main_gate(argv: list[str] | None = None) -> int:
    """Adds up the `--counts` files of parallel jobs and applies the pass rate per stage (DEC-0031)."""
    parser = argparse.ArgumentParser(description=main_gate.__doc__)
    parser.add_argument("counts", nargs="+", type=Path, help="counts files, or folders holding them")
    parser.add_argument("--expect", action="append", default=[], help="a stage that must have counts (repeatable)")
    parser.add_argument("--pass-rate", type=float, default=PASS_RATE)
    args = parser.parse_args(argv)
    files = [f for p in args.counts for f in (sorted(p.rglob("*.json")) if p.is_dir() else [p])]
    stages: dict[str, list[int]] = {name: [0, 0] for name in args.expect}
    for f in files:
        counts = json.loads(f.read_text(encoding="utf-8"))
        total = stages.setdefault(counts.get("stage") or counts["agent"], [0, 0])
        total[0] += counts["passed"]
        total[1] += counts["cases"]
    failed = False
    for name, (passed, cases) in sorted(stages.items()):
        rate = passed / cases if cases else 0.0
        ok = cases > 0 and rate >= args.pass_rate
        failed |= not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {passed} of {cases} cases ({rate:.0%})")
    return 1 if failed or not stages else 0


if __name__ == "__main__":
    sys.exit(main_gate())
