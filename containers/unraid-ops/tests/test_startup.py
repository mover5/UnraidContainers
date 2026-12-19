"""Runs agent-profile/startup.sh for real, with su/claude/tmux stubbed and paths moved to a temp dir."""
import os
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

PROFILE = Path(__file__).resolve().parent.parent / "agent-profile"


def test_startup_starts_listener_once_and_remote_control(tmp_path):
    ops, home, stub = tmp_path / "claude-ops", tmp_path / "home", tmp_path / "bin"
    for d in (ops, home / ".claude", home / "ops", stub):
        d.mkdir(parents=True)
    (home / ".claude" / ".credentials.json").write_text("{}")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    listener = (PROFILE / "listener.py").read_text().replace("/opt/claude-ops", str(ops))
    (ops / "listener.py").write_text(listener)
    (ops / "ops.env").write_text(f"LISTENER_PORT={port}\nLISTENER_SECRET=x\n")
    script = (PROFILE / "startup.sh").read_text().replace("/opt/claude-ops", str(ops)) \
        .replace("HOME_DIR=/home/claude", f"HOME_DIR={home}").replace("pgrep -u claude", "pgrep")
    (tmp_path / "startup.sh").write_text(script)
    (stub / "su").write_text('#!/bin/bash\nexec env -u TZ bash -c "$4"\n')  # su - claude -c CMD (clears TZ)
    (stub / "tmux").write_text(f'#!/bin/bash\necho "$@" >> {tmp_path}/tmux.log\n[[ "$*" != *has-session* ]]\n')
    for f in stub.iterdir():
        f.chmod(0o755)
    env = {**os.environ, "PATH": f"{stub}:{os.environ['PATH']}", "HOME": str(home), "TZ": "Asia/Tokyo"}

    def pids():
        out = subprocess.run(["pgrep", "-f", f"^python3 {ops}/listener.py"], capture_output=True, text=True).stdout
        return out.split()

    try:
        for _ in range(2):  # the second run must not start another one
            subprocess.run(["bash", str(tmp_path / "startup.sh")], env=env, check=True, timeout=20,
                           stdout=subprocess.DEVNULL)
            time.sleep(1)
        assert len(pids()) == 1
        assert urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=5).status == 200
        assert "07:00 JST" in (home / "ops/logs/listener.log").read_text()
        assert "-L ops -f /dev/null new-session -d -s ops" in (tmp_path / "tmux.log").read_text()
    finally:
        for pid in pids():
            os.kill(int(pid), 15)
