"""Stream Docker container events into SQLite (powers get_events, restart-loop detection, the dashboard)."""
from __future__ import annotations

import asyncio
import logging
import time

from .backends import BackendError
from .backends.proxy import DockerProxy
from .db import Database

log = logging.getLogger("unraid-ops.events")

# exec_* events are excluded on purpose: every health check produces them.
WATCH = {"start", "stop", "die", "kill", "oom", "restart", "pause", "unpause", "create", "destroy",
         "rename", "update", "health_status"}


def record_event(db: Database, ev: dict) -> bool:
    action = ev.get("Action") or ev.get("status") or ""
    base = action.split(":")[0].strip()
    if ev.get("Type", "container") != "container" or base not in WATCH:
        return False
    attrs = (ev.get("Actor") or {}).get("Attributes") or {}
    name = attrs.get("name") or (ev.get("id") or "")[:12]
    exit_code = attrs.get("exitCode")
    ts = ev.get("timeNano", 0) / 1e9 or float(ev.get("time") or time.time())
    keep = {k: v for k, v in attrs.items() if k in ("image", "exitCode", "signal")}
    db.add_event(ts, name, action.strip(), int(exit_code) if str(exit_code or "").isdigit() else None, keep)
    return True


async def watch_events(proxy: DockerProxy, db: Database, retention_days: int) -> None:
    backoff, last_prune = 2, 0.0
    while True:
        since = db.one("SELECT MAX(ts) AS t FROM events")["t"]
        try:
            async for ev in proxy.events(since=int(since) + 1 if since else None):
                record_event(db, ev)
                backoff = 2
                if time.time() - last_prune > 3600:
                    db.prune_events(time.time() - retention_days * 86400)
                    last_prune = time.time()
        except asyncio.CancelledError:
            raise
        except (BackendError, Exception) as exc:  # noqa: BLE001 - keep the watcher alive
            log.warning("event watcher: %s (retrying in %ss)", exc, backoff)
        await asyncio.sleep(backoff)
        backoff = min(backoff * 2, 60)
