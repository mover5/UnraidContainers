#!/bin/bash
# Install/refresh the Claude-Ops profile. Run on the UNRAID HOST as root, from a checkout of this repo:
#   bash /mnt/user/appdata/claude-worker/repos/UnraidContainers/containers/unraid-ops/agent-profile/install.sh [--templates]
# Re-run after pulling changes. Keeps an existing ops.env. --templates also copies the Unraid templates
# (unraid-ops socket proxies, Claude-Ops) into the Docker tab's "Add Container" list.
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"
DEST="${CLAUDE_OPS_APPDATA:-/mnt/user/appdata/claude-ops}"
PROFILE="$DEST/profile"
AGENT_UID="${AGENT_UID:-1000}"
AGENT_GID="${AGENT_GID:-1000}"

mkdir -p "$PROFILE/hooks" "$PROFILE/prompts" "$PROFILE/etc-claude-code" "$DEST/home"
install -m 0644 "$SRC/listener.py" "$SRC/startup.sh" "$SRC/CLAUDE.md" "$PROFILE/"
install -m 0644 "$SRC/hooks/ingest.py" "$PROFILE/hooks/"
install -m 0644 "$SRC"/prompts/*.md "$PROFILE/prompts/"
install -m 0644 "$SRC/etc-claude-code/managed-settings.json" "$PROFILE/etc-claude-code/"

if [ ! -f "$PROFILE/ops.env" ]; then
  install -m 0640 "$SRC/ops.env.example" "$PROFILE/ops.env"
  echo ">> Created $PROFILE/ops.env - fill in the tokens, then re-run this script."
fi
chown root:"$AGENT_GID" "$PROFILE/ops.env"
chmod 0640 "$PROFILE/ops.env"

# Render managed-mcp.json from ops.env (the agent can't change it: read-only mount).
# shellcheck disable=SC1091
set -a; . "$PROFILE/ops.env"; set +a
{
  echo '{'
  echo '  "mcpServers": {'
  printf '    "unraid-ops": {"type": "http", "url": "%s/mcp/operate", "headers": {"Authorization": "Bearer %s"}}' \
    "${UNRAID_OPS_URL:-http://unraid-ops:9393}" "${OPERATE_TOKEN:-MISSING}"
  if [ -n "${UPTIME_KUMA_JWT_TOKEN:-}" ]; then
    printf ',\n    "uptime-kuma": {"type": "stdio", "command": "npx", "args": ["-y", "@davidfuchs/mcp-uptime-kuma"], "env": {"UPTIME_KUMA_URL": "%s", "UPTIME_KUMA_JWT_TOKEN": "%s"}}' \
      "${UPTIME_KUMA_URL:-http://192.168.1.30:3002}" "$UPTIME_KUMA_JWT_TOKEN"
  fi
  printf '\n  }\n}\n'
} > "$PROFILE/etc-claude-code/managed-mcp.json"
chown root:"$AGENT_GID" "$PROFILE/etc-claude-code/managed-mcp.json"
chmod 0640 "$PROFILE/etc-claude-code/managed-mcp.json"
[ -z "${OPERATE_TOKEN:-}" ] && echo ">> OPERATE_TOKEN is empty in ops.env: the agent won't reach unraid-ops yet."

# Boot hook: the claude-worker entrypoint runs ~/.startup-script.sh as root.
printf '#!/bin/bash\nbash /opt/claude-ops/startup.sh\n' > "$DEST/home/.startup-script.sh"
chmod 0755 "$DEST/home/.startup-script.sh"
chown "$AGENT_UID:$AGENT_GID" "$DEST/home"

if [ "${1:-}" = "--templates" ]; then
  TPL=/boot/config/plugins/dockerMan/templates-user
  for f in "$SRC"/../unraid-extras/*.xml; do
    dst="$TPL/$(basename "$f")"
    if [ -f "$dst" ] && ! cmp -s "$f" "$dst"; then
      cp "$dst" "$dst.bak" && echo "template: $(basename "$f") updated (previous saved as .bak)"
    elif [ ! -f "$dst" ]; then
      echo "template: $(basename "$f")"
    fi
    cp "$f" "$dst"
  done
fi
echo "Claude-Ops profile installed in $PROFILE"
