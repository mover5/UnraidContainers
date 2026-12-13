"""Audit log: every MCP call, approval decision and blocked request. SQLite first, InfluxDB optional."""
from __future__ import annotations

import logging
import time

import httpx

from .config import Settings
from .db import Database

log = logging.getLogger("unraid-ops.audit")


def _tag(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace(",", "\\,").replace("=", "\\=").replace(" ", "\\ ")


class Audit:
    def __init__(self, db: Database, settings: Settings, client: httpx.AsyncClient | None = None):
        self.db = db
        self.settings = settings
        self._client = client

    async def record(self, *, client: str, scope: str, tool: str, tier: str, decision: str,
                     target: str | None = None, args: dict | None = None, result=None, error: str | None = None,
                     duration_ms: int | None = None, backend: str | None = None, approval_id: str | None = None,
                     approver: str | None = None) -> int:
        ts = time.time()
        row_id = self.db.add_audit(
            ts=ts, client=client, scope=scope, tool=tool, tier=tier, decision=decision, target=target,
            args=args or {}, result=result, error=error, duration_ms=duration_ms, backend=backend,
            approval_id=approval_id, approver=approver,
        )
        if self.settings.influx_enabled:
            await self._influx(ts, client, tool, tier, decision, target, duration_ms, error)
        return row_id

    async def _influx(self, ts, client, tool, tier, decision, target, duration_ms, error) -> None:
        s = self.settings
        tags = f"client={_tag(client)},tool={_tag(tool)},tier={_tag(tier)},decision={_tag(decision)}"
        if target:
            tags += f",container={_tag(target)}"
        fields = f"count=1i,error={'true' if error else 'false'}"
        if duration_ms is not None:
            fields += f",duration_ms={int(duration_ms)}i"
        line = f"unraid_ops_audit,{tags} {fields} {int(ts)}"
        try:
            if self._client is None:
                self._client = httpx.AsyncClient(timeout=5)
            await self._client.post(
                f"{s.influx_url}/api/v2/write",
                params={"org": s.influx_org, "bucket": s.influx_bucket, "precision": "s"},
                headers={"Authorization": f"Token {s.influx_token}"}, content=line,
            )
        except httpx.HTTPError as exc:  # never let metrics break the audit path
            log.warning("influx write failed: %s", exc)
