"""End-to-end: real HTTP server, real MCP client, fake Docker/Unraid/HA backends."""
import asyncio
import socket
import threading
import time

import httpx
import httpx2
import pytest
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from app.actions import Actions
from app.audit import Audit
from app.config import Settings
from app.db import Database
from app.policy import PolicyStore
from app.service import Ops
from app.templates_xml import TemplateIndex
from app.web import AppState, create_app
from tests.fakes import FakeApi, FakeHA, FakeProxy


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def server(tmp_path, monkeypatch, request):
    flags = getattr(request, "param", {"ENABLE_ACTIONS": "1"})
    monkeypatch.setenv("CONFIG_PATH", str(tmp_path))
    for k, v in flags.items():
        monkeypatch.setenv(k, v)
    settings = Settings()
    db = Database(settings.db_path)
    policies = PolicyStore(settings.policy_path, settings.tokens_path)
    tokens = {s: policies.add_token(f"t-{s}", s) for s in ("read", "operate", "ingest")}
    audit = Audit(db, settings)
    ops = Ops(settings, db, policies, TemplateIndex(tmp_path), FakeProxy(), FakeApi())
    ha = FakeHA()
    state = AppState(settings, db, policies, audit, ops, Actions(settings, db, policies, ops, audit, ha), ha)
    app = create_app(settings, state, start_background=False)
    port = free_port()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield {"url": f"http://127.0.0.1:{port}", "tokens": tokens, "db": db}
    srv.should_exit = True
    thread.join(5)


async def mcp_session(url, token):
    hc = httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"})
    return hc, Client(streamable_http_client(url, http_client=hc))


async def tools_for(url, token):
    hc, client = await mcp_session(url, token)
    async with hc, client as c:
        return sorted(t.name for t in (await c.list_tools()).tools)


async def test_read_token_sees_only_read_tools(server):
    read = await tools_for(server["url"] + "/mcp/read", server["tokens"]["read"])
    op = await tools_for(server["url"] + "/mcp/operate", server["tokens"]["operate"])
    assert "get_logs" in read and "restart_container" not in read and "get_approval" not in read
    assert {"restart_container", "stop_container", "notify_user", "get_logs"} <= set(op)
    assert "update_container" not in op and "exec_in_container" not in op   # phases 3/4 off


@pytest.mark.parametrize("server", [{"ENABLE_ACTIONS": "1", "ENABLE_UPDATES": "1", "ENABLE_EXEC": "1"}],
                         indirect=True)
async def test_phase_flags_add_tools(server):
    op = await tools_for(server["url"] + "/mcp/operate", server["tokens"]["operate"])
    assert {"update_container", "exec_in_container"} <= set(op)


@pytest.mark.parametrize("server", [{}], indirect=True)
async def test_phase1_only_has_no_actions(server):
    op = await tools_for(server["url"] + "/mcp/operate", server["tokens"]["operate"])
    assert not {"restart_container", "stop_container", "notify_user"} & set(op)


async def test_wrong_scope_and_bad_token_rejected_and_audited(server):
    async with httpx.AsyncClient() as hc:
        for path, tok in (("/mcp/operate", server["tokens"]["read"]), ("/mcp/read", "nope"),
                          ("/mcp/read", server["tokens"]["ingest"])):
            r = await hc.post(server["url"] + path, json={}, headers={"Authorization": f"Bearer {tok}"})
            assert r.status_code == 401
    blocked = server["db"].query("SELECT * FROM audit WHERE decision = 'blocked'")
    assert len(blocked) == 3


async def test_tool_calls_are_audited_with_client_name(server):
    hc, client = await mcp_session(server["url"] + "/mcp/read", server["tokens"]["read"])
    async with hc, client as c:
        r = await c.call_tool("get_logs", {"name": "deluge", "tail": 3})
        assert not r.is_error
        bad = await c.call_tool("get_logs", {"name": "nope-container"})
        assert bad.is_error
    rows = server["db"].query("SELECT client, tool, target, decision FROM audit ORDER BY id")
    assert rows == [{"client": "t-read", "tool": "get_logs", "target": "deluge", "decision": "auto"},
                    {"client": "t-read", "tool": "get_logs", "target": "nope-container", "decision": "error"}]


async def test_dashboard_pages_ingest_and_host_guard(server):
    async with httpx.AsyncClient() as hc:
        for path in ("/", "/containers/deluge", "/audit", "/approvals", "/events", "/agent", "/policy", "/healthz"):
            r = await hc.get(server["url"] + path)
            assert r.status_code == 200, path
        r = await hc.get(server["url"] + "/", headers={"Host": "evil.example.com"})
        assert r.status_code == 403
        r = await hc.post(server["url"] + "/api/ingest", headers={"Authorization": f"Bearer {server['tokens']['ingest']}"},
                          json={"hook_event_name": "PostToolUse", "session_id": "s1", "tool_name": "mcp__unraid-ops__get_logs",
                                "tool_input": {"name": "deluge"}})
        assert r.json() == {"ok": True}
        r = await hc.post(server["url"] + "/api/ingest", headers={"Authorization": f"Bearer {server['tokens']['read']}"},
                          json={})
        assert r.status_code == 401
        await hc.post(server["url"] + "/api/ingest", headers={"Authorization": f"Bearer {server['tokens']['ingest']}"},
                      json={"event": "kuma_test", "session_id": None, "summary": "Webhook <b>Testing</b>"})
        r = await hc.get(server["url"] + "/agent")
        assert "kuma_test" in r.text and "Webhook &lt;b&gt;Testing" in r.text
        r = await hc.get(server["url"] + "/agent/s1")
        assert "get_logs" in r.text


async def test_operate_restart_and_cli_approval(server):
    hc, client = await mcp_session(server["url"] + "/mcp/operate", server["tokens"]["operate"])
    async with hc, client as c:
        r = await c.call_tool("stop_container", {"name": "deluge", "reason": "test the approval path"})
        assert "pending_approval" in r.content[0].text
    async with httpx.AsyncClient() as h:
        pending = (await h.get(server["url"] + "/internal/approvals?status=pending")).json()
        res = await h.post(server["url"] + f"/internal/approvals/{pending[0]['id']}/approve")
        assert res.json()["status"] == "executed"


async def test_proxy_watchdog_exits_when_proxy_gone():
    from app.web import proxy_watchdog

    class P:
        def __init__(self, answers):
            self.answers = list(answers)

        async def ping(self):
            return self.answers.pop(0) if self.answers else False

    lost = []
    await asyncio.wait_for(proxy_watchdog(P([True, True]), 0.05, interval=0.01, on_lost=lambda: lost.append(1)), 2)
    assert lost == [1]
    # a proxy that keeps answering never triggers it
    p = P([True] * 1000)
    task = asyncio.create_task(proxy_watchdog(p, 0.05, interval=0.01, on_lost=lambda: lost.append(2)))
    await asyncio.sleep(0.2)
    task.cancel()
    assert lost == [1]
