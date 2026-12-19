"""Policy engine for actions (phases 2-4): tiers, budgets, approvals through Home Assistant, executor.

Tiers:  routine -> runs now if within budget, else needs approval
        risky   -> always needs approval
        forbidden targets -> blocked
Approvals freeze the exact tool + args; approving runs exactly that, server-side.
"""
from __future__ import annotations

import asyncio
import json
import logging
import posixpath
import re
import secrets
import time
import unicodedata

from .audit import Audit
from .backends import BackendError, NotFound
from .backends.unraid_api import UnraidApiTimeout
from .config import Settings
from .db import Database, iso
from .ha import HomeAssistant
from .policy import Client, PolicyStore
from .service import Ops, OpsError

log = logging.getLogger("unraid-ops.actions")

TIERS = {
    "restart_container": "routine",
    "start_container": "routine",
    "stop_container": "risky",
    "update_container": "risky",
    "exec_in_container": "risky",
}
AUTO_TOOLS = ("restart_container", "start_container")
UPDATE_WAIT_SECONDS = 900   # after the API call times out: how long to watch for the recreated container
UPDATE_START_SECONDS = 60   # ...and how long the new one may take to start
UPDATE_POLL_SECONDS = 5
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f\u2028\u2029]")
HIDDEN_CATEGORIES = {"Cc", "Cf", "Zl", "Zp", "Co", "Cs", "Cn"}  # control, format (bidi/zero-width), separators
# Compared after normalize_host_path (so /mnt/cache/..., /mnt/disk1/... are covered via /mnt/user/...).
# Symlinks on the host can't be resolved from inside the container; exec_allowed is the primary control.
SENSITIVE_HOST_PATHS = ("/var", "/run", "/proc", "/sys", "/dev", "/boot", "/etc", "/root", "/usr", "/lib",
                        "/lib64", "/bin", "/sbin", "/opt", "/home", "/mnt/user/system",
                        "/mnt/user/appdata/unraid-ops", "/mnt/user/appdata/claude-ops",
                        "/mnt/user/appdata/claude-worker", "/mnt/user/appdata/unraid-ops-socket-proxy")
DANGEROUS_CAPS = {"ALL", "SYS_ADMIN", "SYS_MODULE", "SYS_PTRACE", "SYS_RAWIO", "DAC_READ_SEARCH", "DAC_OVERRIDE",
                  "NET_ADMIN", "BPF", "PERFMON", "SYS_CHROOT", "SETFCAP", "SYS_BOOT", "SYS_TIME", "MKNOD",
                  "SYSLOG", "MAC_ADMIN", "MAC_OVERRIDE", "LINUX_IMMUTABLE"}


def has_hidden_chars(text: str) -> bool:
    return any(unicodedata.category(ch) in HIDDEN_CATEGORIES for ch in text)


def strip_hidden(text: str) -> str:
    return "".join(" " if unicodedata.category(ch) in HIDDEN_CATEGORIES else ch for ch in text)


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root + "/")


def normalize_host_path(src: str) -> str:
    """Collapse `..`/`//` and map Unraid's other views of a share (/mnt/cache/X, /mnt/diskN/X, /mnt/user0/X,
    any pool /mnt/<pool>/X) onto /mnt/user/X. A pool root (/mnt/<pool>) becomes /mnt/user."""
    p = posixpath.normpath("/" + (src or "").lstrip("/"))
    parts = p.split("/")  # ['', 'mnt', pool, ...]
    if len(parts) >= 3 and parts[1] == "mnt" and parts[2] not in ("user", "remotes", "addons", "rootshare",
                                                                   "disks"):
        p = "/".join(["", "mnt", "user", *parts[3:]])
    return p.rstrip("/") or "/"


def exec_hazard(raw: dict) -> str | None:
    """Defense in depth behind exec_allowed: exec into this container could reach the host or other
    containers (privilege, shared namespaces, capabilities, devices, sockets, system paths)."""
    host = raw.get("HostConfig") or {}
    if host.get("Privileged"):
        return "it is privileged"
    for key in ("PidMode", "IpcMode", "UsernsMode", "UTSMode", "CgroupnsMode"):
        mode = host.get(key) or ""
        if mode == "host" or mode.startswith("container:"):
            return f"{key}={mode}"
    if (host.get("NetworkMode") or "") == "host":
        return "NetworkMode=host"
    caps = {c.upper().removeprefix("CAP_") for c in host.get("CapAdd") or []}
    if caps & DANGEROUS_CAPS:
        return f"it has {', '.join(sorted(caps & DANGEROUS_CAPS))}"
    for opt in host.get("SecurityOpt") or []:
        if "unconfined" in opt or "label=disable" in opt or "label:disable" in opt:
            return f"security option {opt}"
    if host.get("Devices") or host.get("DeviceRequests") or host.get("DeviceCgroupRules"):
        return "it has host devices passed through"
    for m in raw.get("Mounts") or []:
        if m.get("Type") == "volume":
            continue  # named Docker volumes live under /var/lib/docker but expose only themselves
        raw_src = m.get("Source") or ""
        src = normalize_host_path(raw_src)
        dst = m.get("Destination") or ""
        if src == "/" or ".sock" in src or ".sock" in dst or "docker" in src.rsplit("/", 1)[-1]:
            return f"it mounts {raw_src}"
        # The mount is, or is inside, a sensitive path -- or it's an ancestor that contains one (/mnt, /mnt/user).
        if any(_under(src, root) or _under(root, src) for root in SENSITIVE_HOST_PATHS):
            return f"it mounts the host path {raw_src}"
        # Under /mnt, allow only a share (/mnt/user/<share>[/...]) or a remote mount (/mnt/remotes/<name>[/...]).
        # Everything else -- /mnt/rootshare, /mnt/addons, /mnt/disks, unknown views -- is refused.
        parts = src.split("/")
        if len(parts) >= 2 and parts[1] == "mnt" and not (
                len(parts) >= 4 and parts[2] in ("user", "remotes") and parts[3]):
            return f"it mounts {raw_src} (only /mnt/user/<share> and /mnt/remotes/<name> are allowed)"
    return None
MAX_REASON = 300
MAX_SHOWN_COMMAND = 200
APPROVAL_CHANNEL = "Unraid Ops approvals"
REPORT_CHANNEL = "Unraid Ops reports"


class Actions:
    def __init__(self, settings: Settings, db: Database, policies: PolicyStore, ops: Ops, audit: Audit,
                 ha: HomeAssistant | None, write_proxy=None):
        self.settings = settings
        self.db = db
        self.policies = policies
        self.ops = ops
        self.audit = audit
        self.ha = ha
        self.write_proxy = write_proxy
        self._locks: dict[str, asyncio.Lock] = {}
        self._tasks: set[asyncio.Task] = set()

    # -- backends ---------------------------------------------------------------------------------

    def _lifecycle_backend(self):
        api = self.ops.api
        if api is not None and api.can_operate:
            return api, "unraid_api"
        if self.settings.actions_via_proxy:
            return self.ops.proxy, "proxy"
        return None, None

    def capabilities(self) -> dict:
        backend, name = self._lifecycle_backend()
        return {
            "actions_enabled": self.settings.enable_actions,
            "lifecycle_backend": name,
            "updates_enabled": self.settings.enable_updates and self.ops.api is not None and self.ops.api.can_operate,
            "exec_enabled": self.settings.enable_exec and self.write_proxy is not None,
            "approvals": "home_assistant" if self.ha and self.ha.configured else "cli_only",
        }

    async def _execute(self, tool: str, target: str, args: dict) -> tuple[dict, str]:
        if tool in ("restart_container", "start_container", "stop_container"):
            backend, name = self._lifecycle_backend()
            if backend is None:
                raise OpsError("no action backend: set UNRAID_API_OPERATE_KEY (or ACTIONS_VIA_PROXY=1)")
            op = tool.split("_")[0]
            await getattr(backend, op)(target)
            return {"ok": True, "action": op, "container": target}, name
        if tool == "update_container":
            api = self.ops.api
            if not (self.settings.enable_updates and api is not None and api.can_operate):
                raise OpsError("updates need ENABLE_UPDATES=1 and UNRAID_API_OPERATE_KEY")
            return await self._update(api, target), "unraid_api"
        if tool == "exec_in_container":
            if not (self.settings.enable_exec and self.write_proxy is not None):
                raise OpsError("exec needs ENABLE_EXEC=1 and DOCKER_WRITE_PROXY_URL")
            out = await self.write_proxy.exec(target, args["command"])
            out["untrusted_content"] = True
            return out, "write_proxy"
        raise OpsError(f"unknown action {tool}")

    async def _update(self, api, target: str) -> dict:
        """Update through the Unraid API. A slow image pull outlives nginx's 60s limit, so after a timeout
        watch for the recreated container instead of reporting a failure."""
        before = await self.ops.proxy.inspect(target)
        was_running = bool((before.get("State") or {}).get("Running"))
        try:
            await api.update(target)
        except UnraidApiTimeout as exc:
            if not before.get("Id"):
                raise
            log.info("update of %s: %s; watching for the new container", target, exc)
            await self._await_recreated(target, before["Id"], was_running)
        result = {"ok": True, "action": "update", "container": target}
        if not was_running:
            result["note"] = "it wasn't running before the update"
        return result

    async def _await_recreated(self, target: str, old_id: str, was_running: bool) -> None:
        deadline = time.monotonic() + UPDATE_WAIT_SECONDS
        recreated_at = None
        while time.monotonic() < deadline:
            await asyncio.sleep(UPDATE_POLL_SECONDS)
            try:
                raw = await self.ops.proxy.inspect(target)
            except BackendError:  # briefly gone while Unraid swaps the container
                continue
            if raw.get("Id") == old_id:
                continue
            if not was_running or (raw.get("State") or {}).get("Running"):
                return
            recreated_at = recreated_at or time.monotonic()
            if time.monotonic() - recreated_at > UPDATE_START_SECONDS:
                raise OpsError(f"{target} was updated, but the new container isn't running")
        raise OpsError(f"no new {target} container after {UPDATE_WAIT_SECONDS // 60} min; "
                       "the update may have failed, check Unraid's Docker tab")

    # -- tier evaluation --------------------------------------------------------------------------

    def evaluate(self, tool: str, target: str) -> tuple[str, str]:
        """-> (tier, why). tier: routine | risky | forbidden."""
        policy = self.policies.policy
        if policy.is_forbidden(target):
            return "forbidden", f"{target} is in forbidden_targets"
        tier = TIERS[tool]
        if tier == "risky":
            return "risky", f"{tool} always needs approval"
        if policy.is_protected(target):
            return "risky", f"{target} is protected"
        b = policy.budgets
        now = time.time()
        recent = self.db.count_audit(since=now - b.auto_restart_window_minutes * 60, tools=AUTO_TOOLS,
                                     decisions=("auto",), target=target)
        if recent >= b.auto_restart_per_container:
            return "risky", (f"over budget: {recent} automatic start/restart of {target} "
                             f"in the last {b.auto_restart_window_minutes} min")
        today = self.db.count_audit(since=now - 86400, tools=AUTO_TOOLS, decisions=("auto",))
        if today >= b.auto_actions_per_day:
            return "risky", f"over budget: {today} automatic actions in the last 24h"
        return "routine", "within budget"

    async def target_hazard(self, tool: str, target: str) -> tuple[str | None, str | None]:
        """Inspect-based checks that policy.yaml can't override. -> (reason to block or None, container id)."""
        try:
            raw = await self.ops.proxy.inspect(target)
        except BackendError as exc:
            # exec is the dangerous one: fail closed. Lifecycle actions rely on the name checks.
            return (f"can't verify the target ({exc}), so exec is blocked" if tool == "exec_in_container"
                    else None), None
        container_id = raw.get("Id")
        mode = (raw.get("HostConfig") or {}).get("NetworkMode") or ""
        if mode.startswith("container:"):
            ref = mode.split(":", 1)[1]
            try:
                owner = await self.ops.proxy.inspect(ref)
                owner_name = (owner.get("Name") or "").lstrip("/")
            except BackendError:
                owner_name = ref
            if self.policies.policy.is_forbidden(owner_name):
                return f"{target} shares the network of {owner_name}", container_id
        if tool == "exec_in_container":
            if not self.policies.policy.exec_permitted(target):
                return f"{target} is not in exec_allowed (policy.yaml)", container_id
            why = exec_hazard(raw)
            if not why and mode.startswith("container:"):
                # Shares another container's network: that container must not be host-networked.
                try:
                    owner = await self.ops.proxy.inspect(mode.split(":", 1)[1])
                    if ((owner.get("HostConfig") or {}).get("NetworkMode") or "") == "host":
                        why = "it shares the network of a host-networked container"
                except BackendError:
                    why = "it shares another container's network, which can't be inspected"
            if not why:
                why = await self._namespace_dependents(target, container_id)
            if why:
                return f"exec into {target} could reach the host: {why}", container_id
        return None, container_id

    async def _namespace_dependents(self, target: str, container_id: str | None) -> str | None:
        """Other containers joined to the target's network/PID/IPC namespace would be reachable from an exec
        in it. Block if any exist; fail closed if they can't all be checked."""
        refs = {target, f"/{target}"}
        if container_id:
            refs |= {container_id, container_id[:12]}
        try:
            others = [c["name"] for c in await self.ops.proxy.list_containers() if c["name"] != target]
        except BackendError as exc:
            return f"can't list containers to check shared namespaces ({exc})"
        for name in others:
            try:
                host = (await self.ops.proxy.inspect(name)).get("HostConfig") or {}
            except NotFound:
                continue
            except BackendError as exc:
                return f"can't inspect {name} to check shared namespaces ({exc})"
            for key in ("NetworkMode", "PidMode", "IpcMode"):
                mode = host.get(key) or ""
                if mode.startswith("container:") and mode.split(":", 1)[1] in refs:
                    return f"{name} shares its {key.removesuffix('Mode').lower()} namespace"
        return None

    # -- entry point from MCP ---------------------------------------------------------------------

    async def request(self, client: Client, tool: str, name: str, reason: str, extra: dict | None = None) -> dict:
        reason = " ".join(strip_hidden(CONTROL_CHARS.sub(" ", reason or "")).split())
        if len(reason) < 5:
            raise OpsError("a reason (at least a short sentence) is required for every action")
        if len(reason) > MAX_REASON:
            raise OpsError(f"reason is too long (max {MAX_REASON} characters)")
        command = (extra or {}).get("command")
        if command is not None and (has_hidden_chars(command) or not command.strip() or len(command) > 2000):
            raise OpsError("command must be a single line of 1-2000 characters without control, format or "
                           "invisible characters")
        target = await self.ops.resolve(name)
        args = {"name": target, "reason": reason, **(extra or {})}
        lock = self._locks.setdefault(target, asyncio.Lock())
        async with lock:  # serialize budget checks per container
            tier, why = self.evaluate(tool, target)
            if tier != "forbidden":
                hazard, container_id = await self.target_hazard(tool, target)
                if hazard:
                    tier, why = "forbidden", hazard
                elif container_id:
                    args["container_id"] = container_id[:12]
            if tier == "forbidden":
                await self.audit.record(client=client.name, scope=client.scope, tool=tool, tier="forbidden",
                                        decision="blocked", target=target, args=args, error=why)
                return {"status": "blocked", "reason": why}
            if tier == "routine":
                return await self._run_now(client, tool, target, args)
        return await self._create_approval(client, tool, target, args, why)

    async def _run_now(self, client: Client, tool: str, target: str, args: dict) -> dict:
        t0 = time.monotonic()
        try:
            result, backend = await self._execute(tool, target, args)
        except (BackendError, OpsError) as exc:
            await self.audit.record(client=client.name, scope=client.scope, tool=tool, tier="routine",
                                    decision="auto", target=target, args=args, error=str(exc),
                                    duration_ms=int((time.monotonic() - t0) * 1000))
            return {"status": "failed", "error": str(exc)}
        await self.audit.record(client=client.name, scope=client.scope, tool=tool, tier="routine", decision="auto",
                                target=target, args=args, result=result, backend=backend,
                                duration_ms=int((time.monotonic() - t0) * 1000))
        return {"status": "done", "result": result}

    # -- approvals --------------------------------------------------------------------------------

    async def _create_approval(self, client: Client, tool: str, target: str, args: dict, why: str) -> dict:
        approval_id = secrets.token_hex(4)
        nonce = secrets.token_hex(16)
        now = time.time()
        expires = now + self.settings.approval_ttl_seconds
        self.db.execute(
            "INSERT INTO approvals (id, nonce, created, expires, client, tool, target, args, reason, why_risky, status)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')",
            (approval_id, nonce, now, expires, client.name, tool, target, json.dumps(args), args["reason"], why),
        )
        await self.audit.record(client=client.name, scope=client.scope, tool=tool, tier="risky",
                                decision="pending_approval", target=target, args=args, approval_id=approval_id,
                                result={"why": why})
        notified = await self._send_approval_notification(approval_id, nonce, client.name, tool, target, args, why)
        return {
            "status": "pending_approval", "approval_id": approval_id, "expires_at": iso(expires), "why": why,
            "approval_channel": "home_assistant" if notified else "cli_only (HA not configured or unreachable)",
            "note": "The action runs server-side as soon as it is approved, even if you stop waiting. "
                    "Check with get_approval(approval_id).",
        }

    async def _send_approval_notification(self, approval_id, nonce, client_name, tool, target, args, why) -> bool:
        if not (self.ha and self.ha.configured):
            return False
        detail = ""
        if tool == "exec_in_container":
            cmd = args["command"]
            shown = cmd if len(cmd) <= MAX_SHOWN_COMMAND else cmd[:MAX_SHOWN_COMMAND] + "…"
            detail = f"\nCommand: {json.dumps(shown, ensure_ascii=True)}"
            if shown != cmd:
                detail += f"\n⚠ TRUNCATED ({len(cmd)} chars): open Details before approving"
        message = (f"{tool.replace('_', ' ')} '{target}'{detail}\n"
                   f"Reason: {json.dumps(args['reason'], ensure_ascii=False)}\n"
                   f"Why approval: {why}\nRequested by {client_name}.")
        data = {
            "tag": f"unraidops-{approval_id}", "channel": APPROVAL_CHANNEL, "importance": "high",
            "priority": "high", "ttl": 0, "sticky": "true", "timeout": self.settings.approval_ttl_seconds,
            "actions": [
                {"action": f"UNRAIDOPS_APPROVE_{approval_id}_{nonce}", "title": "Approve"},
                {"action": f"UNRAIDOPS_DENY_{approval_id}_{nonce}", "title": "Deny"},
                {"action": "URI", "title": "Details", "uri": f"{self.settings.public_url}/approvals/{approval_id}"},
            ],
        }
        try:
            await self.ha.notify(f"Unraid Ops: approve {tool.replace('_', ' ')}?", message, data)
            return True
        except Exception as exc:
            log.warning("approval notification failed: %s", exc)
            return False

    async def handle_ha_action(self, action: str, event: dict) -> None:
        """mobile_app_notification_action -> UNRAIDOPS_<APPROVE|DENY>_<id>_<nonce>."""
        parts = action.split("_")
        if len(parts) != 4 or parts[1] not in ("APPROVE", "DENY"):
            return
        ctx = event.get("context") or {}
        by = "ha:" + (ctx.get("user_id") or "unknown-user")
        # Run in its own task so a long action (an image update) doesn't block the next button press.
        task = asyncio.create_task(self.decide(parts[2], approve=parts[1] == "APPROVE", by=by, nonce=parts[3]))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        await asyncio.sleep(0)

    async def drain(self) -> None:
        """Wait for in-flight approval executions (tests, shutdown)."""
        while self._tasks:
            await asyncio.wait(list(self._tasks))
            await asyncio.sleep(0)  # let done-callbacks run; waiting on finished tasks doesn't yield

    async def decide(self, approval_id: str, *, approve: bool, by: str, nonce: str | None = None) -> dict:
        """Approve or deny. nonce is required from HA; the local CLI (root on the host anyway) skips it."""
        row = self.db.one("SELECT * FROM approvals WHERE id = ?", (approval_id,))
        if row is None:
            return {"status": "unknown", "error": f"no approval {approval_id}"}
        if nonce is not None and not secrets.compare_digest(nonce, row["nonce"]):
            log.warning("approval %s: nonce mismatch, ignored", approval_id)
            return {"status": "ignored", "error": "nonce mismatch"}
        now = time.time()
        new_status = "approved" if approve else "denied"
        cur = self.db.execute(
            "UPDATE approvals SET status = ?, decided_at = ?, decided_by = ? "
            "WHERE id = ? AND status = 'pending' AND expires > ?",
            (new_status, now, by, approval_id, now),
        )
        if cur.rowcount != 1:
            current = self.db.one("SELECT status FROM approvals WHERE id = ?", (approval_id,))["status"]
            return {"status": current, "error": f"approval is {current}, not pending"}
        args = json.loads(row["args"])
        client_name, tool, target = row["client"], row["tool"], row["target"]
        if self.ha and self.ha.configured:
            await self.ha.clear(f"unraidops-{approval_id}")
        if not approve:
            await self.audit.record(client=client_name, scope="operate", tool=tool, tier="risky", decision="denied",
                                    target=target, args=args, approval_id=approval_id, approver=by)
            return {"status": "denied"}
        t0 = time.monotonic()
        try:
            await self._recheck(tool, target, args)
            result, backend = await self._execute(tool, target, args)
            status, error = "executed", None
        except (BackendError, OpsError, KeyError) as exc:
            result, backend, status, error = None, None, "failed", str(exc)
        self.db.execute("UPDATE approvals SET status = ?, result = ?, error = ? WHERE id = ?",
                        (status, json.dumps(result, default=str) if result else None, error, approval_id))
        await self.audit.record(client=client_name, scope="operate", tool=tool, tier="risky", decision="approved",
                                target=target, args=args, approval_id=approval_id, approver=by, result=result,
                                error=error, backend=backend, duration_ms=int((time.monotonic() - t0) * 1000))
        if self.ha and self.ha.configured:
            icon = "✅" if status == "executed" else "❌"
            text = f"{icon} {tool.replace('_', ' ')} '{target}'" + (f": {error}" if error else "")
            if result and result.get("note"):
                text += f" ({result['note']})"
            try:
                await self.ha.notify("Unraid Ops", text, {"tag": f"unraidops-result-{approval_id}",
                                                          "channel": REPORT_CHANNEL})
            except Exception as exc:
                log.warning("result notification failed: %s", exc)
        return {"status": status, "result": result, "error": error}

    async def _recheck(self, tool: str, target: str, args: dict) -> None:
        """Just before running an approved action: same rules as at request time, same container."""
        if self.policies.policy.is_forbidden(target):
            raise OpsError(f"{target} became a forbidden target after the request")
        hazard, container_id = await self.target_hazard(tool, target)
        if hazard:
            raise OpsError(f"blocked at execution: {hazard}")
        expected = args.get("container_id")
        if expected and (not container_id or container_id[:12] != expected):
            raise OpsError(f"{target} is not the same container as when approval was requested "
                           f"({expected} -> {(container_id or 'unknown')[:12]}); request again")

    def get_approval(self, approval_id: str) -> dict:
        row = self.db.one("SELECT * FROM approvals WHERE id = ?", (approval_id,))
        if row is None:
            raise OpsError(f"no approval {approval_id}")
        return self._public(row)

    def list_approvals(self, status: str | None = None, limit: int = 50) -> list[dict]:
        sql, params = "SELECT * FROM approvals", []
        if status:
            sql += " WHERE status = ?"
            params.append(status)
        sql += " ORDER BY created DESC LIMIT ?"
        params.append(limit)
        return [self._public(r) for r in self.db.query(sql, tuple(params))]

    @staticmethod
    def _public(row: dict) -> dict:
        out = {k: v for k, v in row.items() if k != "nonce"}
        for k in ("created", "expires", "decided_at"):
            out[k] = iso(out[k]) if out.get(k) else None
        out["args"] = json.loads(out["args"])
        if out.get("result"):
            try:
                out["result"] = json.loads(out["result"])
            except ValueError:
                pass
        return out

    async def expire_pending(self) -> int:
        now = time.time()
        rows = self.db.query("SELECT * FROM approvals WHERE status = 'pending' AND expires <= ?", (now,))
        for row in rows:
            cur = self.db.execute("UPDATE approvals SET status = 'expired', decided_at = ? "
                                  "WHERE id = ? AND status = 'pending'", (now, row["id"]))
            if cur.rowcount == 1:
                await self.audit.record(client=row["client"], scope="operate", tool=row["tool"], tier="risky",
                                        decision="expired", target=row["target"], args=json.loads(row["args"]),
                                        approval_id=row["id"])
                if self.ha and self.ha.configured:
                    await self.ha.clear(f"unraidops-{row['id']}")
        return len(rows)

    async def expiry_loop(self) -> None:
        while True:
            try:
                await self.expire_pending()
            except Exception:
                log.exception("expiry loop")
            await asyncio.sleep(30)

    # -- notify_user --------------------------------------------------------------------------------

    async def notify_user(self, client: Client, title: str, message: str) -> dict:
        b = self.policies.policy.budgets
        sent = self.db.count_audit(since=time.time() - 3600, tools=("notify_user",), decisions=("auto",))
        args = {"title": title[:120], "message": message[:2000]}
        if sent >= b.notifications_per_hour:
            await self.audit.record(client=client.name, scope=client.scope, tool="notify_user", tier="routine",
                                    decision="blocked", args=args, error="rate limited")
            return {"sent": False, "reason": f"rate limited ({b.notifications_per_hour}/hour)"}
        if not (self.ha and self.ha.configured):
            await self.audit.record(client=client.name, scope=client.scope, tool="notify_user", tier="routine",
                                    decision="auto", args=args, result={"sent": False}, error="HA not configured")
            return {"sent": False, "reason": "Home Assistant not configured; the message is in the audit log"}
        try:
            await self.ha.notify(args["title"], args["message"],
                                 {"channel": REPORT_CHANNEL, "tag": "unraidops-report",
                                  "actions": [{"action": "URI", "title": "Dashboard", "uri": self.settings.public_url}]})
        except Exception as exc:
            await self.audit.record(client=client.name, scope=client.scope, tool="notify_user", tier="routine",
                                    decision="auto", args=args, error=str(exc))
            return {"sent": False, "reason": str(exc)}
        await self.audit.record(client=client.name, scope=client.scope, tool="notify_user", tier="routine",
                                decision="auto", args=args, result={"sent": True})
        return {"sent": True}
