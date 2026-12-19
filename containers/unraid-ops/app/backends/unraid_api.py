"""Unraid API (GraphQL, built into Unraid 7.2+; Settings → Management Access → API).

Queries and mutations match upstream's api/generated-schema.graphql (checked 2026-12-18); introspection
is usually disabled on real servers, so `python -m app.probe` checks them with live calls instead. Anything the API can't do raises BackendError, and the caller falls back to the proxy.
"""
from __future__ import annotations

import httpx

from datetime import datetime, timezone

from . import BackendError, NotFound

CONTAINERS_QUERY = """
query { docker { containers(skipCache: true) {
  id names image state status autoStart webUiUrl templatePath isOrphaned
} } }
"""
UPDATES_QUERY = """
query { docker { containers(skipCache: false) { names isUpdateAvailable } } }
"""
LOGS_QUERY = """
query ($id: PrefixedID!, $tail: Int, $since: DateTime) {
  docker { logs(id: $id, tail: $tail, since: $since) { lines { timestamp message } } }
}
"""
HEALTH_QUERIES = {
    "array": """query { array { state
        parities { name status temp numErrors }
        disks { name status temp numErrors }
        caches { name status temp numErrors } } }""",
    "notifications": """query { notifications {
        overview { unread { info warning alert total } }
        list(filter: {type: UNREAD, offset: 0, limit: 20}) { title subject description importance timestamp } } }""",
    "info": """query { info { os { hostname release uptime } } }""",
}
# Mutation { docker: DockerMutations! } -> start/stop/restart/updateContainer(id: PrefixedID!): DockerContainer!
MUTATION = "mutation ($id: PrefixedID!) {{ docker {{ {op}(id: $id) {{ id state }} }} }}"


class UnraidApiError(BackendError):
    pass


class UnraidApiTimeout(UnraidApiError):
    """No answer in time (Unraid's nginx gives up after 60s). The server may still be doing the work."""


def _line_text(item) -> str:
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        ts = item.get("timestamp") or item.get("time") or ""
        msg = item.get("message") or item.get("line") or item.get("text") or ""
        return f"{ts} {msg}".strip() if ts else str(msg)
    return str(item)


class UnraidApi:
    def __init__(self, url: str, read_key: str, operate_key: str = "", *,
                 client: httpx.AsyncClient | None = None, timeout: float = 30.0):
        self.url = url
        self.read_key = read_key
        self.operate_key = operate_key
        self._client = client or httpx.AsyncClient(timeout=timeout)

    @property
    def can_operate(self) -> bool:
        return bool(self.operate_key)

    async def close(self) -> None:
        await self._client.aclose()

    async def gql(self, query: str, variables: dict | None = None, *, operate: bool = False,
                  timeout: float | None = None) -> dict:
        key = self.operate_key if operate else self.read_key
        if not key:
            raise UnraidApiError("no Unraid API key configured for this operation")
        try:
            resp = await self._client.post(
                self.url, json={"query": query, "variables": variables or {}},
                headers={"x-api-key": key, "content-type": "application/json"},
                timeout=timeout if timeout is not None else httpx.USE_CLIENT_DEFAULT,
            )
        except httpx.ReadTimeout as exc:
            raise UnraidApiTimeout("Unraid API didn't answer in time; the action may still be running") from exc
        except httpx.HTTPError as exc:
            raise UnraidApiError(f"Unraid API unreachable at {self.url}: {exc}") from exc
        if resp.status_code in (401, 403):
            raise UnraidApiError(f"Unraid API rejected the key ({resp.status_code})")
        if resp.status_code == 504:
            raise UnraidApiTimeout("Unraid's web server stopped waiting (504); the action may still be running")
        try:
            body = resp.json()
        except ValueError as exc:
            raise UnraidApiError(f"Unraid API returned non-JSON ({resp.status_code})") from exc
        if body.get("errors"):
            msgs = "; ".join(e.get("message", "?") for e in body["errors"])
            raise UnraidApiError(f"Unraid API error: {msgs}")
        if resp.status_code >= 400:
            raise UnraidApiError(f"Unraid API returned {resp.status_code}")
        return body.get("data") or {}

    # -- reads ----------------------------------------------------------------------------------

    async def list_containers(self) -> list[dict]:
        data = await self.gql(CONTAINERS_QUERY)
        out = []
        for c in data["docker"]["containers"]:
            names = c.get("names") or []
            status = c.get("status", "")
            health = next((("starting" if h == "health: starting" else h)
                           for h in ("unhealthy", "healthy", "health: starting") if f"({h})" in status), None)
            out.append({
                "name": names[0].lstrip("/") if names else c["id"],
                "health": health,
                "api_id": c["id"],
                "image": c.get("image", ""),
                "state": (c.get("state") or "").lower(),
                "status": c.get("status", ""),
                "auto_start": c.get("autoStart"),
                "webui": c.get("webUiUrl") or "",
                "template_path": c.get("templatePath") or "",
                "orphaned": c.get("isOrphaned"),
            })
        return out

    async def container_id(self, name: str) -> str:
        for c in await self.list_containers():
            if c["name"].lower() == name.lower():
                return c["api_id"]
        raise NotFound(name)

    async def update_flags(self) -> dict[str, bool]:
        data = await self.gql(UPDATES_QUERY)
        flags = {}
        for c in data["docker"]["containers"]:
            names = c.get("names") or []
            if names and c.get("isUpdateAvailable") is not None:
                flags[names[0].lstrip("/")] = bool(c["isUpdateAvailable"])
        return flags

    async def logs(self, name: str, *, tail: int, since: int | None = None) -> list[str]:
        cid = await self.container_id(name)
        since_iso = (datetime.fromtimestamp(since, tz=timezone.utc).isoformat().replace("+00:00", "Z")
                     if since is not None else None)
        data = await self.gql(LOGS_QUERY, {"id": cid, "tail": tail, "since": since_iso})
        lines = data["docker"]["logs"]["lines"]
        if isinstance(lines, str):
            return lines.splitlines()
        return [_line_text(item) for item in lines or []]

    async def server_health(self) -> dict:
        out = {}
        for section, query in HEALTH_QUERIES.items():
            try:
                out[section] = {"ok": True, "data": await self.gql(query)}
            except UnraidApiError as exc:
                out[section] = {"ok": False, "error": str(exc)}
        return out

    # -- actions (operate key: DOCKER:UPDATE_ANY, never DELETE_ANY) -----------------------------

    async def _mutate(self, op: str, name: str, *, timeout: float = 120) -> dict:
        cid = await self.container_id(name)
        return await self.gql(MUTATION.format(op=op), {"id": cid}, operate=True, timeout=timeout)

    async def start(self, name: str) -> None:
        await self._mutate("start", name)

    async def stop(self, name: str) -> None:
        await self._mutate("stop", name)

    async def restart(self, name: str) -> None:
        await self._mutate("restart", name)

    async def update(self, name: str) -> dict:
        return await self._mutate("updateContainer", name, timeout=900)
