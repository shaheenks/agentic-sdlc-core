"""vergilius_search: relayed to the Vergilius search backend (Vergilius's MCP server, operated outside this
platform) for those given its tool group, with the agent's own filters and nothing of the caller's added
(DEC-0033)."""

import json

import httpx
import pytest
from sdlc_identity import GoogleTokens
from starlette.testclient import TestClient
from test_user_agent_mcp import CONFIG, NOW, PUBLIC_URL, mcp, publish, verify_locally
from user_agent_mcp import create_app, create_platform
from user_agent_mcp.settings import Settings
from user_agent_mcp.vergilius import VergiliusClient

VERGILIUS_URL = "https://vergilius-search.example.test"
VERGILIUS_CONFIG = {
    **CONFIG,
    "tool_groups": {**CONFIG["tool_groups"], "vergilius": {"description": "-", "tools": ["vergilius_search"]}},
    "surfaces": {
        "sdlc_ui": CONFIG["surfaces"]["sdlc_ui"],
        "user_agent": {
            "description": "-",
            "tool_groups": [*CONFIG["surfaces"]["user_agent"]["tool_groups"], "vergilius"],
        },
    },
    "user_groups": {"early-adopters": {"description": "-"}},
    "grants": [
        *CONFIG["grants"],
        {
            "id": "early-adopters",
            "description": "-",
            "tool_groups": ["vergilius"],
            "to": {"user_groups": ["early-adopters"]},
        },
    ],
    "members": {
        "ada@example.test": {"teams": {"payments": ["member"]}, "user_groups": ["early-adopters"]},
        "grace@example.test": {"teams": {"payments": ["member"]}, "user_groups": []},
    },
}
HITS = [
    {
        "nodeId": "s1",
        "score": 0.9,
        "domain": "code",
        "label": "Symbol",
        "ranks": {"keyword": 1},
        "properties": {"Name": "LedgerClient", "FilePath": "[payments-api] src/ledger.py", "StartLine": 10},
    },
    {"nodeId": "s2", "score": 0.5, "domain": "code", "label": "Symbol", "properties": {"Name": "LedgerMirror"}},
]


def fake_vergilius(received, stream=True):
    """Vergilius's search server faked: records each tools/call (headers, arguments) and answers as the MCP
    TypeScript SDK does, as an event stream; a tag without a namespace is refused with -32602."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/mcp"
        message = json.loads(request.content)
        params = message["params"]
        received.append((dict(request.headers), params["name"], params["arguments"]))
        args = params["arguments"]
        if any(":" not in t for t in args.get("tagsAny") or []):
            reply = {
                "jsonrpc": "2.0",
                "id": message["id"],
                "error": {"code": -32602, "message": "Invalid tag in tagsAny"},
            }
        elif args["query"] == "down":
            return httpx.Response(503)
        else:
            hits = HITS[:1] if args.get("tagsAny") else HITS  # the backend applies the filter
            found = {"query": args["query"], "mode": args["mode"], "total": len(hits), "results": hits}
            if args.get("tagsAny"):
                found["appliedScope"] = {"tagsAny": args["tagsAny"]}
            reply = {
                "jsonrpc": "2.0",
                "id": message["id"],
                "result": {"content": [{"type": "text", "text": json.dumps(found)}]},
            }
        if stream:
            body = f"event: message\ndata: {json.dumps(reply)}\n\n"
            return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json=reply)

    return handler


def build(tmp_path, received=None, configured=True, stream=True, config=VERGILIUS_CONFIG):
    config_root = tmp_path / "config"
    publish(config_root, config)
    settings = Settings("test", str(config_root), tmp_path / "store", PUBLIC_URL, None, None, "1", 0)
    transport = httpx.MockTransport(fake_vergilius(received if received is not None else [], stream))
    client = VergiliusClient(VERGILIUS_URL, "none", http=httpx.AsyncClient(transport=transport))
    platform = create_platform(
        settings,
        tokens=GoogleTokens(verify_id_token=verify_locally, clock=lambda: NOW),
        vergilius=client if configured else None,
    )
    platform.store.load()
    return TestClient(create_app(platform=platform))


def answer(client, who, **arguments):
    response = mcp(client, who, "tools/call", {"name": "vergilius_search", "arguments": arguments})
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    return json.loads(result["content"][0]["text"]), result.get("isError", False)


def listed(client, who):
    return {t["name"] for t in mcp(client, who, "tools/list").json()["result"]["tools"]}


@pytest.fixture
def client(tmp_path):
    with build(tmp_path) as c:
        yield c


def test_the_group_gives_the_tool_on_the_surfaces_that_carry_it(client):
    assert "vergilius_search" in listed(client, "ada-agent")
    assert "vergilius_search" not in listed(client, "ada-ui")  # sdlc_ui's surface here lacks the group
    assert "vergilius_search" not in listed(client, "grace-ui")


def test_a_search_is_relayed_with_the_agents_arguments_only(tmp_path):
    received = []
    with build(tmp_path, received) as c:
        found, error = answer(c, "ada-agent", query="ledger", mode="keyword", domain="code", repo="payments-api")
    assert not error and found["engine"] == "vergilius"
    assert "not access control" in found["filtering"]
    assert {r["nodeId"] for r in found["results"]} == {"s1", "s2"}
    assert "ranks" not in found["results"][0]  # only what the agent needs
    headers, tool, arguments = received[0]
    assert tool == "search"
    assert arguments == {"query": "ledger", "mode": "keyword", "domain": "code", "limit": 8, "repo": "payments-api"}
    assert headers["mcp-protocol-version"] == "2025-11-25" and "authorization" not in headers  # auth none here
    assert "x-sdlc-user-email" not in headers  # nothing of the user leaves user_agent_mcp


def test_the_agents_filters_reach_the_backend_and_its_scope_is_reported(client):
    found, _ = answer(client, "ada-agent", query="ledger", tagsAny=["team:payments"], preferTags=["team:payments"])
    assert [r["nodeId"] for r in found["results"]] == ["s1"]
    assert found["applied_scope"] == {"tagsAny": ["team:payments"]}


def test_a_plain_json_answer_works_too(tmp_path):
    with build(tmp_path, stream=False) as c:
        found, error = answer(c, "ada-agent", query="ledger")
    assert not error and len(found["results"]) == 2


@pytest.mark.parametrize(
    "arguments",
    [
        {"tagsAny": ["payments"]},  # refused by the backend: a tag needs a namespace
        {"mode": "vector"},
        {"domain": "jira"},
        {"untagged": "maybe"},
        {"limit": 50},
        {"tagsAll": "team:payments"},
    ],
)
def test_bad_arguments_are_invalid(client, arguments):
    found, error = answer(client, "ada-agent", query="ledger", **arguments)
    assert error and found["error"] == "invalid_argument"


def test_a_failing_or_missing_backend_is_unavailable(client, tmp_path):
    found, error = answer(client, "ada-agent", query="down")
    assert error and found["error"] == "vergilius_unavailable"
    with build(tmp_path / "unconfigured", configured=False) as c:
        found, error = answer(c, "ada-agent", query="ledger")
    assert error and found["error"] == "vergilius_unavailable"


def test_settings_refuse_no_caller_proof_outside_local():
    base = {"CONFIG_SOURCE": "x", "STORE_MOUNT_PATH": "y", "VERGILIUS_SEARCH_URL": VERGILIUS_URL + "/"}
    local = Settings.from_env({**base, "VERGILIUS_AUTH": "none"})
    assert local.vergilius_search_url == VERGILIUS_URL and local.vergilius_protocol == "2025-11-25"
    with pytest.raises(SystemExit):
        Settings.from_env({**base, "VERGILIUS_AUTH": "none", "SDLC_ENV": "dev"})
    with pytest.raises(SystemExit):
        Settings.from_env({**base, "VERGILIUS_AUTH": "basic"})
    assert Settings.from_env({**base, "SDLC_ENV": "dev"}).vergilius_auth == "id_token"
