"""Settings from environment variables (set in the Unraid template)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def _csv(value: str) -> list[str]:
    return [v.strip().lower() for v in value.split(",") if v.strip()]


@dataclass
class Settings:
    config_path: Path = field(default_factory=lambda: Path(os.environ.get("CONFIG_PATH", "/config")))
    port: int = field(default_factory=lambda: int(os.environ.get("PORT", "9393")))
    # Unraid API (GraphQL). Optional: without a key everything runs on the socket proxy.
    unraid_api_url: str = field(default_factory=lambda: os.environ.get("UNRAID_API_URL", "").strip())
    unraid_api_key: str = field(default_factory=lambda: os.environ.get("UNRAID_API_KEY", "").strip())
    # Second key with DOCKER:UPDATE_ANY (no DELETE_ANY). Only needed from phase 2.
    unraid_api_operate_key: str = field(
        default_factory=lambda: os.environ.get("UNRAID_API_OPERATE_KEY", "").strip()
    )
    # tecnativa/docker-socket-proxy, sharing this container's network namespace (GET-only).
    docker_proxy_url: str = field(
        default_factory=lambda: os.environ.get("DOCKER_PROXY_URL", "http://127.0.0.1:2375").strip()
    )
    # Phase 4 only: a second proxy with POST=1 EXEC=1 (e.g. http://127.0.0.1:2376).
    docker_write_proxy_url: str = field(
        default_factory=lambda: os.environ.get("DOCKER_WRITE_PROXY_URL", "").strip()
    )
    # Phase switches. Phase 1 (read) is always on.
    enable_actions: bool = field(default_factory=lambda: _flag("ENABLE_ACTIONS"))    # phase 2
    enable_updates: bool = field(default_factory=lambda: _flag("ENABLE_UPDATES"))    # phase 3
    enable_exec: bool = field(default_factory=lambda: _flag("ENABLE_EXEC"))          # phase 4
    # Use the read proxy's ALLOW_START/STOP/RESTARTS for actions when there is no operate API key.
    actions_via_proxy: bool = field(default_factory=lambda: _flag("ACTIONS_VIA_PROXY"))
    # Home Assistant: approvals (actionable notifications) and notify_user.
    ha_url: str = field(default_factory=lambda: os.environ.get("HA_URL", "").strip().rstrip("/"))
    ha_token: str = field(default_factory=lambda: os.environ.get("HA_TOKEN", "").strip())
    ha_notify_service: str = field(
        default_factory=lambda: os.environ.get("HA_NOTIFY_SERVICE", "notify.mobile_app_pixel_8_pro").strip()
    )
    # Base URL used for "Details" links in notifications.
    public_url: str = field(
        default_factory=lambda: os.environ.get("PUBLIC_URL", "http://192.168.1.30:9393").strip().rstrip("/")
    )
    approval_ttl_seconds: int = field(default_factory=lambda: int(os.environ.get("APPROVAL_TTL_SECONDS", "900")))
    # Optional InfluxDB v2 export of the audit log (measurement unraid_ops_audit).
    influx_url: str = field(default_factory=lambda: os.environ.get("INFLUX_URL", "").strip().rstrip("/"))
    influx_token: str = field(default_factory=lambda: os.environ.get("INFLUX_TOKEN", "").strip())
    influx_org: str = field(default_factory=lambda: os.environ.get("INFLUX_ORG", "").strip())
    influx_bucket: str = field(default_factory=lambda: os.environ.get("INFLUX_BUCKET", "").strip())
    # Read-only mount of /boot/config/plugins/dockerMan/templates-user
    templates_dir: Path = field(default_factory=lambda: Path(os.environ.get("TEMPLATES_DIR", "/templates")))
    # Hostnames the dashboard may be opened by (IP literals, localhost and unraid-ops always work).
    allowed_hosts: list[str] = field(default_factory=lambda: _csv(os.environ.get("ALLOWED_HOSTS", "")))
    # Logs returned to an agent are capped at this many bytes.
    max_log_bytes: int = field(default_factory=lambda: int(os.environ.get("MAX_LOG_BYTES", str(200_000))))
    event_retention_days: int = field(default_factory=lambda: int(os.environ.get("EVENT_RETENTION_DAYS", "30")))
    # unraid-ops shares the socket proxy's network namespace. If the proxy restarts, that namespace is gone and
    # unraid-ops must restart to rejoin it: exit after this long without reaching the proxy (0 = never), and let
    # --restart=unless-stopped bring it back.
    proxy_watchdog_seconds: int = field(default_factory=lambda: int(os.environ.get("PROXY_WATCHDOG_SECONDS", "120")))

    @property
    def db_path(self) -> Path:
        return self.config_path / "unraid-ops.db"

    @property
    def policy_path(self) -> Path:
        return self.config_path / "policy.yaml"

    @property
    def tokens_path(self) -> Path:
        return self.config_path / "tokens.yaml"

    @property
    def unraid_api_enabled(self) -> bool:
        return bool(self.unraid_api_url and self.unraid_api_key)

    @property
    def ha_enabled(self) -> bool:
        return bool(self.ha_url and self.ha_token)

    @property
    def influx_enabled(self) -> bool:
        return bool(self.influx_url and self.influx_token and self.influx_org and self.influx_bucket)
