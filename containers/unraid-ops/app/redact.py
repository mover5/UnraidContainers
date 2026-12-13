"""Remove secrets from container metadata before it leaves this service.

Logs are not redacted (not reliably possible); policy.logs_denied is the escape hatch.
"""
from __future__ import annotations

import re

MASK = "***"
SECRET_KEY_RE = re.compile(
    r"pass|secret|token|apikey|api_key|key$|^key|_key|key_|cred|auth|cookie|session|private|salt|signature|dsn|vpn_user",
    re.IGNORECASE,
)
URL_CRED_RE = re.compile(r"(\b[a-z][a-z0-9+.\-]*://)([^/@\s:]+):([^/@\s]+)@", re.IGNORECASE)


def is_secret_key(key: str, masked_keys: set[str] | frozenset[str] = frozenset()) -> bool:
    return key in masked_keys or bool(SECRET_KEY_RE.search(key))


def redact_value(value: str) -> str:
    return URL_CRED_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}:{MASK}@", value)


def redact_env(env: list[str] | None, masked_keys: set[str] | frozenset[str] = frozenset()) -> list[str]:
    out = []
    for item in env or []:
        key, sep, value = item.partition("=")
        if not sep:
            out.append(item)
        elif is_secret_key(key, masked_keys):
            out.append(f"{key}={MASK}" if value else f"{key}=")
        else:
            out.append(f"{key}={redact_value(value)}")
    return out


def redact_mapping(mapping: dict | None, masked_keys: set[str] | frozenset[str] = frozenset()) -> dict:
    out = {}
    for key, value in (mapping or {}).items():
        if is_secret_key(key, masked_keys):
            out[key] = MASK if value else value
        elif isinstance(value, str):
            out[key] = redact_value(value)
        else:
            out[key] = value
    return out


def redact_cmd(cmd: list[str] | None) -> list[str] | None:
    """Mask the value following --password-style flags and inline --token=xyz."""
    if cmd is None:
        return None
    out, mask_next = [], False
    for part in cmd:
        if mask_next:
            out.append(MASK)
            mask_next = False
            continue
        flag, sep, value = part.partition("=")
        if flag.startswith("-") and is_secret_key(flag.lstrip("-")):
            if sep:
                out.append(f"{flag}={MASK}")
            else:
                out.append(part)
                mask_next = True
            continue
        out.append(redact_value(part))
    return out
