"""The systems the live tasks drive and read (DEC-0032), each behind a small client over one httpx client.

- `Engine`: an Agent Runtime engine: user_agent's sessions as the test user (as sdlc_ui opens them), and the event
  engines' sessions of the system user, read to find and follow the night's runs.
- `Gateway`: the event gateway's /simulate, as the `live_tasks` surface for the test user.
- `GitHub`: the two test repositories, with a token limited to them: empty commits, the feature pull request the job
  merges in place of the test team's person, and the cleanup.
- `Jira`: resolving the night's tasks in the test project.
- `CloudRun`: a new revision of the target service.
- `Bucket`: the event runner's run records (`events/runs/` of the event gateway's bucket) and the results
  (`evaluations/live/` of the artifact bucket, create-only).
"""

import asyncio
import base64
import json
import math
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import httpx

AIPLATFORM = "https://{region}-aiplatform.googleapis.com"
RUN_API = "https://run.googleapis.com/v2"
GITHUB_API = "https://api.github.com"
STORAGE = "https://storage.googleapis.com"
SYSTEM_USER = "system"  # the Agent Runtime user of unattended runs (event_gateway.runs)

Token = Callable[[], Awaitable[str]]


class Failed(Exception):
    """A call the night cannot do without; the message never quotes a response body."""


def _check(response: httpx.Response, what: str) -> httpx.Response:
    if response.status_code >= 400:
        raise Failed(f"{what}: HTTP {response.status_code}")
    return response


class Engine:
    def __init__(self, http: httpx.AsyncClient, resource: str, region: str, token: Token) -> None:
        self.http, self.resource, self.token = http, resource, token
        self.base = AIPLATFORM.format(region=region)

    async def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {await self.token()}"}

    async def query(self, method: str, payload: dict[str, Any]) -> Any:
        response = await self.http.post(
            f"{self.base}/v1/{self.resource}:query",
            json={"class_method": method, "input": payload},
            headers=await self._headers(),
        )
        return _check(response, f"agent {method}").json().get("output")

    async def stream(self, method: str, payload: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        """A streaming method's items, one JSON value per line (SSE `data:` framing tolerated)."""
        body = {"class_method": method, "input": payload}
        url = f"{self.base}/v1/{self.resource}:streamQuery?alt=sse"
        async with self.http.stream("POST", url, json=body, headers=await self._headers(), timeout=None) as response:
            _check(response, f"agent {method}")
            async for line in response.aiter_lines():
                text = line.strip().removeprefix("data:").strip()
                if not text or text.startswith(":"):
                    continue
                try:
                    item = json.loads(text)
                except ValueError:
                    continue
                if isinstance(item, dict):
                    yield item

    async def sessions(self, since: datetime, user_id: str = SYSTEM_USER) -> list[dict[str, Any]]:
        """The user's sessions updated since `since`, newest first, with their state."""
        found, page = [], ""
        while True:
            params = {"filter": f'user_id="{user_id}"', "orderBy": "update_time desc", "pageSize": "100"}
            if page:
                params["pageToken"] = page
            response = await self.http.get(
                f"{self.base}/v1beta1/{self.resource}/sessions", params=params, headers=await self._headers()
            )
            body = _check(response, "agent sessions").json()
            batch = body.get("sessions") or []
            fresh = [s for s in batch if _time(s.get("updateTime")) >= since]
            found.extend(fresh)
            page = body.get("nextPageToken") or ""
            if not page or len(fresh) < len(batch):
                return found

    async def events(self, session: str) -> list[dict[str, Any]]:
        """A session's events, oldest first; `session` is its resource name."""
        events, page = [], ""
        while True:
            params = {"pageSize": "100", **({"pageToken": page} if page else {})}
            response = await self.http.get(
                f"{self.base}/v1beta1/{session}/events", params=params, headers=await self._headers()
            )
            body = _check(response, "agent session events").json()
            events.extend(body.get("sessionEvents") or [])
            page = body.get("nextPageToken") or ""
            if not page:
                return events


def _time(value: Any) -> datetime:
    text = str(value or "1970-01-01T00:00:00Z")
    text = re.sub(r"(\.\d{6})\d+", r"\1", text).replace("Z", "+00:00")
    return datetime.fromisoformat(text)


class Gateway:
    """/simulate as the live_tasks surface (DEC-0016, DEC-0032): the job's ID token, the test user's ID and email."""

    def __init__(self, http: httpx.AsyncClient, url: str, id_token: Token, user_id: str, email: str) -> None:
        self.http, self.url, self.id_token, self.user_id, self.email = http, url.rstrip("/"), id_token, user_id, email

    async def simulate(self, team: str, subscription: str, repository: str, number: int, action: str) -> dict:
        headers = {
            "Authorization": f"Bearer {await self.id_token()}",
            "X-SDLC-User-Id": self.user_id,
            "X-SDLC-User-Email": self.email,
        }
        body = {
            "team": team,
            "subscription": subscription,
            "repository": repository,
            "number": number,
            "action": action,
        }
        response = await self.http.post(f"{self.url}/simulate", json=body, headers=headers)
        if response.status_code not in (200, 202):
            raise Failed(f"simulate {subscription} on {repository}#{number}: HTTP {response.status_code}")
        result = response.json()
        if result.get("duplicate"):
            raise Failed(f"simulate {subscription} on {repository}#{number}: a duplicate of an earlier event")
        return result


class GitHub:
    def __init__(self, http: httpx.AsyncClient, token: str) -> None:
        self.http = http
        self.headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    async def _call(self, method: str, path: str, what: str, **kwargs) -> Any:
        response = await self.http.request(method, f"{GITHUB_API}{path}", headers=self.headers, **kwargs)
        _check(response, what)
        return response.json() if response.content else {}

    async def head(self, repo: str, branch: str) -> str | None:
        response = await self.http.get(f"{GITHUB_API}/repos/{repo}/git/ref/heads/{branch}", headers=self.headers)
        if response.status_code == 404:
            return None
        return _check(response, f"{repo} ref {branch}").json()["object"]["sha"]

    async def empty_commit(self, repo: str, parent: str, message: str) -> str:
        """A commit with its parent's tree: a new commit, the same files."""
        commit = await self._call("GET", f"/repos/{repo}/git/commits/{parent}", f"{repo} commit")
        made = await self._call(
            "POST",
            f"/repos/{repo}/git/commits",
            f"{repo} new commit",
            json={"message": message, "tree": commit["tree"]["sha"], "parents": [parent]},
        )
        return made["sha"]

    async def set_branch(self, repo: str, branch: str, sha: str) -> None:
        if await self.head(repo, branch) is None:
            await self._call(
                "POST",
                f"/repos/{repo}/git/refs",
                f"{repo} new branch",
                json={"ref": f"refs/heads/{branch}", "sha": sha},
            )
        else:
            await self._call(
                "PATCH",
                f"/repos/{repo}/git/refs/heads/{branch}",
                f"{repo} move branch",
                json={"sha": sha, "force": True},
            )

    async def delete_branch(self, repo: str, branch: str) -> None:
        response = await self.http.delete(f"{GITHUB_API}/repos/{repo}/git/refs/heads/{branch}", headers=self.headers)
        if response.status_code not in (204, 404, 422):
            raise Failed(f"{repo} delete branch: HTTP {response.status_code}")

    async def pull_request(self, repo: str, number: int) -> dict[str, Any]:
        return await self._call("GET", f"/repos/{repo}/pulls/{number}", f"{repo}#{number}")

    async def open_pulls(self, repo: str, branch: str) -> list[dict[str, Any]]:
        owner = repo.split("/")[0]
        return await self._call(
            "GET", f"/repos/{repo}/pulls", f"{repo} pulls", params={"state": "open", "head": f"{owner}:{branch}"}
        )

    async def open_pull(self, repo: str, branch: str, base: str, title: str, body: str) -> int:
        made = await self._call(
            "POST",
            f"/repos/{repo}/pulls",
            f"{repo} open pull request",
            json={"head": branch, "base": base, "title": title, "body": body},
        )
        return int(made["number"])

    async def merge(self, repo: str, number: int, title: str) -> str:
        merged = await self._call(
            "PUT",
            f"/repos/{repo}/pulls/{number}/merge",
            f"{repo}#{number} merge",
            json={"merge_method": "merge", "commit_title": title},
        )
        return merged.get("sha", "")

    async def close(self, repo: str, number: int) -> None:
        await self._call("PATCH", f"/repos/{repo}/pulls/{number}", f"{repo}#{number} close", json={"state": "closed"})


class Jira:
    def __init__(self, http: httpx.AsyncClient, base_url: str, email: str, token: str) -> None:
        self.http, self.base = http, base_url.rstrip("/")
        basic = base64.b64encode(f"{email}:{token}".encode()).decode()
        self.headers = {"Authorization": f"Basic {basic}", "Accept": "application/json"}

    async def resolve_created_since(self, project: str, since: datetime) -> list[str]:
        """Moves the project's open issues created since `since` to a done status; returns their keys."""
        # A relative time: Jira reads an absolute one in the account's own time zone, not UTC.
        minutes = math.ceil((datetime.now(UTC) - since).total_seconds() / 60) + 1
        jql = f'project = "{project}" AND created >= -{minutes}m AND statusCategory != Done'
        response = await self.http.get(
            f"{self.base}/rest/api/3/search/jql",
            headers=self.headers,
            params={"jql": jql, "fields": "summary", "maxResults": "50"},
        )
        issues = _check(response, "jira search").json().get("issues") or []
        done = []
        for issue in issues:
            key = issue["key"]
            response = await self.http.get(f"{self.base}/rest/api/3/issue/{key}/transitions", headers=self.headers)
            transitions = _check(response, f"jira {key} transitions").json().get("transitions") or []
            to_done = next(
                (t for t in transitions if (t.get("to") or {}).get("statusCategory", {}).get("key") == "done"), None
            )
            if to_done:
                response = await self.http.post(
                    f"{self.base}/rest/api/3/issue/{key}/transitions",
                    headers=self.headers,
                    json={"transition": {"id": to_done["id"]}},
                )
                _check(response, f"jira {key} transition")
                done.append(key)
        return done


class CloudRun:
    def __init__(self, http: httpx.AsyncClient, token: Token) -> None:
        self.http, self.token = http, token

    async def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {await self.token()}"}

    async def service(self, name: str) -> dict[str, Any]:
        return _check(await self.http.get(f"{RUN_API}/{name}", headers=await self._headers()), "service").json()

    async def redeploy(self, name: str, night: str, poll: float = 10.0, limit: float = 600.0) -> str:
        """A new revision of the service (its template's `live-night` label set to `night`, which Terraform ignores);
        returns the revision's name once it is ready."""
        service = await self.service(name)
        before = service.get("latestReadyRevision", "")
        template = service["template"]
        template["labels"] = {**(template.get("labels") or {}), "live-night": night}
        body = {"template": template}
        response = await self.http.patch(
            f"{RUN_API}/{name}", params={"updateMask": "template"}, json=body, headers=await self._headers()
        )
        _check(response, "service update")
        waited = 0.0
        while waited < limit:
            await asyncio.sleep(poll)
            waited += poll
            now = await self.service(name)
            ready = now.get("latestReadyRevision", "")
            if ready and ready != before and now.get("latestCreatedRevision") == ready:
                return ready.rsplit("/", 1)[-1]
        raise Failed(f"{name}: no new ready revision after {limit:.0f} s")


class Bucket:
    def __init__(self, http: httpx.AsyncClient, name: str, token: Token) -> None:
        self.http, self.name, self.token = http, name, token

    async def read(self, path: str) -> dict[str, Any] | None:
        response = await self.http.get(
            f"{STORAGE}/storage/v1/b/{self.name}/o/{_quote(path)}",
            params={"alt": "media"},
            headers={"Authorization": f"Bearer {await self.token()}"},
        )
        if response.status_code == 404:
            return None
        return _check(response, "bucket read").json()

    async def create(self, path: str, text: str) -> None:
        """Writes a new object; never replaces one (ifGenerationMatch=0)."""
        response = await self.http.post(
            f"{STORAGE}/upload/storage/v1/b/{self.name}/o",
            params={"uploadType": "media", "name": path, "ifGenerationMatch": "0"},
            content=text.encode(),
            headers={"Authorization": f"Bearer {await self.token()}", "Content-Type": "application/json"},
        )
        _check(response, "bucket write")


def _quote(path: str) -> str:
    from urllib.parse import quote

    return quote(path, safe="")
