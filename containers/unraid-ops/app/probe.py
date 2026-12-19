"""Phase 0: check what the Unraid API on this server can do, and print the capability matrix.

  python -m app.probe                      # uses UNRAID_API_URL / UNRAID_API_KEY
  python -m app.probe --url http://192.168.1.30:8888/graphql --key <read key> [--operate-key <key>]

Changes nothing. With --operate-key it sends each mutation against a container id that doesn't exist:
"not found" proves the mutation exists and the key may call it; no container is touched.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys

from .backends.unraid_api import CONTAINERS_QUERY, HEALTH_QUERIES, MUTATION, UnraidApi, UnraidApiError

PROBE_ID = "unraid-ops-probe:0000000000000000000000000000000000000000000000000000000000000000"
OPERATE_MUTATIONS = ["start", "stop", "restart", "updateContainer"]

INTROSPECTION = """
query {
  __schema {
    queryType { fields { name } }
    mutationType { fields { name } }
    subscriptionType { fields { name } }
    types { name kind fields { name } }
  }
}
"""

WANTED_DOCKER_FIELDS = ["containers", "logs", "containerUpdateStatuses", "container", "networks"]
WANTED_CONTAINER_FIELDS = ["isUpdateAvailable", "webUiUrl", "templatePath", "autoStart", "isOrphaned",
                           "hostConfig", "mounts", "labels"]
WANTED_MUTATIONS = ["start", "stop", "restart", "pause", "unpause", "updateContainer", "removeContainer"]


def _mark(ok: bool | None) -> str:
    return {True: "✓", False: "✗", None: "?"}[ok]


async def probe(url: str, key: str, operate_key: str = "") -> dict:
    api = UnraidApi(url, key, operate_key)
    report: dict = {"url": url, "checks": []}

    def check(name: str, ok: bool | None, detail: str = "") -> None:
        report["checks"].append({"capability": name, "ok": ok, "detail": detail})

    # 1. schema introspection (may be disabled on production servers)
    types: dict[str, set[str]] = {}
    mutation_fields: set[str] = set()
    subscription_fields: set[str] = set()
    try:
        schema = (await api.gql(INTROSPECTION))["__schema"]
        types = {t["name"]: {f["name"] for f in (t.get("fields") or [])} for t in schema["types"]}
        mutation_fields = {f["name"] for f in (schema.get("mutationType") or {}).get("fields") or []}
        subscription_fields = {f["name"] for f in (schema.get("subscriptionType") or {}).get("fields") or []}
        check("schema introspection", True, f"{len(types)} types")
    except UnraidApiError as exc:
        if "introspection is not allowed" in str(exc):
            check("schema introspection", None, "disabled on this server (normal); live checks below instead")
        else:
            check("schema introspection", False, str(exc))

    if types:
        docker_fields = types.get("Docker", set())
        for f in WANTED_DOCKER_FIELDS:
            check(f"Query docker.{f}", f in docker_fields)
        container_fields = types.get("DockerContainer", set())
        for f in WANTED_CONTAINER_FIELDS:
            check(f"DockerContainer.{f}", f in container_fields)
        docker_mutations = types.get("DockerMutations", set())
        for m in WANTED_MUTATIONS:
            where = ("docker." if m in docker_mutations else "") if (m in docker_mutations or m in mutation_fields) else ""
            check(f"Mutation {m}", m in docker_mutations or m in mutation_fields,
                  f"as {where or 'top-level '}{m}" if (m in docker_mutations or m in mutation_fields) else "")
        check("Subscriptions", bool(subscription_fields), ", ".join(sorted(subscription_fields))[:300])
        logs_type = next((t for t in types if t == "DockerContainerLogs"), None)
        if logs_type:
            check("DockerContainerLogs fields", True, ", ".join(sorted(types[logs_type])))

    # 2. live queries (read key)
    first_running = None
    try:
        containers = await api.list_containers()
        running = [c for c in containers if c["state"] == "running"]
        first_running = running[0]["name"] if running else None
        check("list containers (live)", True, f"{len(containers)} containers, {len(running)} running")
    except UnraidApiError as exc:
        check("list containers (live)", False, str(exc))
    try:
        flags = await api.update_flags()
        check("update flags (live)", True, f"{sum(flags.values())} with updates")
    except UnraidApiError as exc:
        check("update flags (live)", False, str(exc))
    if first_running:
        try:
            lines = await api.logs(first_running, tail=3)
            check("logs (live, stdout only)", True,
                  f"{first_running}: {len(lines)} lines; fallback only (the proxy returns stdout+stderr)")
        except UnraidApiError as exc:
            check("logs (live, stdout only)", False, str(exc))
    for section in HEALTH_QUERIES:
        try:
            await api.gql(HEALTH_QUERIES[section])
            check(f"server health: {section} (live)", True)
        except UnraidApiError as exc:
            check(f"server health: {section} (live)", False, str(exc))

    # 3. operate key: accepted, and each mutation exists + is permitted (sent with a nonexistent id)
    if operate_key:
        try:
            await api.gql(CONTAINERS_QUERY, operate=True)
            check("operate key accepted", True)
        except UnraidApiError as exc:
            check("operate key accepted", False, str(exc))
        for op in OPERATE_MUTATIONS:
            try:
                await api.gql(MUTATION.format(op=op), {"id": PROBE_ID}, operate=True)
                check(f"mutation docker.{op}", None, "unexpectedly succeeded on a nonexistent id")
            except UnraidApiError as exc:
                msg = str(exc)
                low = msg.lower()
                if "cannot query field" in low or "unknown" in low and "argument" not in low:
                    check(f"mutation docker.{op}", False, "not in this server's schema")
                elif any(w in low for w in ("forbidden", "permission", "unauthorized", "not authorized", "rejected")):
                    check(f"mutation docker.{op}", False, f"key not permitted: {msg[:120]}")
                elif "not found" in low or "no such container" in low or "does not exist" in low:
                    check(f"mutation docker.{op}", True, "exists, key permitted")
                else:
                    check(f"mutation docker.{op}", None, msg[:160])
    await api.close()
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.probe", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", default=os.environ.get("UNRAID_API_URL", ""))
    parser.add_argument("--key", default=os.environ.get("UNRAID_API_KEY", ""))
    parser.add_argument("--operate-key", default=os.environ.get("UNRAID_API_OPERATE_KEY", ""))
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if not args.url or not args.key:
        parser.error("need --url and --key (or UNRAID_API_URL / UNRAID_API_KEY)")
    report = asyncio.run(probe(args.url, args.key, args.operate_key))
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"Unraid API at {report['url']}\n")
        for c in report["checks"]:
            print(f"  {_mark(c['ok'])}  {c['capability']:40} {c['detail']}")
    return 0 if any(c["ok"] for c in report["checks"]) else 1


if __name__ == "__main__":
    sys.exit(main())
