# unraid-ops

MCP server + policy engine + audit log + dashboard for Unraid container management. The agent side
(Claude-Ops) lives in `agent-profile/`. Deployment, by phase: `README.md`. Design (outside this repo):
`Designs/unraid-ops/unraid-ops-design.md`.

## Development

```bash
cd containers/unraid-ops
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
python -m pytest -q          # fakes for Docker, Unraid API and HA; runs anywhere
CONFIG_PATH=./tmp-config DOCKER_PROXY_URL=http://127.0.0.1:1 python run.py   # dashboard on :9393
```

## Architecture

```
run.py → app/web.py            Starlette: dashboard, /mcp/read + /mcp/operate (McpAuth), /api/ingest, /internal/*
           ├ mcp_tools.py      one MCPServer per scope; read tools in both, action tools only in operate + phase flags
           ├ service.py        Ops: reads. proxy for list/inspect/stats/events/logs; Unraid API for update flags,
           │                   server health, names fallback (10-min backoff per capability). API logs are a
           │                   fallback only: upstream's resolver keeps stdout and drops stderr.
           ├ actions.py        tiers (routine/risky/forbidden), budgets from audit counts, approvals, executor
           ├ ha.py             notify (REST) + mobile_app_notification_action listener (WebSocket)
           ├ backends/         proxy.py (Docker Engine API, log demux, exec) · unraid_api.py (GraphQL)
           ├ policy.py         policy.yaml + tokens.yaml (sha256), re-read on mtime change
           ├ audit.py · db.py  SQLite (append-only audit via triggers) + optional InfluxDB line protocol
           ├ events.py         Docker /events → events table (no exec_* events: health checks spam them)
           ├ redact.py · templates_xml.py
           └ probe.py · tokens.py · approvals.py   CLIs (python -m app.<name>)
```

## Network layout

The socket proxy owns the network namespace (lcarsnet, port 9393, alias `unraid-ops`); unraid-ops runs with
`container:unraid-ops-socket-proxy`. The reverse (proxy inside unraid-ops) broke on every unraid-ops restart:
Docker never re-attaches a `container:` dependent. `web.proxy_watchdog` covers the remaining case (proxy restarts):
exit after `PROXY_WATCHDOG_SECONDS` without a ping, `--restart=unless-stopped` rejoins. A *recreated* proxy has a
new container ID, so unraid-ops must be recreated as well. Shutdown is capped (`timeout_graceful_shutdown`) because
MCP clients hold streams open.

## Unraid API notes (verified on LCARS 7.4, 2026-12-18)

- Schema source of truth: `unraid/api` → `api/generated-schema.graphql`. Introspection is disabled on the
  server, so the probe uses live calls (mutations against a nonexistent id).
- Mutations live under `mutation { docker { start|stop|restart|updateContainer(id) } }`.
- `docker.logs(id, since: DateTime, tail ≤ 2000) { lines { timestamp message } cursor }`, stdout only.

## Invariants (keep them)

- Policy is enforced in `actions.py`, never by prompt text. Forbidden targets: no action, whatever the tier.
- Approvals freeze `tool + args` at request time; `decide()` executes exactly the stored args. HA presses must
  carry the per-approval nonce. Only one transition out of `pending` (guarded `UPDATE ... WHERE status='pending'`).
- Built-in forbidden targets (`policy.BUILTIN_FORBIDDEN`) can't be removed via policy.yaml. `Actions.target_hazard`
  also blocks containers sharing a forbidden container's network namespace. Exec is allowlist-only
  (`policy.exec_allowed`, default empty); behind that, it blocks anything that could reach the host (`exec_hazard`: privileged, host namespaces, dangerous caps, devices, sockets, system paths; fails
  closed if the target can't be inspected). Mount sources are normalized (`normalize_host_path`: `..`, and
  /mnt/cache|diskN|user0|<pool>/X → /mnt/user/X) and blocked when at, inside or *above* a sensitive path; under /mnt only /mnt/user/<share> and
  /mnt/remotes/<name> are allowed (rootshare, addons, disks, unknown views are refused). Exec
  is also blocked when any other container joins the target's network/PID/IPC namespace (checks every
  container; fails closed). Host symlinks can't be resolved from here: exec_allowed is the primary control. `decide()` re-runs these checks and compares the container ID
  frozen at request time before executing.
- Text shown in approval notifications is one line per field: reasons are flattened, commands with control
  characters are rejected (Unicode Cc/Cf/Zl/Zp too, e.g. bidi overrides), commands are shown ASCII-escaped,
  long commands are flagged TRUNCATED.
- Listener: webhook auth by Authorization header only (no query-string secrets); webhook values go into prompts
  cleaned (no `<>`/backticks/control chars, so the delimiter can't be forged), truncated, single-pass,
  inside `<untrusted-webhook-data>`.
- Read tokens must not *see* action tools (separate MCPServer instance), not just be refused.
- The dashboard has no login: it never shows env vars, logs or exec output.
- Log/exec output is returned with `untrusted_content: true`.
- SQLite runs `synchronous=NORMAL` (WAL). FULL fsyncs each insert and is very slow on btrfs.
- `asyncio.wait`/`gather` on already-finished tasks may not yield; `Actions.drain` sleeps(0) for that reason.
