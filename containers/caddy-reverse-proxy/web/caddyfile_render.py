import textwrap

from models import GlobalSettings, Route


MARKER = "# managed-by-ui — edits to this file will be overwritten"


def render(g: GlobalSettings, routes: list[Route]) -> str:
    lines: list[str] = [
        MARKER,
        "# Use the web UI on port 9999 to make changes.",
        "",
        "{",
        f"\tacme_dns {g.dns_provider} " "{env." f"{g.dns_token_env}" "}",
    ]
    if g.acme_email:
        lines.append(f"\temail {g.acme_email}")
    lines.append("\tadmin 127.0.0.1:2019")
    lines.append("\tlog {")
    lines.append("\t\toutput file /var/log/caddy/caddy.log")
    lines.append("\t\tformat console")
    lines.append("\t}")
    lines.append("}")
    lines.append("")

    for r in routes:
        if not r.enabled:
            lines.append(f"# DISABLED: {r.subdomain} -> {r.upstream}")
            lines.append("")
            continue
        if r.description:
            lines.append(f"# {r.description}")
        lines.append(f"{r.subdomain} {{")
        if r.proxy_directives.strip():
            lines.append(f"\treverse_proxy {r.upstream} {{")
            lines.extend(_indent(r.proxy_directives, "\t\t"))
            lines.append("\t}")
        else:
            lines.append(f"\treverse_proxy {r.upstream}")
        if r.extra_directives.strip():
            lines.extend(_indent(r.extra_directives, "\t"))
        lines.append("}")
        lines.append("")

    return "\n".join(lines)


def _indent(text: str, prefix: str) -> list[str]:
    """Re-indent user-entered directives under `prefix`, keeping their
    relative nesting (so a pasted `transport http { ... }` stays readable)."""
    body = textwrap.dedent(text.expandtabs(4)).strip("\n")
    out = []
    for line in body.splitlines():
        if not line.strip():
            out.append("")
            continue
        stripped = line.lstrip(" ")
        depth = (len(line) - len(stripped)) // 4
        out.append(f"{prefix}{chr(9) * depth}{stripped}")
    return out
