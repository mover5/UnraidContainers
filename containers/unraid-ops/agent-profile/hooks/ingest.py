#!/usr/bin/env python3
"""Claude Code hook: forward the hook payload to unraid-ops /api/ingest. Never blocks or fails the session."""
import json
import sys
import urllib.request
from pathlib import Path


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return
    env = {}
    for line in Path("/opt/claude-ops/ops.env").read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    token, url = env.get("INGEST_TOKEN"), env.get("UNRAID_OPS_URL", "http://unraid-ops:9393").rstrip("/")
    if not token:
        return
    payload.pop("transcript_path", None)
    resp = payload.get("tool_response")
    if resp is not None:
        payload["tool_response"] = json.dumps(resp, default=str)[:500]
    req = urllib.request.Request(f"{url}/api/ingest", data=json.dumps(payload, default=str).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=3).close()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
