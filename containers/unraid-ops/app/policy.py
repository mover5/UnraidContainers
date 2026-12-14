"""Policy (human-edited policy.yaml) and client tokens (machine-managed tokens.yaml).

Both files live in this container's appdata, which is never mounted into the agent, so the
agent can't change its own permissions. Both are re-read when they change on disk.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass, field
from pathlib import Path

import yaml

SCOPES = ("read", "operate", "ingest")
# Always forbidden, whatever policy.yaml says.
BUILTIN_FORBIDDEN = ("unraid-ops", "unraid-ops-socket-proxy", "unraid-ops-socket-proxy-exec", "Claude-Ops")

DEFAULT_POLICY = """\
# unraid-ops policy. Edit on the Unraid host only; it's re-read automatically when it changes.
# Tokens are NOT here: manage them with  docker exec unraid-ops python -m app.tokens --help

# Containers the agent may never act on (phase 2+). Reads are still allowed.
# unraid-ops itself, its socket proxies and anything sharing its network are always forbidden in code;
# this list can only add to that.
forbidden_targets:
  - unraid-ops
  - unraid-ops-socket-proxy
  - unraid-ops-socket-proxy-exec
  - Claude-Ops

# Containers where even routine actions need approval (phase 2+). Use exact container names.
protected: []

# Containers whose logs are never served to any client.
logs_denied: []

# Phase 4: the ONLY containers exec_in_container may target (each exec still needs approval, and the
# host-escape checks still apply). Empty = exec is off everywhere.
exec_allowed: []

# Limits on actions that run without approval (phase 2+). Over budget, they need approval.
budgets:
  auto_restart_per_container: 1      # restarts/starts per container ...
  auto_restart_window_minutes: 30    # ... within this window
  auto_actions_per_day: 6            # all automatic actions, rolling 24h
  notifications_per_hour: 10         # notify_user
"""


@dataclass
class Client:
    name: str
    scope: str


@dataclass
class Budgets:
    auto_restart_per_container: int = 1
    auto_restart_window_minutes: int = 30
    auto_actions_per_day: int = 6
    notifications_per_hour: int = 10


@dataclass
class Policy:
    forbidden_targets: list[str] = field(default_factory=list)
    protected: list[str] = field(default_factory=list)
    logs_denied: list[str] = field(default_factory=list)
    exec_allowed: list[str] = field(default_factory=list)
    budgets: Budgets = field(default_factory=Budgets)

    @staticmethod
    def _has(names: list[str], container: str) -> bool:
        return container.lower() in {c.lower() for c in names}

    def logs_allowed(self, container: str) -> bool:
        return not self._has(self.logs_denied, container)

    def is_forbidden(self, container: str) -> bool:
        return self._has(list(BUILTIN_FORBIDDEN) + self.forbidden_targets, container)

    def exec_permitted(self, container: str) -> bool:
        return self._has(self.exec_allowed, container)

    def is_protected(self, container: str) -> bool:
        return self._has(self.protected, container)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class _Watched:
    """Re-reads a YAML file whenever its mtime changes."""

    def __init__(self, path: Path):
        self.path = path
        self._mtime: float | None = None
        self._data: dict = {}

    def data(self) -> dict:
        try:
            mtime = self.path.stat().st_mtime
        except FileNotFoundError:
            self._mtime, self._data = None, {}
            return self._data
        if mtime != self._mtime:
            self._data = yaml.safe_load(self.path.read_text()) or {}
            self._mtime = mtime
        return self._data


class PolicyStore:
    def __init__(self, policy_path: Path, tokens_path: Path):
        self.policy_path = policy_path
        self.tokens_path = tokens_path
        if not policy_path.exists():
            policy_path.parent.mkdir(parents=True, exist_ok=True)
            policy_path.write_text(DEFAULT_POLICY)
        self._policy = _Watched(policy_path)
        self._tokens = _Watched(tokens_path)

    @property
    def policy(self) -> Policy:
        d = self._policy.data()
        b = d.get("budgets") or {}
        defaults = Budgets()
        return Policy(
            forbidden_targets=list(d.get("forbidden_targets") or []),
            protected=list(d.get("protected") or []),
            logs_denied=list(d.get("logs_denied") or []),
            exec_allowed=list(d.get("exec_allowed") or []),
            budgets=Budgets(**{k: int(b.get(k, getattr(defaults, k))) for k in vars(defaults)}),
        )

    def raw_policy_text(self) -> str:
        try:
            return self.policy_path.read_text()
        except OSError:
            return ""

    def authenticate(self, token: str) -> Client | None:
        if not token:
            return None
        digest = hash_token(token)
        for name, entry in (self._tokens.data().get("tokens") or {}).items():
            if hmac.compare_digest(str(entry.get("sha256", "")), digest) and entry.get("scope") in SCOPES:
                return Client(name=name, scope=entry["scope"])
        return None

    # -- token management (CLI) ----------------------------------------------------------------

    def _write_tokens(self, tokens: dict) -> None:
        self.tokens_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.tokens_path.with_suffix(".tmp")
        tmp.write_text(
            "# Managed by `python -m app.tokens`. Holds only SHA-256 hashes of the tokens.\n"
            + yaml.safe_dump({"tokens": tokens}, sort_keys=True)
        )
        tmp.chmod(0o600)
        tmp.replace(self.tokens_path)

    def list_tokens(self) -> dict:
        return dict(self._tokens.data().get("tokens") or {})

    def add_token(self, name: str, scope: str) -> str:
        if scope not in SCOPES:
            raise ValueError(f"scope must be one of {SCOPES}")
        tokens = self.list_tokens()
        if name in tokens:
            raise ValueError(f"token '{name}' already exists; revoke it first")
        token = "uops_" + secrets.token_urlsafe(32)
        tokens[name] = {"scope": scope, "sha256": hash_token(token)}
        self._write_tokens(tokens)
        return token

    def revoke_token(self, name: str) -> bool:
        tokens = self.list_tokens()
        if tokens.pop(name, None) is None:
            return False
        self._write_tokens(tokens)
        return True
