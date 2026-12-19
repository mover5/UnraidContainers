#!/bin/bash
# Claude-Ops boot hook, run as root by the claude-worker entrypoint through ~/.startup-script.sh.
# Must never fail: the entrypoint runs with `set -e`.
OPS=/opt/claude-ops
HOME_DIR=/home/claude
# "su -" clears the environment. Without TZ the listener runs in UTC and sweeps at the wrong hour.
SET_TZ="export TZ='${TZ:-UTC}';"

su - claude -c "mkdir -p ~/ops/logs" || true
ln -sf "$OPS/CLAUDE.md" "$HOME_DIR/ops/CLAUDE.md" || true
[ -d /opt/claude-kb ] && ln -sfn /opt/claude-kb "$HOME_DIR/ops/ClaudeKB" || true

# Incident/sweep listener (phase 3). Harmless if LISTENER_SECRET is empty: it rejects every call.
# The pattern is anchored: a plain -f match also finds the shell running this very check.
if ! pgrep -u claude -f "^python3 $OPS/listener.py" >/dev/null; then
  su - claude -c "$SET_TZ nohup python3 $OPS/listener.py >> ~/ops/logs/listener.log 2>&1 &" || true
fi

# Remote Control session for interactive use from the phone / claude.ai. Own tmux server without a config:
# on the default one, tmux-continuum restores the saved "ops" session (a bare shell) first and blocks this one.
# Look at it with: docker exec -it -u claude Claude-Ops tmux -L ops attach
if [ -f "$HOME_DIR/.claude/.credentials.json" ]; then
  su - claude -c "$SET_TZ tmux -L ops has-session -t ops 2>/dev/null || tmux -L ops -f /dev/null new-session -d -s ops -c ~/ops 'claude remote-control --name unraid-ops; exec bash'" || true
else
  echo "Claude-Ops: not logged in. Run: docker exec -it -u claude -w /home/claude/ops Claude-Ops bash, then 'claude auth login', then restart the container."
fi
exit 0
