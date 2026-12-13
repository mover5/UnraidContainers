import time

import pytest

from app.actions import Actions
from app.audit import Audit
from app.config import Settings
from app.db import Database
from app.policy import Client, PolicyStore
from app.service import Ops, OpsError
from app.templates_xml import TemplateIndex
from tests.fakes import FakeApi, FakeHA, FakeProxy

AGENT = Client("claude-ops", "operate")


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CONFIG_PATH", str(tmp_path))
    monkeypatch.setenv("ENABLE_ACTIONS", "1")
    monkeypatch.setenv("ENABLE_UPDATES", "1")
    monkeypatch.setenv("ENABLE_EXEC", "1")
    settings = Settings()
    db = Database(settings.db_path)
    policies = PolicyStore(settings.policy_path, settings.tokens_path)
    settings.policy_path.write_text(settings.policy_path.read_text().replace("protected: []",
                                                                             "protected: [Home-Assistant]"))
    api, ha, wp = FakeApi(), FakeHA(), FakeProxy()
    ops = Ops(settings, db, policies, TemplateIndex(tmp_path / "tpl"), FakeProxy(), api)
    actions = Actions(settings, db, policies, ops, Audit(db, settings), ha, write_proxy=wp)
    return {"db": db, "api": api, "ha": ha, "actions": actions, "wp": wp, "settings": settings}


def decisions(db):
    return [(r["tool"], r["target"], r["decision"]) for r in db.query("SELECT * FROM audit ORDER BY id")]


async def test_routine_restart_runs_then_budget_requires_approval(env):
    a = env["actions"]
    r1 = await a.request(AGENT, "restart_container", "deluge", "VPN unhealthy, restarting")
    assert r1["status"] == "done" and env["api"].calls == [("restart", "deluge")]
    r2 = await a.request(AGENT, "restart_container", "deluge", "still unhealthy, again")
    assert r2["status"] == "pending_approval" and "over budget" in r2["why"]
    assert env["api"].calls == [("restart", "deluge")]           # second one did NOT run
    assert len(env["ha"].sent) == 1                               # phone was asked
    assert decisions(env["db"]) == [("restart_container", "deluge", "auto"),
                                    ("restart_container", "deluge", "pending_approval")]


async def test_forbidden_and_protected_and_unknown(env):
    a = env["actions"]
    r = await a.request(AGENT, "restart_container", "unraid-ops", "trying to restart myself")
    assert r["status"] == "blocked"
    r = await a.request(AGENT, "restart_container", "home-assistant", "HA looks stuck")
    assert r["status"] == "pending_approval" and "protected" in r["why"]
    with pytest.raises(OpsError, match="Did you mean"):
        await a.request(AGENT, "restart_container", "delug", "typo test reason")
    with pytest.raises(OpsError, match="reason"):
        await a.request(AGENT, "restart_container", "deluge", "")
    assert env["api"].calls == []


async def test_stop_approval_via_ha_executes_exact_args(env):
    a, ha = env["actions"], env["ha"]
    r = await a.request(AGENT, "stop_container", "gluetun", "AUTH_FAILED loop, stopping log spam")
    approve = next(x["action"] for x in ha.sent[0][2]["actions"] if x["title"] == "Approve")
    # a press with the wrong nonce is ignored
    bad = approve.rsplit("_", 1)[0] + "_" + "0" * 32
    await a.handle_ha_action(bad, {"context": {"user_id": "u1"}})
    await a.drain()
    assert env["api"].calls == []
    await a.handle_ha_action(approve, {"context": {"user_id": "u1"}})
    await a.drain()
    assert env["api"].calls == [("stop", "gluetun")]
    got = a.get_approval(r["approval_id"])
    assert got["status"] == "executed" and got["decided_by"] == "ha:u1"
    assert f"unraidops-{r['approval_id']}" in ha.cleared
    # pressing again does nothing
    again = await a.decide(r["approval_id"], approve=True, by="x")
    assert again["status"] == "executed" and env["api"].calls == [("stop", "gluetun")]


async def test_deny_and_expiry_never_execute(env):
    a = env["actions"]
    r1 = await a.request(AGENT, "stop_container", "deluge", "testing denial path")
    assert (await a.decide(r1["approval_id"], approve=False, by="cli"))["status"] == "denied"
    r2 = await a.request(AGENT, "update_container", "deluge", "update available")
    env["db"].execute("UPDATE approvals SET expires = ? WHERE id = ?", (time.time() - 1, r2["approval_id"]))
    assert await a.expire_pending() == 1
    assert (await a.decide(r2["approval_id"], approve=True, by="cli"))["status"] == "expired"
    assert env["api"].calls == []
    assert [d for *_, d in decisions(env["db"])] == ["pending_approval", "denied", "pending_approval", "expired"]


async def test_update_and_exec_after_approval(env):
    a = env["actions"]
    r = await a.request(AGENT, "update_container", "deluge", "image update available")
    await a.decide(r["approval_id"], approve=True, by="cli")
    assert env["api"].calls == [("update", "deluge")]
    r = await a.request(AGENT, "exec_in_container", "gluetun", "check public IP", {"command": "wget -qO- ifconfig.io"})
    res = await a.decide(r["approval_id"], approve=True, by="cli")
    assert env["wp"].calls == [("exec", "gluetun", "wget -qO- ifconfig.io")]
    assert res["result"]["untrusted_content"] is True


async def test_audit_is_append_only(env):
    await env["actions"].request(AGENT, "restart_container", "deluge", "append-only check")
    with pytest.raises(Exception, match="append-only"):
        env["db"].execute("DELETE FROM audit")
    with pytest.raises(Exception, match="append-only"):
        env["db"].execute("UPDATE audit SET decision = 'x'")


async def test_notify_rate_limit(env):
    a = env["actions"]
    for _ in range(10):
        assert (await a.notify_user(AGENT, "t", "m"))["sent"] is True
    assert (await a.notify_user(AGENT, "t", "m"))["sent"] is False
