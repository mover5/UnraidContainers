"""Home Assistant: send notifications (REST) and receive notification-action presses (WebSocket)."""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable

import httpx
import websockets

log = logging.getLogger("unraid-ops.ha")

ActionHandler = Callable[[str, dict], Awaitable[None]]


class HomeAssistant:
    def __init__(self, url: str, token: str, notify_service: str, client: httpx.AsyncClient | None = None):
        self.url = url.rstrip("/")
        self.token = token
        domain, _, service = notify_service.partition(".")
        self.notify_path = f"/api/services/{domain}/{service}"
        self._client = client or httpx.AsyncClient(timeout=15)
        self.connected = False

    @property
    def configured(self) -> bool:
        return bool(self.url and self.token)

    async def notify(self, title: str, message: str, data: dict | None = None) -> None:
        payload = {"title": title, "message": message}
        if data:
            payload["data"] = data
        resp = await self._client.post(
            f"{self.url}{self.notify_path}", json=payload, headers={"Authorization": f"Bearer {self.token}"},
        )
        resp.raise_for_status()

    async def clear(self, tag: str) -> None:
        try:
            await self.notify("", "clear_notification", {"tag": tag})
        except httpx.HTTPError as exc:
            log.warning("could not clear notification %s: %s", tag, exc)

    def _ws_url(self) -> str:
        base = self.url.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
        return f"{base}/api/websocket"

    async def listen(self, handler: ActionHandler) -> None:
        """Forever: subscribe to mobile_app_notification_action and pass each (action, event) on."""
        backoff = 2
        while True:
            try:
                async with websockets.connect(self._ws_url(), max_size=2**22) as ws:
                    first = json.loads(await ws.recv())
                    if first.get("type") != "auth_required":
                        raise RuntimeError(f"unexpected HA hello: {first}")
                    await ws.send(json.dumps({"type": "auth", "access_token": self.token}))
                    auth = json.loads(await ws.recv())
                    if auth.get("type") != "auth_ok":
                        raise RuntimeError(f"HA auth failed: {auth.get('message', auth)}")
                    await ws.send(json.dumps({"id": 1, "type": "subscribe_events",
                                              "event_type": "mobile_app_notification_action"}))
                    sub = json.loads(await ws.recv())
                    if not sub.get("success"):
                        raise RuntimeError(f"HA subscribe failed: {sub.get('error', sub)}")
                    self.connected = True
                    backoff = 2
                    log.info("listening for HA notification actions")
                    async for raw in ws:
                        msg = json.loads(raw)
                        if msg.get("type") != "event":
                            continue
                        event = msg.get("event") or {}
                        action = (event.get("data") or {}).get("action") or ""
                        if action.startswith("UNRAIDOPS_"):
                            try:
                                await handler(action, event)
                            except Exception:  # keep listening whatever one handler does
                                log.exception("approval handler failed for %s", action)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("HA websocket: %s (retrying in %ss)", exc, backoff)
            self.connected = False
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 120)
