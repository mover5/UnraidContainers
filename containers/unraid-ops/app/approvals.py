"""Decide approvals from the Unraid host (fallback when HA is not set up or unreachable):

  docker exec unraid-ops python -m app.approvals list
  docker exec unraid-ops python -m app.approvals approve <id>
  docker exec unraid-ops python -m app.approvals deny <id>
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request

from .config import Settings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.approvals", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("cmd", choices=("list", "approve", "deny"))
    parser.add_argument("id", nargs="?")
    args = parser.parse_args(argv)
    base = f"http://127.0.0.1:{Settings().port}/internal/approvals"
    if args.cmd == "list":
        with urllib.request.urlopen(f"{base}?status=pending", timeout=10) as resp:
            rows = json.load(resp)
        if not rows:
            print("no pending approvals")
        for r in rows:
            print(f"{r['id']}  {r['tool']:18} {r['target']:24} expires {r['expires']}  reason: {r['reason']}")
        return 0
    if not args.id:
        parser.error("an approval id is required")
    req = urllib.request.Request(f"{base}/{args.id}/{args.cmd}", method="POST")
    with urllib.request.urlopen(req, timeout=900) as resp:
        print(json.dumps(json.load(resp), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
