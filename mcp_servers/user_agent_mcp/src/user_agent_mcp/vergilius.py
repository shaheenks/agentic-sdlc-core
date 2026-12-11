"""The relay to Vergilius search (DEC-0033): Vergilius's MCP search server, deployed and operated outside this
platform (for example on Cloud Run, like Knowledge Search), with its graph of code, documentation and Jira issues.

user_agent_mcp stores no Vergilius data. It calls the backend's `search` tool with the agent's arguments, unchanged in
meaning. Vergilius's tags narrow or boost results; they are not access control, and no knowledge tag of the caller
is added: who may search is decided by the `vergilius` tool group alone. The relay proves itself with its own
service account's Google ID token for the backend's URL, which Cloud Run IAM checks; the user's token is never sent.

Vergilius's server is built on the MCP TypeScript SDK in stateless mode. It accepts protocol revisions up to
2025-11-25 (`VERGILIUS_MCP_PROTOCOL`) and may answer a POST as a server-sent event stream, so this client reads
either a JSON body or the stream."""

import itertools
import json
from typing import Any

import httpx

from user_agent_mcp.errors import ToolError
from user_agent_mcp.knowledge import KnowledgeClient

PROTOCOL = "2025-11-25"
TOOL = "search"
INVALID_PARAMS = -32602
UNAVAILABLE = ("vergilius_unavailable", "Vergilius search is unavailable; try again later")


def _from_stream(text: str, request_id: int) -> dict[str, Any] | None:
    """The JSON-RPC message answering `request_id` in a server-sent event stream: each event's `data:` lines
    joined."""
    for event in text.replace("\r\n", "\n").split("\n\n"):
        data = "\n".join(line[5:].lstrip() for line in event.split("\n") if line.startswith("data:"))
        if not data:
            continue
        try:
            message = json.loads(data)
        except ValueError:
            continue
        if isinstance(message, dict) and message.get("id") == request_id:
            return message
    return None


class VergiliusClient(KnowledgeClient):
    """One stateless `tools/call` per request; the ID token handling is the knowledge relay's."""

    def __init__(
        self, url: str, auth: str = "id_token", http: httpx.AsyncClient | None = None, protocol: str = PROTOCOL
    ) -> None:
        super().__init__(url, auth, http or httpx.AsyncClient(timeout=60))
        self.protocol = protocol
        self._ids = itertools.count(1)

    async def search(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """The backend's `search`; its result, or a ToolError in the agent's terms."""
        request_id = next(self._ids)
        request = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "tools/call",
            "params": {"name": TOOL, "arguments": arguments},
        }
        headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": self.protocol}
        try:
            if self.auth == "id_token":
                headers["Authorization"] = f"Bearer {await self._id_token()}"
            response = await self.http.post(f"{self.url}/mcp", json=request, headers=headers)
            if response.status_code != 200:
                raise ToolError(*UNAVAILABLE)
            if response.headers.get("content-type", "").startswith("text/event-stream"):
                reply = _from_stream(response.text, request_id)
            else:
                reply = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise ToolError(*UNAVAILABLE) from exc
        if not isinstance(reply, dict):
            raise ToolError(*UNAVAILABLE)
        error = reply.get("error")
        if isinstance(error, dict):
            if error.get("code") == INVALID_PARAMS:  # a bad tag, mode or filter: the agent can correct it
                raise ToolError("invalid_argument", str(error.get("message") or "invalid argument")[:500])
            raise ToolError(*UNAVAILABLE)
        result = reply.get("result")
        if not isinstance(result, dict) or result.get("isError"):
            raise ToolError(*UNAVAILABLE)
        payload = result.get("structuredContent")
        if not isinstance(payload, dict):
            try:
                payload = json.loads(result["content"][0]["text"])
            except (KeyError, IndexError, TypeError, ValueError) as exc:
                raise ToolError(*UNAVAILABLE) from exc
        if not isinstance(payload, dict):
            raise ToolError(*UNAVAILABLE)
        return payload
