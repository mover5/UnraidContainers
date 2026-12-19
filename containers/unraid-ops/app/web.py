"""ASGI app: dashboard, MCP endpoints, agent-event ingest, local approval CLI endpoint."""
from __future__ import annotations

import asyncio
import os
import signal
import threading
import ipaddress
import json
import logging
import time
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from .actions import Actions
from .audit import Audit
from .backends import BackendError
from .backends.proxy import DockerProxy
from .backends.unraid_api import UnraidApi
from .config import Settings
from .db import Database, dumps, iso
from .events import watch_events
from .ha import HomeAssistant
from .mcp_tools import ToolRunner, build_server
from .policy import PolicyStore
from .service import Ops, OpsError
from .templates_xml import TemplateIndex

log = logging.getLogger("unraid-ops.web")
HERE = Path(__file__).parent
TOKEN_FREE = ("/healthz", "/static")


@dataclass
class AppState:
    settings: Settings
    db: Database
    policies: PolicyStore
    audit: Audit
    ops: Ops
    actions: Actions
    ha: HomeAssistant | None


def build_state(settings: Settings) -> AppState:
    db = Database(settings.db_path)
    policies = PolicyStore(settings.policy_path, settings.tokens_path)
    audit = Audit(db, settings)
    proxy = DockerProxy(settings.docker_proxy_url)
    api = (UnraidApi(settings.unraid_api_url, settings.unraid_api_key, settings.unraid_api_operate_key)
           if settings.unraid_api_enabled else None)
    ops = Ops(settings, db, policies, TemplateIndex(settings.templates_dir), proxy, api)
    ha = HomeAssistant(settings.ha_url, settings.ha_token, settings.ha_notify_service) if settings.ha_enabled else None
    write_proxy = (DockerProxy(settings.docker_write_proxy_url, timeout=90)
                   if settings.enable_exec and settings.docker_write_proxy_url else None)
    actions = Actions(settings, db, policies, ops, audit, ha, write_proxy)
    return AppState(settings, db, policies, audit, ops, actions, ha)


# -- middleware -------------------------------------------------------------------------------------

class McpAuth:
    """Bearer-token check for one MCP mount; the token's scope must match the endpoint."""

    def __init__(self, app, scope_name: str, state: AppState):
        self.app, self.scope_name, self.state = app, scope_name, state

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope.get("headers") or [])
            token = headers.get(b"authorization", b"").decode().removeprefix("Bearer ").strip()
            client = self.state.policies.authenticate(token)
            if client is None or client.scope != self.scope_name:
                await self.state.audit.record(
                    client=client.name if client else "unknown", scope=client.scope if client else "-",
                    tool=f"mcp:{self.scope_name}", tier="auth", decision="blocked",
                    error="wrong scope" if client else "invalid token",
                    args={"from": (scope.get("client") or ["?"])[0]},
                )
                await JSONResponse({"error": "unauthorized"}, status_code=401)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def host_allowed(host: str, allowed: list[str]) -> bool:
    name = (urlsplit(f"//{host}").hostname or "").lower()
    if name in ("localhost", "unraid-ops") or name in allowed:
        return True
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return False


class DashboardGuard:
    """No login on the dashboard (it's read-only), so refuse DNS-rebinding hosts."""

    def __init__(self, app, settings: Settings):
        self.app, self.settings = app, settings

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"] in ("/mcp/read", "/mcp/operate"):
            # Accept the endpoint without a trailing slash instead of redirecting (some clients won't re-POST).
            scope = dict(scope, path=scope["path"] + "/", raw_path=(scope["path"] + "/").encode())
        if scope["type"] == "http" and not scope["path"].startswith(("/mcp", "/api/", "/internal/", "/healthz")):
            host = dict(scope.get("headers") or []).get(b"host", b"").decode()
            if not host_allowed(host, self.settings.allowed_hosts):
                await PlainTextResponse("Host not allowed - add it to ALLOWED_HOSTS", 403)(scope, receive, send)
                return
        await self.app(scope, receive, send)


# -- app ------------------------------------------------------------------------------------------

def _terminate(hard_after: float = 20) -> None:
    """Graceful stop, then a hard exit: with the network gone, open MCP streams never close by themselves."""
    timer = threading.Timer(hard_after, lambda: os._exit(3))
    timer.daemon = True
    timer.start()
    os.kill(os.getpid(), signal.SIGTERM)


async def proxy_watchdog(proxy, limit: float, *, interval: float | None = None, on_lost=None) -> None:
    """unraid-ops lives in the socket proxy's network namespace. If the proxy restarts, that namespace is gone
    and 127.0.0.1:2375 never answers again: exit so --restart=unless-stopped rejoins the current one."""
    interval = interval if interval is not None else min(15, max(1, limit / 8))
    last_ok = time.monotonic()
    while True:
        await asyncio.sleep(interval)
        if await proxy.ping():
            last_ok = time.monotonic()
        elif time.monotonic() - last_ok > limit:
            log.error("socket proxy unreachable for %ss: it probably restarted, so this container's network is "
                      "gone. Exiting so Docker restarts unraid-ops into the proxy's current network.", limit)
            (on_lost or _terminate)()
            return


def create_app(settings: Settings | None = None, state: AppState | None = None,
               start_background: bool = True) -> Starlette:
    settings = settings or Settings()
    state = state or build_state(settings)
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    templates.env.globals["iso"] = iso
    runner = ToolRunner(state.policies, state.audit)
    servers = {scope: build_server(scope, state.ops, state.actions, runner) for scope in ("read", "operate")}
    security = TransportSecuritySettings(enable_dns_rebinding_protection=False)  # bearer tokens instead
    mcp_apps = {
        scope: srv.streamable_http_app(streamable_http_path="/", stateless_http=True, json_response=True,
                                       transport_security=security, host="0.0.0.0")
        for scope, srv in servers.items()
    }

    @asynccontextmanager
    async def lifespan(app):
        async with AsyncExitStack() as stack:
            for srv in servers.values():
                await stack.enter_async_context(srv.session_manager.run())
            tasks = []
            if start_background:
                tasks.append(asyncio.create_task(watch_events(state.ops.proxy, state.db,
                                                              settings.event_retention_days)))
                if settings.proxy_watchdog_seconds > 0:
                    tasks.append(asyncio.create_task(proxy_watchdog(state.ops.proxy, settings.proxy_watchdog_seconds)))
                if settings.enable_actions:
                    tasks.append(asyncio.create_task(state.actions.expiry_loop()))
                    if state.ha is not None:
                        tasks.append(asyncio.create_task(state.ha.listen(state.actions.handle_ha_action)))
            log.info("unraid-ops ready: actions=%s updates=%s exec=%s unraid_api=%s ha=%s",
                     settings.enable_actions, settings.enable_updates, settings.enable_exec,
                     settings.unraid_api_enabled, settings.ha_enabled)
            try:
                yield
            finally:
                for t in tasks:
                    t.cancel()

    def page(request: Request, name: str, **ctx) -> Response:
        ctx.setdefault("caps", state.actions.capabilities())
        ctx.setdefault("ha_connected", bool(state.ha and state.ha.connected))
        return templates.TemplateResponse(request, name, ctx)

    async def healthz(request: Request):
        return PlainTextResponse("ok")

    async def overview(request: Request):
        error = None
        try:
            containers = await state.ops.list_containers()
        except BackendError as exc:
            containers, error = [], str(exc)
        pending = state.actions.list_approvals(status="pending", limit=20)
        events = state.ops.recent_events(since_ts=time.time() - 86400, limit=30)
        b = state.policies.policy.budgets
        used = state.db.count_audit(since=time.time() - 86400, tools=("restart_container", "start_container"),
                                    decisions=("auto",))
        return page(request, "overview.html", containers=containers, error=error, pending=pending, events=events,
                    budget={"used": used, "limit": b.auto_actions_per_day},
                    backends=state.ops.backend_status())

    async def container_detail(request: Request):
        name = request.path_params["name"]
        try:
            info = await state.ops.get_container(name)
        except (OpsError, BackendError) as exc:
            msg = str(exc)
            if "proxy unreachable" in msg:
                msg += (" — container details need the socket proxy. If unraid-ops-socket-proxy is running, "
                        "unraid-ops restarts itself within ~2 minutes to rejoin its network.")
            return page(request, "error.html", message=msg)
        info.pop("env", None)  # the dashboard has no login: no env, no logs
        audit = state.ops.list_audit(target=info["name"], limit=50, since="30d")
        return page(request, "container.html", c=info, audit=audit)

    async def audit_page(request: Request):
        q = request.query_params
        rows = state.ops.list_audit(limit=int(q.get("limit", 200)), client=q.get("client") or None,
                                    tool=q.get("tool") or None, target=q.get("target") or None,
                                    since=q.get("since") or "7d")
        if q.get("decision"):
            rows = [r for r in rows if r["decision"] == q["decision"]]
        return page(request, "audit.html", rows=rows, q=q)

    async def approvals_page(request: Request):
        return page(request, "approvals.html", rows=state.actions.list_approvals(limit=200))

    async def approval_detail(request: Request):
        try:
            a = state.actions.get_approval(request.path_params["id"])
        except OpsError as exc:
            return page(request, "error.html", message=str(exc))
        return page(request, "approval.html", a=a)

    async def events_page(request: Request):
        since = request.query_params.get("since", "24h")
        try:
            data = await state.ops.get_events(since=since, limit=500)
        except (OpsError, BackendError) as exc:
            return page(request, "error.html", message=str(exc))
        return page(request, "events.html", data=data, since=since)

    async def agent_runs(request: Request):
        rows = state.db.query(
            "SELECT session_id, client, MIN(ts) AS started, MAX(ts) AS last, COUNT(*) AS n, "
            "SUM(event = 'PostToolUse') AS tools, "
            "MAX(CASE WHEN event = 'run_started' THEN summary END) AS trigger_, "
            "MAX(CASE WHEN event = 'run_finished' THEN summary END) AS outcome "
            "FROM agent_events WHERE session_id IS NOT NULL GROUP BY session_id ORDER BY started DESC LIMIT 200")
        # Webhook tests and skipped outages never start a session, so they need their own list.
        listener = state.db.query(
            "SELECT ts, event, summary FROM agent_events WHERE session_id IS NULL ORDER BY ts DESC LIMIT 50")
        return page(request, "agent_runs.html", rows=rows, listener=listener)

    async def agent_run(request: Request):
        sid = request.path_params["sid"]
        rows = state.db.query("SELECT * FROM agent_events WHERE session_id = ? ORDER BY ts", (sid,))
        audit = state.db.query("SELECT * FROM audit WHERE ts BETWEEN ? AND ? ORDER BY ts",
                               (rows[0]["ts"] - 5, rows[-1]["ts"] + 5)) if rows else []
        return page(request, "agent_run.html", sid=sid, rows=rows, audit=audit)

    async def policy_page(request: Request):
        tokens = {n: e.get("scope") for n, e in state.policies.list_tokens().items()}
        return page(request, "policy.html", text=state.policies.raw_policy_text(), tokens=tokens,
                    backends=state.ops.backend_status())

    # -- APIs ---------------------------------------------------------------------------------------

    async def ingest(request: Request):
        """Claude-Ops hooks and listener post agent activity here (token scope: ingest or operate)."""
        token = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        client = state.policies.authenticate(token)
        if client is None or client.scope not in ("ingest", "operate"):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse({"error": "invalid json"}, status_code=400)
        items = body if isinstance(body, list) else [body]
        for item in items[:100]:
            if not isinstance(item, dict):
                continue
            event = str(item.get("hook_event_name") or item.get("event") or "unknown")[:64]
            tool = item.get("tool_name")
            summary = item.get("summary")
            if summary is None and event == "PostToolUse":
                summary = dumps(item.get("tool_input"))[:300]
            data = {k: v for k, v in item.items() if k not in ("transcript_path",)}
            state.db.execute(
                "INSERT INTO agent_events (ts, client, session_id, event, tool, summary, data) VALUES (?,?,?,?,?,?,?)",
                (time.time(), client.name, item.get("session_id"), event, tool,
                 str(summary)[:1000] if summary is not None else None, dumps(data)[:8000]),
            )
        return JSONResponse({"ok": True})

    async def internal_decide(request: Request):
        """`python -m app.approvals approve|deny <id>` via docker exec. Localhost only."""
        if (request.client.host if request.client else "") not in ("127.0.0.1", "::1"):
            return JSONResponse({"error": "localhost only"}, status_code=403)
        decision = request.path_params["decision"]
        if decision not in ("approve", "deny"):
            return JSONResponse({"error": "approve or deny"}, status_code=400)
        result = await state.actions.decide(request.path_params["id"], approve=decision == "approve", by="cli")
        return JSONResponse(result)

    async def internal_list(request: Request):
        if (request.client.host if request.client else "") not in ("127.0.0.1", "::1"):
            return JSONResponse({"error": "localhost only"}, status_code=403)
        return JSONResponse(state.actions.list_approvals(status=request.query_params.get("status") or None))

    routes = [
        Route("/healthz", healthz),
        Route("/", overview),
        Route("/containers/{name}", container_detail),
        Route("/audit", audit_page),
        Route("/approvals", approvals_page),
        Route("/approvals/{id}", approval_detail),
        Route("/events", events_page),
        Route("/agent", agent_runs),
        Route("/agent/{sid}", agent_run),
        Route("/policy", policy_page),
        Route("/api/ingest", ingest, methods=["POST"]),
        Route("/internal/approvals", internal_list),
        Route("/internal/approvals/{id}/{decision}", internal_decide, methods=["POST"]),
        Route("/mcp", lambda r: RedirectResponse("/policy")),
        Mount("/mcp/read", app=McpAuth(mcp_apps["read"], "read", state)),
        Mount("/mcp/operate", app=McpAuth(mcp_apps["operate"], "operate", state)),
        Mount("/static", app=StaticFiles(directory=str(HERE / "static")), name="static"),
    ]
    app = Starlette(routes=routes, lifespan=lifespan)
    app.state.ops_state = state
    app.add_middleware(DashboardGuard, settings=settings)
    return app
