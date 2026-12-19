# CLAUDE.md

## What this repo is

Monorepo for all of mover5's Unraid Docker containers. Each container lives in its own subdirectory under `containers/` and is independently built and published to GitHub Container Registry (ghcr.io).

## Repo structure

```
containers/<name>/           # Each container gets its own directory
  Dockerfile                 # Required — the container build
  VERSION                    # Required — contains major.minor (e.g. "1.0"), patch auto-calculated
  entrypoint.sh              # Optional
  config/                    # Optional — supporting config files
  unraid-template.xml        # Optional — Unraid Community Apps template
  icon.png                   # Optional — icon for Unraid template

.github/workflows/
  build-container.yml        # Reusable workflow — all containers call this
  build-<name>.yml           # Per-container workflow — triggers on changes to that container's dir
  build-all.yml              # Manual trigger to rebuild every container
  cleanup-images.yml         # Weekly cleanup of old GHCR image versions
  sync-templates.yml         # Auto-syncs unraid-template.xml to templates/ on push

templates/                   # Flat directory of Unraid XML templates (auto-generated, do not edit directly)

add-container.sh             # Scaffolding script to create a new container + workflow
```

## How builds work

- Each container has a per-container workflow (e.g. `build-claude-worker.yml`) that triggers on pushes to `main` that touch files under `containers/<name>/`.
- These all call the reusable `build-container.yml` workflow, which handles login, build, tag, and push to `ghcr.io/mover5/<name>`.
- PRs build but do not push (validation only).
- `build-all.yml` can be triggered manually from the Actions tab to rebuild everything.

## Versioning (SemVer)

Each container has a `VERSION` file with `major.minor`. The patch number is auto-calculated by counting commits that touched the container's directory since `VERSION` was last changed.

- To bump patch: just push changes (automatic).
- To bump minor: edit `VERSION` (e.g. `1.0` → `1.1`), patch resets to 0.
- To bump major: edit `VERSION` (e.g. `1.1` → `2.0`), patch resets to 0.

Images are tagged with: the semver, `latest` (on main), and the commit SHA.

## Adding a new container

Run `./add-container.sh <name>`. This creates:
- `containers/<name>/Dockerfile`
- `containers/<name>/VERSION` (set to `0.1`)
- `.github/workflows/build-<name>.yml`

Then edit the Dockerfile, commit, and push.

## GHCR storage management

A `cleanup-images.yml` workflow runs weekly (Sunday 3am UTC) and on manual trigger. It prunes old image versions to prevent storage from ballooning:
- Keeps 10 most recent untagged versions, deletes the rest.
- Keeps 20 most recent tagged versions total, deletes the rest.

Docker layer caching uses GitHub Actions Cache (`type=gha`), which is capped at 10GB per repo and self-manages via LRU eviction. No intermediate artifacts are used — images go straight to GHCR.

## Unraid template registration

This repo is added as a Template Repository in Unraid's Docker settings. Unraid scans the `templates/` directory for XML files. A `sync-templates.yml` workflow auto-copies each container's `unraid-template.xml` into `templates/<name>.xml` whenever a template changes on `main`. Do not edit files in `templates/` directly — edit the source in `containers/<name>/unraid-template.xml`.

## Important conventions

- Image names match the container directory name: `containers/foo/` → `ghcr.io/mover5/foo`.
- Every container must have a `Dockerfile` and a `VERSION` file.
- The `build-container.yml` reusable workflow requires `fetch-depth: 0` (full git history) to calculate the patch version.
- `unraid-template.xml` files should reference `ghcr.io/mover5/<name>` as the repository and point support/icon URLs to this repo (UnraidContainers), not individual repos.

## Containers

### claude-worker
Dev environment container with Claude Code, Node.js 22, .NET 9, Python 3, GitHub CLI, Azure CLI, and Playwright. Access via SSH on port 2222 + tmux. Originally migrated from the standalone `UnraidClaudeWorker` repo. Supports PUID/PGID remapping, persistent home/repos volumes, optional SSH password auth, and `DISABLE_SUDO=1` (used by the Claude-Ops agent).

### cleanrr
Python-based torrent lifecycle manager for Deluge with a Flask web dashboard (port 9494). Connects to the Deluge Web API, tracks torrents in an SQLite database, and auto-removes them after a configurable seed duration (default 14 days). Features torrent protection, manual removal, countdown timers, and configurable check intervals. Originally migrated from the standalone `Cleanrr` repo.

### database-backup
Python-based scheduled database backup tool with a Flask web dashboard (port 8008). Supports MySQL and Azure SQL as backup sources, with Azure Blob/File Share storage. Includes a scheduler that runs backups on cron schedules, state tracking, and a web UI for managing backup sources. Originally migrated from the standalone `UnraidDatabaseBackup` repo. Has a test suite under `tests/`.

### azurite-azure-storage
Local Azure Storage emulator powered by Azurite with a built-in web UI (sebagomez/azurestorageexplorer). Exposes Blob (10000), Queue (10001), and Table (10002) storage APIs plus a Storage Explorer web dashboard (8080) for browsing blobs, queues, tables, and file shares. Uses supervisord to run both Azurite (Node.js) and the explorer (.NET Blazor) in a single container. Data persists in `/data`.

### caddy-reverse-proxy
Caddy reverse proxy with the Cloudflare DNS plugin for automatic SSL certificate provisioning via DNS-01 challenges. Ideal for servers behind Tailscale or NAT where HTTP-01 challenges cannot reach the server. Routes subdomains to Docker containers with auto-managed SSL certificates. Bundles a Flask admin UI (port 9999) for adding/editing routes, viewing certificate status/expiry, previewing the rendered Caddyfile, and tailing logs — all live-reloaded without restarting the container. Caddy + Flask are run together via supervisord. The UI has a `MockBackend` for local iteration without Docker (`./start_debug_server.sh`); see `containers/caddy-reverse-proxy/web/README.md`. Exposes ports 80, 443, and 9999. Requires a Cloudflare API token with Zone:DNS:Edit permission.

### flight-tracker
Mobile-first flight log with a web dashboard (port 8080). A single container running an Express API that serves a built React/Vite SPA from `./public`. Tap to stamp in-flight event times (gate push / takeoff / land / gate arrive) — works offline and syncs when back online — log timestamped notes, and visualize derived metrics (taxi-out, taxi-in, air time, block time, departure/arrival delays). Persists to an **external** Postgres via `DATABASE_URL` (no bundled DB; the included `docker-compose.yml` spins up a throwaway Postgres for local testing only). Seeds an initial set of flights on first run if the DB is empty (`SEED_ON_EMPTY`). Multi-stage Dockerfile: stage 1 builds the frontend with `VITE_API_URL=/api` baked in, stage 2 installs server deps only. This directory is the canonical source — the standalone `Flight-Tracker` repo was retired and folded in here, so do all development directly under `containers/flight-tracker/`. The `passengers` column is `text[]` (a list of people per flight); `init()` runs an idempotent migration that splits older single-string values on startup.

### ip-directory
Names every IP seen on the network for the Grafana "LAN Traffic (sFlow)" dashboard. Scans the sFlow samples telegraf writes to InfluxDB, resolves one name per IP — your manual names (LAN devices by MAC, which follows the device across IP changes), Plex users from Tautulli, AdGuard Home clients, MAC vendor (Wireshark manuf), and MaxMind GeoLite2 owner + location for public IPs — and writes them back to InfluxDB as the `ip_labels` measurement for Grafana to join on. Flask + SQLite web UI on port 9595 (no login) with a searchable directory, an Inbox of automatically-named IPs ranked by traffic, per-IP detail pages with live traffic/peers/ports, MAC and rule editors, and source health. APScheduler refresh every 15 minutes; manual edits apply immediately. Has a pytest suite that fakes InfluxDB; see `containers/ip-directory/CLAUDE.md`.

### stitch-tracker
Mobile-first knitting row counter and pattern tracker (port 8080). A single container running an Express API that serves a built React/Vite PWA from `./public`, persisting to a **local SQLite** file at `DB_PATH` (default `/data/stitch.db`) via `better-sqlite3` — no external database. Projects have a description, notes, a yarn color palette, and a pattern of steps (rows + optional color + optional instruction); a paste importer parses notes-app text like `8 Purple` / `Row 5: k2, p2` into steps. The knitting view has a big "Row done" button, undo, and color-change alerts. A separate Stats page (`/p/:id/stats`, and `/stats` across projects) is computed client-side by `src/lib/stats.ts` from the project plus its `log` of row-counter changes (taps vs. `set` jumps); optional `stitches`, `rows_per_inch`, `target_length` fields feed stitch/length stats. Offline-first: the UI reads/writes localStorage and a sync engine PUTs whole project documents; client (`src/lib/merge.ts`) and server (`server/project.js`) both merge **per field, newest timestamp wins**, with tombstones for deletes; the `log` is not stamped and merges as a union keyed by `t` + device `by` — keep the two merge implementations in step. `npm test` runs the parser/pattern/merge tests and the server API tests. Multi-stage Dockerfile on `node:22-bookworm-slim` (frontend build, server deps with a native-addon toolchain, lean runtime).

### tailscale-ikev2-gateway
IKEv2 VPN gateway into the Tailscale tailnet for devices that can't run the Tailscale client (e.g. locked-down Windows machines using only the built-in VPN client). Runs strongSwan (IKEv2 + EAP-MSCHAPv2 username/password auth) and tailscaled in one Alpine container; VPN-client traffic destined for `100.64.0.0/10` is NATed out `tailscale0`, so clients reach tailnet nodes without subnet routing. Server cert comes from Let's Encrypt via Cloudflare DNS-01 (`CF_DNS_API_TOKEN`, acme.sh) so Windows needs no cert import; falls back to a self-signed CA persisted in `/data/pki`. Optional Cloudflare DDNS loop keeps `VPN_DOMAIN`'s A record on the current WAN IP. Needs `NET_ADMIN`, `/dev/net/tun`, `--sysctl net.ipv4.ip_forward=1`, and UDP 500/4500 forwarded on the router. Split tunneling is configured client-side (PowerShell `Add-VpnConnectionRoute 100.64.0.0/10`); see the container README for the full Windows setup.

### unraid-ops
MCP server, policy engine, audit log and dashboard (port 9393) that lets Claude agents manage the Unraid Docker containers. Reads go through the Unraid API (7.2+ built-in GraphQL) where it can, and otherwise through a GET-only `tecnativa/docker-socket-proxy` whose network namespace unraid-ops joins (the proxy owns lcarsnet/port 9393/alias `unraid-ops`; its Docker API listens on 127.0.0.1 only). Two MCP endpoints with bearer tokens (`/mcp/read` hides every action tool; `/mcp/operate`). Actions are tiered: routine (restart/start) run within budgets; stop/update/exec, protected containers and over-budget requests need approval via a Home Assistant actionable notification (nonce-bound, args frozen, expire after 15 min); forbidden targets are blocked. Every call goes to an append-only SQLite audit log (optional InfluxDB export). Phases are env-switched (`ENABLE_ACTIONS`, `ENABLE_UPDATES`, `ENABLE_EXEC`). The agent itself (**Claude-Ops**) is the claude-worker image with `DISABLE_SUDO=1` plus `containers/unraid-ops/agent-profile/` (read-only managed settings/MCP config, hooks that report to unraid-ops, an Uptime Kuma webhook + daily-sweep listener). Extra Unraid templates in `containers/unraid-ops/unraid-extras/`. See its `README.md` (deploy by phase) and `CLAUDE.md`.

### wine-tracker
A tiny wine cellar tracker with a web dashboard (port 8080). A single container running an Express API that also serves a self-contained static SPA (plain HTML/JS, no build step) from `./public`. Log bottles by name + year, record the date won, and mark bottles drunk (with a date) to move them from the **Cellar** view (in stock) into the **History** view. Includes search and a soft duplicate warning. Persists to a **local SQLite** file at `DB_PATH` (default `/data/wine.db`) via `better-sqlite3` — no external database; map `/data` to persistent storage to survive reboots/updates. Multi-stage Dockerfile on `node:22-bookworm-slim`: stage 1 installs deps (with python3/make/g++ so the `better-sqlite3` native addon compiles if no prebuild is available), stage 2 copies `node_modules` + app into a lean runtime. Schema (one `wines` table) is created on startup; a null `drank_date` means the bottle is still in the cellar.
