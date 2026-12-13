"""Manage client tokens:  python -m app.tokens add <name> <read|operate|ingest> | list | revoke <name>"""
from __future__ import annotations

import argparse
import sys

from .config import Settings
from .policy import SCOPES, PolicyStore


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.tokens", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    add = sub.add_parser("add", help="create a token (printed once; only its hash is stored)")
    add.add_argument("name")
    add.add_argument("scope", choices=SCOPES)
    sub.add_parser("list", help="list token names and scopes")
    rev = sub.add_parser("revoke", help="delete a token")
    rev.add_argument("name")
    args = parser.parse_args(argv)

    settings = Settings()
    store = PolicyStore(settings.policy_path, settings.tokens_path)
    if args.cmd == "add":
        try:
            token = store.add_token(args.name, args.scope)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        endpoint = {"read": "/mcp/read", "operate": "/mcp/operate", "ingest": "/api/ingest"}[args.scope]
        print(f"Token for '{args.name}' ({args.scope}), shown once:\n\n  {token}\n")
        print(f"Endpoint: http://<host>:{settings.port}{endpoint}  (header: Authorization: Bearer <token>)")
    elif args.cmd == "list":
        for name, entry in sorted(store.list_tokens().items()):
            print(f"{name:24} {entry.get('scope')}")
    elif args.cmd == "revoke":
        if not store.revoke_token(args.name):
            print(f"no token named '{args.name}'", file=sys.stderr)
            return 1
        print(f"revoked '{args.name}'")
    return 0


if __name__ == "__main__":
    sys.exit(main())
