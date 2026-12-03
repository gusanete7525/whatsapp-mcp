"""Configuración leída de variables de entorno (prefijo WMCP_)."""

from __future__ import annotations

import base64
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

ConfirmationMode = Literal["device", "elicitation_or_device", "assistant"]
CapturePolicy = Literal["all", "allowlist"]

SCOPE_READ = "whatsapp.read"
SCOPE_SEND = "whatsapp.send"
SCOPE_OFFLINE = "offline_access"
ALL_SCOPES = [SCOPE_READ, SCOPE_SEND, SCOPE_OFFLINE]


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(f"WMCP_{name}")
    if value is None or value == "":
        file_path = os.environ.get(f"WMCP_{name}_FILE")
        if file_path:
            return Path(file_path).read_text().strip()
        return default
    return value


def _env_int(name: str, default: int) -> int:
    value = _env(name)
    return int(value) if value else default


def _env_bool(name: str, default: bool) -> bool:
    value = _env(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "si", "sí", "on"}


def _env_list(name: str, default: list[str]) -> list[str]:
    value = _env(name)
    if value is None:
        return default
    return [item.strip() for item in value.split(",") if item.strip()]


@dataclass
class Settings:
    public_url: str = "http://localhost:8787"
    host: str = "127.0.0.1"
    port: int = 8787
    db_path: str = "./data/whatsapp-mcp.sqlite3"
    data_key: bytes = b""

    confirmation_mode: ConfirmationMode = "device"
    capture_policy: CapturePolicy = "all"
    send_requires_allowlist: bool = True
    reply_authorization_ttl_s: int = 300
    device_confirmation_wait_s: int = 25

    message_retention_days: int = 7
    reply_retention_days: int = 30
    audit_retention_days: int = 90

    access_token_ttl_s: int = 3600
    refresh_token_ttl_s: int = 30 * 24 * 3600
    allowed_redirect_hosts: list[str] = field(
        default_factory=lambda: ["chatgpt.com", "chat.openai.com", "claude.ai", "claude.com", "localhost", "127.0.0.1"]
    )
    allow_cimd: bool = True

    rate_mcp_per_min: int = 120
    rate_send_per_hour: int = 20
    rate_auth_per_min: int = 30
    login_max_failures: int = 5
    login_lockout_s: int = 900

    trust_proxy_headers: bool = True

    @property
    def issuer(self) -> str:
        return self.public_url.rstrip("/")

    @property
    def mcp_url(self) -> str:
        return self.issuer + "/mcp"

    @classmethod
    def from_env(cls) -> "Settings":
        key_b64 = _env("DATA_KEY")
        if not key_b64:
            raise RuntimeError(
                "Falta WMCP_DATA_KEY (32 bytes en base64). Genérala con: whatsapp-mcp-admin genkey"
            )
        key = base64.b64decode(key_b64)
        if len(key) != 32:
            raise RuntimeError("WMCP_DATA_KEY debe tener exactamente 32 bytes")
        defaults = cls()
        mode = _env("CONFIRMATION_MODE", defaults.confirmation_mode)
        if mode not in ("device", "elicitation_or_device", "assistant"):
            raise RuntimeError("WMCP_CONFIRMATION_MODE debe ser device, elicitation_or_device o assistant")
        policy = _env("CAPTURE_POLICY", defaults.capture_policy)
        if policy not in ("all", "allowlist"):
            raise RuntimeError("WMCP_CAPTURE_POLICY debe ser all o allowlist")
        return cls(
            public_url=_env("PUBLIC_URL", defaults.public_url) or defaults.public_url,
            host=_env("HOST", defaults.host) or defaults.host,
            port=_env_int("PORT", defaults.port),
            db_path=_env("DB_PATH", defaults.db_path) or defaults.db_path,
            data_key=key,
            confirmation_mode=mode,  # type: ignore[arg-type]
            capture_policy=policy,  # type: ignore[arg-type]
            send_requires_allowlist=_env_bool("SEND_REQUIRES_ALLOWLIST", defaults.send_requires_allowlist),
            reply_authorization_ttl_s=_env_int("REPLY_AUTH_TTL_S", defaults.reply_authorization_ttl_s),
            device_confirmation_wait_s=_env_int("DEVICE_WAIT_S", defaults.device_confirmation_wait_s),
            message_retention_days=_env_int("MESSAGE_RETENTION_DAYS", defaults.message_retention_days),
            reply_retention_days=_env_int("REPLY_RETENTION_DAYS", defaults.reply_retention_days),
            audit_retention_days=_env_int("AUDIT_RETENTION_DAYS", defaults.audit_retention_days),
            access_token_ttl_s=_env_int("ACCESS_TOKEN_TTL_S", defaults.access_token_ttl_s),
            refresh_token_ttl_s=_env_int("REFRESH_TOKEN_TTL_S", defaults.refresh_token_ttl_s),
            allowed_redirect_hosts=_env_list("ALLOWED_REDIRECT_HOSTS", defaults.allowed_redirect_hosts),
            allow_cimd=_env_bool("ALLOW_CIMD", defaults.allow_cimd),
            rate_mcp_per_min=_env_int("RATE_MCP_PER_MIN", defaults.rate_mcp_per_min),
            rate_send_per_hour=_env_int("RATE_SEND_PER_HOUR", defaults.rate_send_per_hour),
            rate_auth_per_min=_env_int("RATE_AUTH_PER_MIN", defaults.rate_auth_per_min),
            login_max_failures=_env_int("LOGIN_MAX_FAILURES", defaults.login_max_failures),
            login_lockout_s=_env_int("LOGIN_LOCKOUT_S", defaults.login_lockout_s),
            trust_proxy_headers=_env_bool("TRUST_PROXY_HEADERS", defaults.trust_proxy_headers),
        )
