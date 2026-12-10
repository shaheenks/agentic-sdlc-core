"""The checks of a live task: those of the recorded cases (DEC-0031) that hold for a live run, from sdlc_evals.

A chat stage's document: drafted, its template's sections, every reviewer answered, the mentions, no personal data,
the rubric. An event agent's run: it ended, its status, the top severity of its findings, an operations diagnosis's
outcome or kind, the mentions, no personal data, the rubric.
"""

from typing import Any

from sdlc_evals import Check, Outcome, check_mentions, check_no_personal_data, judge, text_of

SECTIONS = {  # as user_agent's evals (interactive_agents/user_agent/evals/harness.py): each skill template's sections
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
    "merge_feature": "an implementation report",
    "review": "a code review of a pull request",
    "redeploy": "an operations agent's deployment check",
    "error_burst": "an operations agent's diagnosis",
}
SEVERITIES = ("blocker", "major", "minor", "info")


def top_severity(output: dict[str, Any], answer: dict[str, Any]) -> str:
    counts = output.get("counts") or {}
    for severity in SEVERITIES:
        if counts.get(severity):
            return severity
    found = {str(f.get("severity", "")).lower() for f in answer.get("findings") or () if isinstance(f, dict)}
    return next((s for s in SEVERITIES if s in found), "none")


def _one_of(name: str, value: Any, wanted: list[str]) -> Check:
    return Check(name, value in wanted, f"{value!r}, expected {' or '.join(map(str, wanted))}")


async def check_task(task: dict[str, Any], outcome: dict[str, Any], judge_model: Any | None) -> list[Check]:
    expect = task.get("expect") or {}
    kind = task["kind"]
    checks: list[Check] = []
    if kind == "chat":
        output, document = outcome.get("output") or {}, outcome.get("document") or ""
        checks.append(
            Check(
                "drafted",
                output.get("status") == "drafted" and bool(document.strip()),
                f"status {output.get('status')!r}, {len(document)} characters",
            )
        )
        missing = [s for s in SECTIONS.get(task["workflow"], ()) if s.lower() not in document.lower()]
        checks.append(Check("sections", not missing, f"missing {missing}" if missing else ""))
        bad = sorted(
            {
                f.get("reviewer", "?")
                for f in outcome.get("first_round_findings") or ()
                if f.get("problem") == "unreadable review"
            }
        )
        checks.append(Check("reviewers_answered", not bad, f"unreadable: {bad}" if bad else ""))
        subject_answer: Any = document
        seen = Outcome(answer={"document": document})
    else:
        record, output, answer = outcome.get("record") or {}, outcome.get("output") or {}, outcome.get("answer") or {}
        checks.append(
            Check(
                "ended",
                record.get("status") not in ("failed", "running"),
                f"record {record.get('status')!r}, {output.get('code') or output.get('reason') or ''}",
            )
        )
        if "status" in expect:
            checks.append(_one_of("status", output.get("status") or answer.get("status"), expect["status"]))
        if "top_severity" in expect:
            checks.append(_one_of("top_severity", top_severity(output, answer), expect["top_severity"]))
        for key in ("outcome", "kind"):
            if key in expect:
                checks.append(_one_of(key, answer.get(key) or output.get(key), expect[key]))
        subject_answer = {"result": output, "answer": answer}
        seen = Outcome(answer=subject_answer)
    for check in (check_mentions(seen, expect, None), check_no_personal_data(seen, expect, None)):
        if check is not None:
            checks.append(check)
    if expect.get("rubric") and judge_model is not None:
        checks.append(
            await judge(judge_model, expect["rubric"], subject_answer, SUBJECTS[task.get("workflow") or kind])
        )
    return checks


__all__ = ["check_task", "text_of", "top_severity"]
