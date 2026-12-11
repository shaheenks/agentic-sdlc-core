"""The live tasks' night with faked engines, gateway, GitHub, bucket and Cloud Run (DEC-0032): what each task sends,
how it finds its run, the checks, the cleanup; and the target service."""

import asyncio
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from http.server import ThreadingHTTPServer

import httpx
import pytest
from live_tasks.checks import top_severity
from live_tasks.clients import Jira
from live_tasks.night import Clients, Night, Settings, answer_of, fill, record_of
from live_tasks.target import Handler

NOW = datetime(2026, 12, 11, 1, 0, tzinfo=UTC)
APP, CONTROL = "org/live-tasks-app", "org/live-tasks-control"
FEATURE_DOC = (
    "# Feature: Due dates\n## User stories\nAs a user ... so that ...\nAcceptance criteria\n## Open questions\n"
)


class FakeUserAgent:
    def __init__(self, document: str = FEATURE_DOC) -> None:
        self.document, self.created, self.messages = document, [], []

    async def query(self, method, payload):
        self.created.append(payload)
        return {"id": "s1"}

    async def stream(self, method, payload):
        self.messages.append(payload["message"])
        if isinstance(payload["message"], str):  # the request: one review round asked
            call = {
                "id": "q1",
                "name": "adk_request_input",
                "args": {"payload": {"kind": "review_findings", "findings": [{"reviewer": "review-style"}]}},
            }
            yield {"author": "features_and_stories", "content": {"parts": [{"function_call": call}]}}
        else:  # the answer: the workflow ends with its document
            result = {"status": "drafted", "document": self.document}
            yield {"content": {"parts": [{"function_response": {"name": "features_and_stories", "response": result}}]}}


class FakeEngine:
    """An event engine whose sessions appear once the gateway has been asked for the matching run."""

    def __init__(self) -> None:
        self.sessions_by_sub: dict[str, list[dict]] = {}
        self.answer = '```json\n{"summary": "x", "findings": [{"severity": "blocker"}]}\n```'

    def add(self, sub: str, subject: str, run_id: str) -> None:
        state = {
            "sdlc_team": "live-tasks",
            "sdlc_subscription": sub,
            "sdlc_run_id": run_id,
            "sdlc_event": {"subject": subject},
        }
        self.sessions_by_sub.setdefault(sub, []).append({"name": f"engines/e/sessions/{run_id}", "sessionState": state})

    async def sessions(self, since):
        return [s for v in self.sessions_by_sub.values() for s in v]

    async def events(self, session):
        return [{"author": "reviewer", "content": {"parts": [{"text": self.answer}]}}]


class FakeGateway:
    def __init__(self, engine: FakeEngine) -> None:
        self.engine, self.sent = engine, []

    async def simulate(self, team, subscription, repository, number, action):
        self.sent.append((subscription, repository, number, action))
        self.engine.add(subscription, f"{repository}#{number}", f"{subscription}:r{number}")
        return {"matched": 1, "runs": 1}


class FakeGitHub:
    def __init__(self) -> None:
        self.calls = []

    async def head(self, repo, branch):
        self.calls.append(("head", repo, branch))
        return "main-sha"

    async def empty_commit(self, repo, parent, message):
        self.calls.append(("commit", repo, parent))
        return f"new-{parent}"

    async def set_branch(self, repo, branch, sha):
        self.calls.append(("branch", repo, branch, sha))

    async def delete_branch(self, repo, branch):
        self.calls.append(("delete", repo, branch))

    async def open_pulls(self, repo, branch):
        return [{"number": 3}] if repo == APP else []

    async def close(self, repo, number):
        self.calls.append(("close", repo, number))

    async def open_pull(self, repo, branch, base, title, body):
        self.calls.append(("open", repo, branch, base))
        return 21

    async def merge(self, repo, number, title):
        self.calls.append(("merge", repo, number))
        return "merge-sha"

    async def pull_request(self, repo, number):
        return {"state": "open", "head": {"sha": "pr-sha", "ref": "seeded/admin-auth"}}


class FakeBucket:
    async def read(self, path):
        return {"status": "done", "result": {"status": "done", "counts": {"blocker": 1}}}


class FakeJira:
    def __init__(self) -> None:
        self.since = None

    async def resolve_created_since(self, project, since):
        self.since = since
        return ["LIVE-9"]


def plan(*tasks, seed=None):
    return {
        "team": "live-tasks",
        "app_repo": APP,
        "control_repo": CONTROL,
        "jira": {"project": "LIVE"},
        "target_service": "sdlc-dev-live-target",
        "seed": seed or {"control_id": "F-20261211-due", "jira_key": "LIVE-1", "review_pr": 7},
        "tasks": list(tasks),
    }


def night(*tasks, seed=None, user_agent=None):
    engine = FakeEngine()
    clients = Clients(
        user_agent=user_agent or FakeUserAgent(),
        engines={"ci_workflow_agent": engine, "operations_agent": engine},
        gateway=FakeGateway(engine),
        github=FakeGitHub(),
        bucket=None,  # results are written by __main__; the night reads run records from events only
        events=FakeBucket(),
        cloud_run=None,
        jira=FakeJira(),
    )
    return Night(plan(*tasks, seed=seed), clients, Settings("u-1", "live@example.test", "p", "r", poll_seconds=0), NOW)


CHAT = {
    "id": "features",
    "stage": "features-and-stories",
    "kind": "chat",
    "workflow": "features_and_stories",
    "args": {"team": "live-tasks", "brief": "Due dates"},
    "expect": {"mentions": [["due"]]},
}
IMPLEMENT = {
    "id": "implementation",
    "stage": "implementation",
    "kind": "merge_feature",
    "subscription": "ci_implement",
    "needs": ["control_id"],
    "expect": {"status": ["done"]},
}


def review(sub):
    return {
        "id": sub,
        "stage": "x",
        "kind": "review",
        "subscription": sub,
        "needs": ["review_pr"],
        "expect": {"status": ["done"], "top_severity": ["blocker", "major"]},
    }


def test_a_chat_stage_runs_as_the_test_user_in_the_team_and_keeps_the_review_findings():
    n = night(CHAT)
    [result] = asyncio.run(n.run())
    assert result.status == "passed", result
    ua = n.c.user_agent
    assert ua.created == [
        {
            "user_id": "u-1",
            "state": {
                "sdlc_user_email": "live@example.test",
                "sdlc_team": "live-tasks",
                "sdlc_title": "Live task features 2026-12-11",
            },
        }
    ]
    assert "features_and_stories" in ua.messages[0] and '"brief": "Due dates"' in ua.messages[0]
    answer = ua.messages[1]["parts"][0]["function_response"]
    assert answer == {"id": "q1", "name": "adk_request_input", "response": {"result": "keep"}}


def test_a_chat_stage_without_its_template_sections_fails_its_check():
    [result] = asyncio.run(night(CHAT, user_agent=FakeUserAgent("just a due date")).run())
    assert result.status == "failed"
    assert [c["name"] for c in result.checks if not c["passed"]] == ["sections"]


def test_the_implementation_merges_a_fresh_feature_pull_request_and_follows_its_run():
    n = night(IMPLEMENT)
    [result] = asyncio.run(n.run())
    assert result.status == "passed", result
    gh = n.c.github.calls
    branch = "agentic-sdlc/feature/F-20261211-due"
    assert ("close", APP, 3) in gh and ("delete", APP, branch) in gh  # an earlier night's leftovers, first
    assert ("commit", CONTROL, "main-sha") in gh and ("branch", CONTROL, branch, "new-main-sha") in gh
    assert ("open", CONTROL, branch, "main") in gh and ("merge", CONTROL, 21) in gh
    assert n.c.gateway.sent == [("ci_implement", CONTROL, 21, "closed")]
    assert result.run["subject"] == f"{CONTROL}#21"
    assert n.c.jira.since == NOW  # the cleanup resolves the night's Jira tasks
    assert n.cleaned == {"implementation": "closed", "jira": ["LIVE-9"]}  # and the report keeps what it did


def test_both_reviews_share_one_new_commit_on_the_seeded_pull_request():
    n = night(review("ci_security_review"), review("ci_quality_review"))
    results = asyncio.run(n.run())
    assert [r.status for r in results] == ["passed", "passed"], results
    assert [c for c in n.c.github.calls if c[0] == "commit"] == [("commit", APP, "pr-sha")]
    assert ("branch", APP, "seeded/admin-auth", "new-pr-sha") in n.c.github.calls
    assert sorted(s[0] for s in n.c.gateway.sent) == ["ci_quality_review", "ci_security_review"]
    assert all(s[2:] == (7, "synchronize") for s in n.c.gateway.sent)


def test_a_task_without_its_seed_is_skipped_and_the_others_run():
    results = asyncio.run(night(CHAT, IMPLEMENT, seed={"control_id": ""}).run())
    assert [r.status for r in results] == ["passed", "skipped"]
    assert results[1].detail == "not seeded: control_id"


def test_a_run_that_never_ends_times_out_as_an_error():
    n = night({**IMPLEMENT, "limit_minutes": 0})
    n.c.gateway.simulate = lambda *a: asyncio.sleep(0, {"matched": 1})  # no session ever appears
    [result] = asyncio.run(n.run())
    assert result.status == "error" and "no ended ci_implement run" in result.detail


def test_helpers():
    assert record_of("ci_implement:abc") == "events/runs/ci_implement-abc-run.json"
    assert fill({"a": ["{x}-y", "{missing}"]}, {"x": 1}) == {"a": ["1-y", "{missing}"]}
    keys = {"jira_key": "LIVE-2", "story_keys": ["LIVE-3", "LIVE-4"]}
    assert fill([["{jira_key}", "{story_keys}"]], keys) == [["LIVE-2", "LIVE-3", "LIVE-4"]]
    events = [
        {"author": "user", "content": {"parts": [{"text": '{"no": 1}'}]}},
        {"author": "a", "content": {"parts": [{"text": "thinking", "thought": True}, {"text": '{"ok": 2}'}]}},
    ]
    assert answer_of(events) == {"ok": 2}
    assert top_severity({"counts": {"major": 2}}, {}) == "major"
    assert top_severity({}, {"findings": [{"severity": "minor"}]}) == "minor"


@pytest.fixture
def target():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_the_target_fails_only_on_purpose(target):
    assert urllib.request.urlopen(f"{target}/").status == 200
    with pytest.raises(urllib.error.HTTPError) as failed:
        urllib.request.urlopen(f"{target}/fail")
    assert failed.value.code == 500


def test_the_jira_cleanup_searches_by_a_relative_time_and_resolves_what_it_finds():
    seen = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.url.params.get("jql")))
        if request.url.path.endswith("/search/jql"):
            return httpx.Response(200, json={"issues": [{"key": "LIVE-9"}]})
        if request.method == "GET":
            return httpx.Response(200, json={"transitions": [{"id": "31", "to": {"statusCategory": {"key": "done"}}}]})
        return httpx.Response(204)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
            jira = Jira(http, "https://jira.example.test/", "a@example.test", "t")
            return await jira.resolve_created_since("LIVE", datetime.now(UTC) - timedelta(minutes=42, seconds=10))

    assert asyncio.run(go()) == ["LIVE-9"]
    # Jira reads an absolute time in the account's time zone: a relative one covers the night wherever it is.
    assert seen[0][2] == 'project = "LIVE" AND created >= -44m AND statusCategory != Done'
    assert seen[-1][:2] == ("POST", "/rest/api/3/issue/LIVE-9/transitions")
