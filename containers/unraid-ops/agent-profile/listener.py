#!/usr/bin/env python3
"""Claude-Ops listener: turns Uptime Kuma DOWN webhooks and a daily schedule into headless Claude runs.

Standard library only. Config comes from /opt/claude-ops/ops.env (read-only mount).

  POST /kuma     Uptime Kuma webhook (header Authorization: Bearer <LISTENER_SECRET>)
  POST /sweep    run the daily sweep now (same auth)
  GET  /healthz
"""
from __future__ import annotations

import datetime as dt
import hmac
import json
import logging
import os
import re
import subprocess
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PROFILE = Path(os.environ.get("CLAUDE_OPS_PROFILE", "/opt/claude-ops"))
ALLOWED_TOOLS = ",".join([
    "mcp__unraid-ops", "mcp__uptime-kuma__getMonitor", "mcp__uptime-kuma__listHeartbeats",
    "mcp__uptime-kuma__getMonitorSummary", "mcp__uptime-kuma__listMonitors",
    # Scoped reads only (Read rules also govern Grep/Glob): the knowledge base and the agent's work dir.
    "Read(//opt/claude-kb/**)", "Read(//home/claude/ops/**)",
])
DISALLOWED_TOOLS = "Bash,Write,Edit,NotebookEdit,WebFetch,WebSearch"

log = logging.getLogger("claude-ops-listener")

PLACEHOLDER = re.compile(r"\{(\w+)\}")
UNSAFE_CHARS = re.compile(r"[\x00-\x1f\x7f\u2028\u2029`<>]")


def clean(value, limit: int = 300) -> str:
    """Webhook text is untrusted (a monitor's message can echo the monitored service): one line, no
    backticks, angle brackets (can't forge the untrusted-data delimiter), control/format chars, bounded."""
    raw = "".join(" " if unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp") else ch for ch in str(value or ""))
    text = " ".join(UNSAFE_CHARS.sub(" ", raw).split())
    return text if len(text) <= limit else text[:limit] + "…"


def load_env(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    try:
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return env


class Config:
    def __init__(self, env: dict[str, str]):
        self.port = int(env.get("LISTENER_PORT", "9394"))
        self.secret = env.get("LISTENER_SECRET", "")
        self.ops_url = env.get("UNRAID_OPS_URL", "http://unraid-ops:9393").rstrip("/")
        self.ingest_token = env.get("INGEST_TOKEN", "")
        self.oauth_token = env.get("CLAUDE_CODE_OAUTH_TOKEN", "")
        self.sweep_time = env.get("SWEEP_TIME", "07:00")
        self.down_grace = int(env.get("DOWN_GRACE_SECONDS", "300"))
        self.dedupe = int(env.get("DEDUPE_SECONDS", "1800"))
        self.max_concurrent = int(env.get("MAX_CONCURRENT_RUNS", "2"))
        self.run_timeout = int(env.get("RUN_TIMEOUT_SECONDS", "900"))
        self.max_turns = int(env.get("MAX_TURNS", "30"))
        self.workdir = Path(env.get("WORKDIR", str(Path.home() / "ops")))
        self.claude = env.get("CLAUDE_BIN", "claude")


class Listener:
    def __init__(self, cfg: Config, runner=None, clock=time.time):
        self.cfg = cfg
        self.clock = clock
        self.runner = runner or self._run_claude
        self.sem = threading.Semaphore(cfg.max_concurrent)
        self.lock = threading.Lock()
        self.pending: dict[str, float] = {}     # monitor key -> DOWN time awaiting grace period
        self.last_up: dict[str, float] = {}
        self.last_run: dict[str, float] = {}

    # -- reporting ---------------------------------------------------------------------------------

    def ingest(self, event: str, session_id: str | None = None, summary: str | None = None, **data) -> None:
        if not self.cfg.ingest_token:
            return
        body = json.dumps({"event": event, "session_id": session_id, "summary": summary, **data}).encode()
        req = urllib.request.Request(f"{self.cfg.ops_url}/api/ingest", data=body, method="POST", headers={
            "Authorization": f"Bearer {self.cfg.ingest_token}", "Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=5).close()
        except Exception as exc:  # reporting must never break the listener
            log.warning("ingest failed: %s", exc)

    # -- running claude ------------------------------------------------------------------------------

    def _run_claude(self, prompt: str, session_id: str) -> dict:
        env = dict(os.environ)
        if self.cfg.oauth_token:  # only for headless runs; Remote Control uses the interactive login
            env["CLAUDE_CODE_OAUTH_TOKEN"] = self.cfg.oauth_token
        env.pop("ANTHROPIC_API_KEY", None)
        cmd = [self.cfg.claude, "-p", prompt, "--output-format", "json", "--session-id", session_id,
               "--max-turns", str(self.cfg.max_turns), "--allowedTools", ALLOWED_TOOLS,
               "--disallowedTools", DISALLOWED_TOOLS]
        self.cfg.workdir.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(cmd, cwd=self.cfg.workdir, env=env, capture_output=True, text=True,
                              timeout=self.cfg.run_timeout)
        try:
            out = json.loads(proc.stdout)
        except ValueError:
            out = {"result": proc.stdout[-2000:], "is_error": True}
        if proc.returncode != 0:
            out.setdefault("is_error", True)
            out["stderr"] = proc.stderr[-2000:]
        return out

    def run(self, trigger: str, prompt: str) -> None:
        session_id = str(uuid.uuid4())
        with self.sem:
            self.ingest("run_started", session_id, trigger)
            t0 = self.clock()
            try:
                out = self.runner(prompt, session_id)
            except subprocess.TimeoutExpired:
                out = {"is_error": True, "result": f"timed out after {self.cfg.run_timeout}s"}
            except Exception as exc:  # noqa: BLE001
                out = {"is_error": True, "result": f"listener error: {exc}"}
            self.ingest("run_finished", session_id, str(out.get("result", ""))[:1000],
                        trigger=trigger, is_error=bool(out.get("is_error")),
                        duration_s=round(self.clock() - t0, 1), num_turns=out.get("num_turns"),
                        cost_usd=out.get("total_cost_usd"))
            log.info("%s finished (error=%s)", trigger, out.get("is_error"))

    def spawn(self, trigger: str, prompt: str) -> None:
        threading.Thread(target=self.run, args=(trigger, prompt), daemon=True).start()

    # -- prompts ------------------------------------------------------------------------------------

    @staticmethod
    def prompt(name: str, **values) -> str:
        """Single-pass substitution: substituted values are never re-scanned for placeholders."""
        text = (PROFILE / "prompts" / f"{name}.md").read_text()
        return PLACEHOLDER.sub(lambda m: clean(values[m.group(1)]) if m.group(1) in values else m.group(0), text)

    # -- Uptime Kuma --------------------------------------------------------------------------------

    def handle_kuma(self, payload: dict) -> str:
        hb, monitor = payload.get("heartbeat"), payload.get("monitor")
        if not hb or not monitor:
            self.ingest("kuma_test", None, str(payload.get("msg", ""))[:200])
            return "test received"
        key = str(monitor.get("id") or monitor.get("name"))
        name = monitor.get("name", key)
        now = self.clock()
        if hb.get("status") == 1:
            with self.lock:
                self.last_up[key] = now
            return "up noted"
        if hb.get("status") != 0:
            return "ignored (not DOWN)"
        with self.lock:
            if key in self.pending:
                return "already pending"
            self.pending[key] = now
        details = {"monitor": name, "msg": hb.get("msg") or payload.get("msg", ""),
                   "time": hb.get("localDateTime") or hb.get("time") or dt.datetime.now().isoformat(timespec="seconds"),
                   "url": monitor.get("url") or monitor.get("hostname") or "", "type": monitor.get("type", "")}
        threading.Timer(self.cfg.down_grace, self.after_grace, args=(key, now, details)).start()
        return f"down noted; investigating in {self.cfg.down_grace}s unless it recovers"

    def after_grace(self, key: str, down_at: float, details: dict) -> None:
        with self.lock:
            self.pending.pop(key, None)
            if self.last_up.get(key, 0) > down_at:
                decision = "recovered"
            elif self.clock() - self.last_run.get(key, 0) < self.cfg.dedupe:
                decision = "deduped"
            else:
                decision = "run"
                self.last_run[key] = self.clock()
        if decision != "run":
            self.ingest("incident_skipped", None, f"{details['monitor']}: {decision}")
            return
        self.spawn(f"kuma: {details['monitor']} DOWN", self.prompt("incident", **details))

    # -- daily sweep --------------------------------------------------------------------------------

    def next_sweep(self, now: dt.datetime) -> dt.datetime:
        hh, mm = (int(x) for x in self.cfg.sweep_time.split(":"))
        target = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        return target if target > now else target + dt.timedelta(days=1)

    def sweep_loop(self) -> None:
        while True:
            wait = (self.next_sweep(dt.datetime.now()) - dt.datetime.now()).total_seconds()
            time.sleep(max(wait, 1))
            self.spawn("daily sweep", self.prompt("sweep", date=dt.date.today().isoformat()))
            time.sleep(61)


def make_handler(listener: Listener):
    class Handler(BaseHTTPRequestHandler):
        def _auth(self) -> bool:
            secret = listener.cfg.secret
            if not secret:
                return False
            got = self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
            return bool(got) and hmac.compare_digest(got, secret)

        def _send(self, code: int, body: dict) -> None:
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path.startswith("/healthz"):
                self._send(200, {"ok": True})
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self):
            path = urllib.parse.urlsplit(self.path).path
            if not self._auth():
                self._send(401, {"error": "unauthorized"})
                return
            length = min(int(self.headers.get("Content-Length") or 0), 1_000_000)
            try:
                payload = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                self._send(400, {"error": "invalid json"})
                return
            if path == "/kuma":
                self._send(200, {"ok": True, "result": listener.handle_kuma(payload)})
            elif path == "/sweep":
                listener.spawn("manual sweep", listener.prompt("sweep", date=dt.date.today().isoformat()))
                self._send(202, {"ok": True, "result": "sweep started"})
            else:
                self._send(404, {"error": "not found"})

        def log_message(self, fmt, *args):
            # Never log query strings or headers.
            log.info("%s %s %s", self.address_string(), self.command, urllib.parse.urlsplit(self.path).path)

    return Handler


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = Config(load_env(PROFILE / "ops.env"))
    if not cfg.secret:
        log.error("LISTENER_SECRET is empty in ops.env; refusing all webhook calls")
    listener = Listener(cfg)
    threading.Thread(target=listener.sweep_loop, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", cfg.port), make_handler(listener))
    log.info("listening on :%s (next sweep %s, grace %ss)", cfg.port,
             listener.next_sweep(dt.datetime.now()).astimezone().strftime("%Y-%m-%d %H:%M %Z"), cfg.down_grace)
    server.serve_forever()


if __name__ == "__main__":
    main()
