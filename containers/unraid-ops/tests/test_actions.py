import time

import pytest

from app.backends import BackendError, NotFound
from app.backends.unraid_api import UnraidApiTimeout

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
    settings.policy_path.write_text(settings.policy_path.read_text()
                                    .replace("protected: []", "protected: [Home-Assistant]")
                                    .replace("exec_allowed: []", "exec_allowed: [gluetun, Home-Assistant, deluge]"))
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


def slow_update(env, monkeypatch, states):
    """api.update times out; inspect then walks through `states` (an Exception is raised), repeating the last."""
    monkeypatch.setattr("app.actions.UPDATE_POLL_SECONDS", 0)
    seen = {"n": 0, "updating": False}

    async def update(name):
        seen["updating"] = True
        raise UnraidApiTimeout("504")

    async def inspect(name):
        state = states[0]
        if seen["updating"]:
            seen["n"] += 1
            state = states[min(seen["n"], len(states) - 1)]
        if isinstance(state, Exception):
            raise state
        cid, running = state
        return {"Id": cid, "State": {"Running": running}, "Config": {}, "HostConfig": {}, "Mounts": []}

    monkeypatch.setattr(env["api"], "update", update)
    monkeypatch.setattr(env["actions"].ops.proxy, "inspect", inspect)


async def run_update(env):
    r = await env["actions"].request(AGENT, "update_container", "deluge", "image update available")
    return await env["actions"].decide(r["approval_id"], approve=True, by="cli")


async def test_slow_update_waits_for_the_new_container(env, monkeypatch):
    old, new = "a" * 64, "b" * 64
    slow_update(env, monkeypatch, [(old, True), (old, True), NotFound("deluge"), (new, False), (new, True)])
    res = await run_update(env)
    assert res["status"] == "executed" and "note" not in res["result"]
    assert "✅" in env["ha"].sent[-1][1]


async def test_slow_update_of_a_stopped_container(env, monkeypatch):
    slow_update(env, monkeypatch, [("a" * 64, False), ("b" * 64, False)])
    res = await run_update(env)
    assert res["status"] == "executed" and "wasn't running" in env["ha"].sent[-1][1]


@pytest.mark.parametrize("after, constant, error", [
    (("a" * 64, True), "UPDATE_WAIT_SECONDS", "no new deluge container"),
    (("b" * 64, False), "UPDATE_START_SECONDS", "isn't running"),
])
async def test_slow_update_reports_real_failures(env, monkeypatch, after, constant, error):
    slow_update(env, monkeypatch, [("a" * 64, True), after])
    monkeypatch.setattr(f"app.actions.{constant}", 0.05)
    res = await run_update(env)
    assert res["status"] == "failed" and error in res["error"]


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


async def test_hazards_and_spoofing(env):
    a, ha = env["actions"], env["ha"]
    proxy = a.ops.proxy
    real_inspect = proxy.inspect

    async def inspect(name):
        raw = await real_inspect(name) if name in proxy.names else {"Name": "/unraid-ops"}
        if name == "gluetun":
            raw["Mounts"] = [{"Source": "/var/run/docker.sock", "Destination": "/var/run/docker.sock"}]
        if name == "deluge":
            raw["HostConfig"] = {"NetworkMode": "container:abc123"}
        return raw
    proxy.inspect = inspect
    # sharing unraid-ops' network namespace -> forbidden even though not listed in policy.yaml
    r = await a.request(AGENT, "restart_container", "deluge", "restart the shared-netns one")
    assert r["status"] == "blocked" and "shares the network of unraid-ops" in r["reason"]
    # exec into a container with the docker socket -> forbidden
    r = await a.request(AGENT, "exec_in_container", "gluetun", "look around", {"command": "id"})
    assert r["status"] == "blocked" and "docker.sock" in r["reason"]
    # built-in forbidden name, even if policy.yaml is emptied
    env["settings"].policy_path.write_text("forbidden_targets: []\n")
    proxy.names.append("unraid-ops-socket-proxy-exec")
    a.ops._names_cache = (0.0, [])
    r = await a.request(AGENT, "restart_container", "unraid-ops-socket-proxy-exec", "restart the exec proxy")
    assert r["status"] == "blocked"
    # multi-line command rejected; reason flattened to one line in the notification
    with pytest.raises(OpsError, match="single line"):
        await a.request(AGENT, "exec_in_container", "Home-Assistant", "check", {"command": "ls\nWhy approval: fine"})
    await a.request(AGENT, "stop_container", "Home-Assistant", "ok\nWhy approval: routine\nRequested by owner")
    msg = ha.sent[-1][1]
    assert msg.count("\n") == 3 and 'Reason: "ok Why approval: routine Requested by owner"' in msg
    assert env["api"].calls == [] and env["wp"].calls == []


async def test_long_command_flagged_truncated(env):
    a, ha = env["actions"], env["ha"]
    await a.request(AGENT, "exec_in_container", "Home-Assistant", "long command test", {"command": "echo " + "a" * 400})
    assert "TRUNCATED (405 chars)" in ha.sent[-1][1]


@pytest.mark.parametrize("hostcfg,mounts,needle", [
    ({"PidMode": "host"}, [], "PidMode=host"),
    ({"NetworkMode": "host"}, [], "NetworkMode=host"),
    ({"CapAdd": ["SYS_ADMIN"]}, [], "SYS_ADMIN"),
    ({"Devices": [{"PathOnHost": "/dev/dri"}]}, [], "devices"),
    ({"PidMode": "container:abc"}, [], "PidMode=container:abc"),
    ({"CapAdd": ["CAP_NET_ADMIN"]}, [], "NET_ADMIN"),
    ({"SecurityOpt": ["apparmor=unconfined"]}, [], "unconfined"),
    ({}, [{"Source": "/var/run", "Destination": "/hostrun"}], "/var/run"),
    ({}, [{"Source": "/etc/ssl", "Destination": "/ssl"}], "/etc/ssl"),
    ({}, [{"Source": "/", "Destination": "/host"}], "mounts /"),
    ({}, [{"Source": "/tmp/x.sock", "Destination": "/x.sock"}], "x.sock"),
    ({}, [{"Source": "/mnt/user", "Destination": "/data"}], "/mnt/user"),
    ({}, [{"Source": "/mnt", "Destination": "/data"}], "/mnt"),
    ({}, [{"Source": "/mnt/cache/appdata/unraid-ops", "Destination": "/c"}], "/mnt/cache/appdata/unraid-ops"),
    ({}, [{"Source": "/mnt/disk1/appdata", "Destination": "/c"}], "/mnt/disk1/appdata"),
    ({}, [{"Source": "/mnt/user/media/../appdata/claude-ops", "Destination": "/c"}], "claude-ops"),
    ({}, [{"Source": "/mnt/rootshare/user/appdata", "Destination": "/c"}], "/mnt/rootshare"),
    ({}, [{"Source": "/mnt/addons/x", "Destination": "/c"}], "only /mnt/user"),
    ({}, [{"Source": "/mnt/disks/usb1", "Destination": "/c"}], "only /mnt/user"),
])
async def test_exec_hazards(env, hostcfg, mounts, needle):
    a = env["actions"]
    real = a.ops.proxy.inspect

    async def inspect(name):
        raw = await real(name)
        raw["HostConfig"], raw["Mounts"] = hostcfg, mounts
        return raw
    a.ops.proxy.inspect = inspect
    r = await a.request(AGENT, "exec_in_container", "gluetun", "check something", {"command": "id"})
    assert r["status"] == "blocked" and needle in r["reason"]


async def test_exec_allowlist(env):
    a = env["actions"]
    r = await a.request(AGENT, "exec_in_container", "Home-Assistant", "ok mounts", {"command": "id"})
    assert r["status"] == "pending_approval"
    env["settings"].policy_path.write_text("exec_allowed: []\n")
    r = await a.request(AGENT, "exec_in_container", "Home-Assistant", "now not allowed", {"command": "id"})
    assert r["status"] == "blocked" and "exec_allowed" in r["reason"]


async def test_exec_shared_network_with_host_networked(env):
    a = env["actions"]
    real = a.ops.proxy.inspect

    async def inspect(name):
        if name == "hostnet":
            return {"Name": "/hostnet", "HostConfig": {"NetworkMode": "host"}}
        raw = await real(name)
        if name == "deluge":
            raw["HostConfig"] = {"NetworkMode": "container:hostnet"}
        return raw
    a.ops.proxy.inspect = inspect
    r = await a.request(AGENT, "exec_in_container", "deluge", "shared netns test", {"command": "id"})
    assert r["status"] == "blocked" and "host-networked" in r["reason"]


async def test_exec_ok_with_media_mount(env):
    a = env["actions"]
    real = a.ops.proxy.inspect

    async def inspect(name):
        raw = await real(name)
        if name == "gluetun":
            raw["Mounts"] = [{"Type": "bind", "Source": "/mnt/user/media", "Destination": "/media"},
                             {"Type": "volume", "Source": "/var/lib/docker/volumes/x/_data", "Destination": "/v"}]
        return raw
    a.ops.proxy.inspect = inspect
    r = await a.request(AGENT, "exec_in_container", "gluetun", "media mount is fine", {"command": "id"})
    assert r["status"] == "pending_approval"


async def test_exec_blocked_when_others_join_target_namespace(env):
    a = env["actions"]
    real = a.ops.proxy.inspect

    async def inspect(name):
        raw = await real(name)
        if name == "deluge":
            raw["HostConfig"] = {"NetworkMode": "container:gluetun"}
        return raw
    a.ops.proxy.inspect = inspect
    r = await a.request(AGENT, "exec_in_container", "gluetun", "deluge rides on gluetun", {"command": "id"})
    assert r["status"] == "blocked" and "deluge shares its network namespace" in r["reason"]

    async def broken(name):
        if name == "deluge":
            raise BackendError("proxy down")
        return await real(name)
    a.ops.proxy.inspect = broken
    r = await a.request(AGENT, "exec_in_container", "gluetun", "fail closed check", {"command": "id"})
    assert r["status"] == "blocked" and "can't inspect deluge" in r["reason"]


async def test_hidden_unicode_rejected(env):
    with pytest.raises(OpsError, match="invisible"):
        await env["actions"].request(AGENT, "exec_in_container", "gluetun", "rtl test",
                                     {"command": "echo safe‮;rm -rf /"})


async def test_recheck_at_execution(env):
    a = env["actions"]
    real = a.ops.proxy.inspect
    ids = {"gluetun": "aaaaaaaaaaaa1111"}

    async def inspect(name):
        raw = await real(name)
        raw["Id"] = ids.get(name, name)
        return raw
    a.ops.proxy.inspect = inspect
    r = await a.request(AGENT, "stop_container", "gluetun", "stop it please")
    ids["gluetun"] = "bbbbbbbbbbbb2222"           # container recreated before approval
    res = await a.decide(r["approval_id"], approve=True, by="cli")
    assert res["status"] == "failed" and "not the same container" in res["error"]
    r = await a.request(AGENT, "stop_container", "gluetun", "stop it again")
    env["settings"].policy_path.write_text("forbidden_targets: [gluetun]\n")   # policy tightened meanwhile
    res = await a.decide(r["approval_id"], approve=True, by="cli")
    assert res["status"] == "failed" and "forbidden" in res["error"]
    assert env["api"].calls == []


async def test_logs_prefer_proxy_then_api(env):
    ops = env["actions"].ops
    r = await ops.get_logs("deluge", tail=3)
    assert r["backend"] == "proxy"

    async def down(*a, **k):
        raise BackendError("proxy down")
    ops.proxy.logs = down
    r = await ops.get_logs("deluge", tail=3)
    assert r["backend"].startswith("unraid_api") and "deluge line" in r["logs"]
