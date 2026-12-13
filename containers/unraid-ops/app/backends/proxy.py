"""Docker Engine API through tecnativa/docker-socket-proxy.

The read proxy is GET-only (CONTAINERS/IMAGES/INFO/NETWORKS/EVENTS). Start/stop/restart work only
if that proxy also has ALLOW_START/ALLOW_STOP/ALLOW_RESTARTS (fallback when the Unraid API can't
act). Exec needs the separate phase-4 write proxy (POST=1 EXEC=1).
"""
from __future__ import annotations

import json
from collections.abc import AsyncIterator
from urllib.parse import quote

import httpx

from . import BackendError, NotFound


def demux(data: bytes) -> list[tuple[str, str]]:
    """Split Docker's multiplexed stdout/stderr stream (non-TTY containers) into (stream, text)."""
    if len(data) >= 8 and data[0] in (0, 1, 2) and data[1:4] == b"\0\0\0":
        frames, i = [], 0
        while i + 8 <= len(data):
            stream = data[i]
            size = int.from_bytes(data[i + 4:i + 8], "big")
            chunk = data[i + 8:i + 8 + size]
            i += 8 + size
            frames.append(("stderr" if stream == 2 else "stdout", chunk.decode("utf-8", "replace")))
        return frames
    return [("stdout", data.decode("utf-8", "replace"))]


def demux_lines(data: bytes) -> list[str]:
    lines: list[str] = []
    for stream, text in demux(data):
        prefix = "[stderr] " if stream == "stderr" else ""
        for line in text.splitlines():
            lines.append(prefix + line if prefix else line)
    return lines


def _cpu_percent(stats: dict) -> float | None:
    try:
        cpu = stats["cpu_stats"]
        pre = stats["precpu_stats"]
        cpu_delta = cpu["cpu_usage"]["total_usage"] - pre["cpu_usage"]["total_usage"]
        sys_delta = cpu["system_cpu_usage"] - pre["system_cpu_usage"]
        ncpu = cpu.get("online_cpus") or len(cpu["cpu_usage"].get("percpu_usage") or []) or 1
        if sys_delta > 0 and cpu_delta >= 0:
            return round(cpu_delta / sys_delta * ncpu * 100.0, 2)
    except (KeyError, TypeError):
        pass
    return None


def summarize_stats(name: str, stats: dict) -> dict:
    mem = stats.get("memory_stats") or {}
    usage = mem.get("usage")
    cache = (mem.get("stats") or {}).get("inactive_file") or (mem.get("stats") or {}).get("cache") or 0
    nets = stats.get("networks") or {}
    return {
        "name": name,
        "cpu_percent": _cpu_percent(stats),
        "mem_bytes": (usage - cache) if usage is not None else None,
        "mem_limit_bytes": mem.get("limit"),
        "net_rx_bytes": sum(n.get("rx_bytes", 0) for n in nets.values()),
        "net_tx_bytes": sum(n.get("tx_bytes", 0) for n in nets.values()),
        "pids": (stats.get("pids_stats") or {}).get("current"),
    }


def normalize_container(c: dict) -> dict:
    names = c.get("Names") or []
    name = names[0].lstrip("/") if names else c.get("Id", "")[:12]
    status = c.get("Status", "")
    health = None
    for h in ("unhealthy", "healthy", "health: starting"):
        if f"({h})" in status:
            health = "starting" if h == "health: starting" else h
            break
    labels = c.get("Labels") or {}
    ports = sorted({
        f"{p.get('PublicPort')}->{p.get('PrivatePort')}/{p.get('Type')}"
        for p in c.get("Ports") or [] if p.get("PublicPort")
    })
    return {
        "name": name,
        "id": c.get("Id", "")[:12],
        "image": c.get("Image", ""),
        "state": c.get("State", ""),
        "status": status,
        "health": health,
        "created": c.get("Created"),
        "networks": sorted((c.get("NetworkSettings") or {}).get("Networks", {}).keys()),
        "network_mode": (c.get("HostConfig") or {}).get("NetworkMode", ""),
        "ports": ports,
        "webui": labels.get("net.unraid.docker.webui", ""),
        "icon": labels.get("net.unraid.docker.icon", ""),
    }


class DockerProxy:
    def __init__(self, base_url: str, *, client: httpx.AsyncClient | None = None, timeout: float = 20.0):
        self.base_url = base_url.rstrip("/")
        self._client = client or httpx.AsyncClient(base_url=self.base_url, timeout=timeout)

    async def close(self) -> None:
        await self._client.aclose()

    async def _get(self, path: str, **params) -> httpx.Response:
        try:
            resp = await self._client.get(path, params=params or None)
        except httpx.HTTPError as exc:
            raise BackendError(f"docker proxy unreachable at {self.base_url}: {exc}") from exc
        return self._check(resp, path)

    async def _post(self, path: str, *, json_body: dict | None = None, timeout: float | None = None,
                    **params) -> httpx.Response:
        try:
            resp = await self._client.post(path, params=params or None, json=json_body,
                                           timeout=timeout if timeout is not None else httpx.USE_CLIENT_DEFAULT)
        except httpx.HTTPError as exc:
            raise BackendError(f"docker proxy unreachable at {self.base_url}: {exc}") from exc
        return self._check(resp, path)

    @staticmethod
    def _check(resp: httpx.Response, path: str) -> httpx.Response:
        if resp.status_code == 404:
            raise NotFound(path)
        if resp.status_code == 403:
            raise BackendError(f"docker proxy refused {path} (403): not allowed by its settings")
        if resp.status_code >= 400:
            raise BackendError(f"docker API {path} returned {resp.status_code}: {resp.text[:300]}")
        return resp

    @staticmethod
    def _c(name: str) -> str:
        return f"/containers/{quote(name, safe='')}"

    # -- reads ----------------------------------------------------------------------------------

    async def ping(self) -> bool:
        try:
            return (await self._client.get("/_ping")).status_code == 200
        except httpx.HTTPError:
            return False

    async def list_containers(self) -> list[dict]:
        resp = await self._get("/containers/json", all="true")
        return [normalize_container(c) for c in resp.json()]

    async def inspect(self, name: str) -> dict:
        return (await self._get(f"{self._c(name)}/json")).json()

    async def logs(self, name: str, *, tail: int, since: int | None = None) -> list[str]:
        params = {"stdout": "1", "stderr": "1", "timestamps": "1", "tail": str(tail)}
        if since:
            params["since"] = str(since)
        resp = await self._get(f"{self._c(name)}/logs", **params)
        return demux_lines(resp.content)

    async def stats(self, name: str) -> dict:
        resp = await self._get(f"{self._c(name)}/stats", stream="false")
        return summarize_stats(name, resp.json())

    async def info(self) -> dict:
        return (await self._get("/info")).json()

    async def events(self, since: int | None = None) -> AsyncIterator[dict]:
        params = {"filters": json.dumps({"type": ["container"]})}
        if since:
            params["since"] = str(since)
        try:
            async with self._client.stream("GET", "/events", params=params, timeout=None) as resp:
                self._check(resp, "/events")
                async for line in resp.aiter_lines():
                    if line.strip():
                        yield json.loads(line)
        except httpx.HTTPError as exc:
            raise BackendError(f"event stream failed: {exc}") from exc

    # -- actions (need ALLOW_* on the read proxy, or the write proxy) ---------------------------

    async def start(self, name: str) -> None:
        await self._post(f"{self._c(name)}/start", timeout=60)

    async def stop(self, name: str) -> None:
        await self._post(f"{self._c(name)}/stop", t="30", timeout=90)

    async def restart(self, name: str) -> None:
        await self._post(f"{self._c(name)}/restart", t="30", timeout=120)

    async def exec(self, name: str, cmd: str, *, timeout: float = 60, max_bytes: int = 100_000) -> dict:
        created = await self._post(f"{self._c(name)}/exec", json_body={
            "Cmd": ["sh", "-c", cmd], "AttachStdout": True, "AttachStderr": True, "Tty": False,
        })
        exec_id = created.json()["Id"]
        started = await self._post(f"/exec/{exec_id}/start", json_body={"Detach": False, "Tty": False},
                                   timeout=timeout)
        output = "\n".join(demux_lines(started.content))
        detail = (await self._get(f"/exec/{exec_id}/json")).json()
        truncated = len(output) > max_bytes
        return {"exit_code": detail.get("ExitCode"), "output": output[-max_bytes:], "truncated": truncated}
