# unraid-ops

MCP server that lets Claude agents read, and with approval manage, the Docker containers on Unraid.
Every call is audited. Risky actions need a tap on your phone (Home Assistant actionable notification).

Design: `Designs/unraid-ops/unraid-ops-design.md` (outside this repo).

```
Claude-Ops (agent) ──MCP /mcp/operate──┐        Claude-Code-Worker ──MCP /mcp/read──┐
                                       ▼                                             ▼
                        unraid-ops :9393  (policy · approvals · audit · dashboard)
                          │ Unraid API (GraphQL)          │ 127.0.0.1:2375 (shared netns)
                          ▼                               ▼
                   Unraid 7.2+ built-in API      unraid-ops-socket-proxy (GET-only) → docker.sock
```

**Network layout.** The proxy owns the network: it is on lcarsnet, publishes 9393 and has the alias `unraid-ops`.
unraid-ops runs with `Network: container:unraid-ops-socket-proxy`, so the Docker API on 127.0.0.1:2375 is
visible to unraid-ops and nothing else. Restarting or updating unraid-ops is safe. If the proxy restarts,
unraid-ops loses its network; it notices within `PROXY_WATCHDOG_SECONDS` (120) and exits, and
`--restart=unless-stopped` brings it back inside the proxy's new network. If the proxy is *recreated* (updated or
edited), its container ID changes and a restart isn't enough: unraid-ops has to be recreated too (edit it → Apply,
unless Unraid already rebuilt it).

| Piece | Where |
|---|---|
| `unraid-ops` | this container (`ghcr.io/mover5/unraid-ops`), template `unraid-template.xml` |
| `unraid-ops-socket-proxy` | `tecnativa/docker-socket-proxy`, template `unraid-extras/my-unraid-ops-socket-proxy.xml` |
| `unraid-ops-socket-proxy-exec` | phase 4 only, `unraid-extras/my-unraid-ops-socket-proxy-exec.xml` |
| `Claude-Ops` | the claude-worker image + `agent-profile/`, template `unraid-extras/my-Claude-Ops.xml` |

Phases are switched on independently, so each can be deployed and tested on its own:

| Phase | Switch | Adds |
|---|---|---|
| 1 Read | always on | read tools, audit log, dashboard, event watcher |
| 2 Act | `ENABLE_ACTIONS=1` + operate API key + HA | restart/start/stop, budgets, phone approvals, `notify_user` |
| 3 Proactive | `ENABLE_UPDATES=1`; Claude-Ops listener | `update_container`; Uptime Kuma incidents; daily sweep |
| 4 Exec | `ENABLE_EXEC=1` + exec proxy | `exec_in_container` (always approved) |

## Phase 0: check the Unraid API

1. Unraid → Settings → Management Access → API → create key **`unraid-ops-read`** with `DOCKER:READ_ANY`
   (+ read on ARRAY, DISK, INFO, NOTIFICATIONS for server health).
2. From any machine with this repo: `python -m app.probe --url http://192.168.1.30:8888/graphql --key <key>`
   (or from the running container: `docker exec unraid-ops python -m app.probe`).
3. ✓/✗ per capability. Anything ✗ falls back to the socket proxy automatically.

## Phase 1: read

1. Push to `main` so the image builds. Copy the extra templates into Unraid:
   `bash <repos>/UnraidContainers/containers/unraid-ops/agent-profile/install.sh --templates`
2. Docker tab → Add Container → **unraid-ops-socket-proxy** first. Network lcarsnet, port 9393, Extra Parameters
   `--network-alias=unraid-ops --restart=unless-stopped`. Pin the image to a release tag if you prefer. Apply.
3. Add Container → **unraid-ops** (template from the repo). Network Type *Container* → *unraid-ops-socket-proxy*
   (the template sets `container:unraid-ops-socket-proxy`), Extra Parameters `--restart=unless-stopped`, no
   port mappings (they live on the proxy). Set the read key. Leave the phase switches at 0. Apply.
4. Autostart order: the proxy, then unraid-ops.
5. Tokens:
   ```bash
   docker exec unraid-ops python -m app.tokens add claude-worker read
   ```
6. In Claude-Code-Worker:
   ```bash
   claude mcp add --transport http --scope user unraid-ops http://192.168.1.30:9393/mcp/read \
     --header "Authorization: Bearer <token>"
   ```
   From the Unraid terminal, prefix it with `docker exec -u claude Claude-Code-Worker` (the default user is root,
   whose config the sessions never read).

## Phase 2: actions with approval

1. Unraid API key **`unraid-ops-operate`**: `DOCKER:READ_ANY` + `DOCKER:UPDATE_ANY`. **No `DELETE_ANY`.**
2. Home Assistant: create an **administrator** user `unraid-ops` → long-lived token. (HA only lets admins subscribe
   to `mobile_app_notification_action`, which carries the Approve/Deny presses.)
3. unraid-ops template: `ENABLE_ACTIONS=1`, operate key, `HA_URL`, `HA_TOKEN`, `HA_NOTIFY_SERVICE`. Edit
   `/mnt/user/appdata/unraid-ops/policy.yaml` → `protected:` (exact container names). Apply.
4. Approvals arrive on the phone. Fallback/testing without HA:
   `docker exec unraid-ops python -m app.approvals list|approve <id>|deny <id>`

## Claude-Ops agent (needed from phase 2 onward, for interactive use)

1. Tokens: `docker exec unraid-ops python -m app.tokens add claude-ops operate` and
   `... add claude-ops-hooks ingest`.
2. `bash <repos>/UnraidContainers/containers/unraid-ops/agent-profile/install.sh` creates
   `/mnt/user/appdata/claude-ops/profile/ops.env`. Fill it in (tokens, Kuma JWT) and **run install.sh again**: it
   renders `managed-mcp.json` from it.
3. Add Container → **Claude-Ops** (template). Keep `DISABLE_SUDO=1`. Apply.
4. `docker exec -it -u claude -w /home/claude/ops Claude-Ops bash` (SSH on 2223 needs a key in
   `home/.ssh/authorized_keys` first) → `claude auth login` → `claude` (accept the folder trust prompt, check `/mcp`,
   exit) → `claude remote-control --name unraid-ops` (answer its prompt, then Ctrl+C) → restart the container.
   From then on it starts by itself (look at it with `docker exec -it -u claude Claude-Ops tmux -L ops attach`).

## Phase 3: proactive

1. `claude setup-token` (anywhere) → `CLAUDE_CODE_OAUTH_TOKEN` in ops.env. Set `LISTENER_SECRET`
   (`openssl rand -hex 24`). Re-run install.sh, restart Claude-Ops.
2. Uptime Kuma → Settings → Notifications → Webhook: URL `http://Claude-Ops:9394/kuma`, body
   `application/json`, additional headers `{"Authorization": "Bearer <LISTENER_SECRET>"}`. Attach it to monitors.
3. unraid-ops: `ENABLE_UPDATES=1` (uses the operate key).
4. Optional Grafana: `INFLUX_*` vars → measurement `unraid_ops_audit`.

## Phase 4: exec

Add Container → **unraid-ops-socket-proxy-exec** (Container: unraid-ops-socket-proxy). unraid-ops:
`DOCKER_WRITE_PROXY_URL=http://127.0.0.1:2376`, `ENABLE_EXEC=1`, and list the containers exec may target
in `policy.yaml` → `exec_allowed:` (empty = none). Every exec needs approval, and containers that could reach
the host (privileged, host or shared namespaces, risky capabilities, devices, sockets, system paths) are
refused even if listed. This proxy can
create/delete at the Docker layer, so keep it stopped if you're not using exec.

## Files in `/config` (unraid-ops appdata, never mount into an agent)

| File | |
|---|---|
| `policy.yaml` | forbidden/protected containers, logs_denied, exec_allowed, budgets. Re-read on change. |
| `tokens.yaml` | token names, scopes, SHA-256 hashes (`python -m app.tokens`) |
| `unraid-ops.db` | audit (append-only, enforced by triggers), events, approvals, agent activity |
