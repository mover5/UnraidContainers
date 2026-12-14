#!/bin/bash
# Claude-Ops boot hook, run as root by the claude-worker entrypoint through ~/.startup-script.sh.
# Must never fail: the entrypoint runs with `set -e`.
OPS=/opt/claude-ops
HOME_DIR=/home/claude

su - claude -c "mkdir -p ~/ops/logs" || true
ln -sf "$OPS/CLAUDE.md" "$HOME_DIR/ops/CLAUDE.md" || true
[ -d /opt/claude-kb ] && ln -sfn /opt/claude-kb "$HOME_DIR/ops/ClaudeKB" || true

# Incident/sweep listener (phase 3). Harmless if LISTENER_SECRET is empty: it rejects every call.
su - claude -c "pgrep -f /opt/claude-ops/listener.py >/dev/null || nohup python3 $OPS/listener.py >> ~/ops/logs/listener.log 2>&1 &" || true

# Remote Control session for interactive use from the phone / claude.ai.
if [ -f "$HOME_DIR/.claude/.credentials.json" ]; then
  su - claude -c "tmux has-session -t ops 2>/dev/null || tmux new-session -d -s ops -c ~/ops 'claude remote-control --name unraid-ops; exec bash'" || true
else
  echo "Claude-Ops: not logged in. ssh -p 2223 claude@<host>, run 'claude auth login', then restart the container."
fi
exit 0
