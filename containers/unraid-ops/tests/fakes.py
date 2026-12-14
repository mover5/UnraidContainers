"""In-memory fakes for the Docker proxy, Unraid API and Home Assistant."""
from __future__ import annotations

from app.backends import NotFound


class FakeProxy:
    def __init__(self, names=("deluge", "gluetun", "Home-Assistant", "unraid-ops")):
        self.names = list(names)
        self.calls: list[tuple] = []
        self.fail: Exception | None = None

    async def list_containers(self):
        return [{"name": n, "id": n, "image": f"img/{n}", "state": "running", "status": "Up", "health": None,
                 "networks": ["lcarsnet"], "network_mode": "lcarsnet", "ports": [], "webui": ""} for n in self.names]

    async def inspect(self, name):
        if name not in self.names:
            raise NotFound(name)
        return {"Config": {"Image": f"img/{name}", "Env": ["PASSWORD=x", "TZ=UTC"]}, "HostConfig": {},
                "State": {"Status": "running", "Running": True}, "Mounts": []}

    async def logs(self, name, *, tail, since=None):
        return [f"{name} line {i}" for i in range(tail)]

    async def stats(self, name):
        return {"name": name, "cpu_percent": 1.0}

    async def info(self):
        return {"Containers": len(self.names)}

    async def events(self, since=None):
        if False:
            yield {}

    async def _act(self, op, name):
        if self.fail:
            raise self.fail
        self.calls.append((op, name))

    async def start(self, name):
        await self._act("start", name)

    async def stop(self, name):
        await self._act("stop", name)

    async def restart(self, name):
        await self._act("restart", name)

    async def exec(self, name, cmd):
        self.calls.append(("exec", name, cmd))
        return {"exit_code": 0, "output": "ok", "truncated": False}


class FakeApi(FakeProxy):
    can_operate = True

    async def update(self, name):
        self.calls.append(("update", name))
        return {}

    async def update_flags(self):
        return {"deluge": True, "gluetun": False}

    async def server_health(self):
        return {"array": {"ok": True, "data": {"array": {"state": "STARTED"}}}}


class FakeHA:
    configured = True
    connected = True

    def __init__(self):
        self.sent: list[tuple] = []
        self.cleared: list[str] = []

    async def notify(self, title, message, data=None):
        self.sent.append((title, message, data or {}))

    async def clear(self, tag):
        self.cleared.append(tag)
