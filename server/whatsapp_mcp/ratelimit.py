"""Limitación de peticiones en memoria (ventana deslizante) y middleware ASGI."""

from __future__ import annotations

import ipaddress
import time
from collections import defaultdict, deque

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send


class RateLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str, limit: int, window_s: float) -> bool:
        now = time.monotonic()
        hits = self._hits[key]
        while hits and now - hits[0] > window_s:
            hits.popleft()
        if len(hits) >= limit:
            return False
        hits.append(now)
        return True

    def retry_after(self, key: str, window_s: float) -> int:
        hits = self._hits.get(key)
        if not hits:
            return 1
        return max(1, int(window_s - (time.monotonic() - hits[0])) + 1)


# Rangos publicados de Cloudflare (https://www.cloudflare.com/ips/). Solo si el par directo que ve Caddy
# pertenece a estos rangos se confía en CF-Connecting-IP; si no, se usa la IP que reporta Caddy.
CLOUDFLARE_RANGES = tuple(
    ipaddress.ip_network(n)
    for n in (
        "173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22", "103.31.4.0/22", "141.101.64.0/18",
        "108.162.192.0/18", "190.93.240.0/20", "188.114.96.0/20", "197.234.240.0/22", "198.41.128.0/17",
        "162.158.0.0/15", "104.16.0.0/13", "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22",
        "2400:cb00::/32", "2606:4700::/32", "2803:f800::/32", "2405:b500::/32", "2405:8100::/32",
        "2a06:98c0::/29", "2c0f:f248::/32",
    )
)


def _is_cloudflare(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(addr in net for net in CLOUDFLARE_RANGES)


def client_ip(scope: Scope, trust_proxy: bool) -> str:
    """IP del cliente real.

    Con trust_proxy, la cabecera X-Forwarded-For la pone Caddy (que descarta la que envía el cliente),
    así que su ÚLTIMA entrada es el par directo de Caddy. Si ese par es Cloudflare, CF-Connecting-IP
    contiene la IP del cliente; si no, el par directo es el cliente.
    """
    client = scope.get("client")
    direct = client[0] if client else "unknown"
    if not trust_proxy:
        return direct
    headers = {k: v for k, v in scope.get("headers", [])}
    xff = headers.get(b"x-forwarded-for")
    peer = xff.decode().split(",")[-1].strip() if xff else (headers.get(b"x-real-ip", b"").decode().strip() or direct)
    cf = headers.get(b"cf-connecting-ip")
    if cf and _is_cloudflare(peer):
        return cf.decode().strip()
    return peer


class RateLimitMiddleware:
    """Aplica límites por IP a /mcp, endpoints OAuth y emparejamiento de dispositivos."""

    RULES = (
        ("/mcp", "mcp"),
        ("/authorize", "auth"),
        ("/token", "auth"),
        ("/register", "auth"),
        ("/revoke", "auth"),
        ("/oauth/", "auth"),
        ("/device/pair", "pair"),
        ("/device/ws", "auth"),
    )

    def __init__(self, app: ASGIApp, limiter: RateLimiter, per_min: dict[str, int], trust_proxy: bool):
        self.app = app
        self.limiter = limiter
        self.per_min = per_min
        self.trust_proxy = trust_proxy

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            path = scope.get("path", "")
            for prefix, bucket in self.RULES:
                if path == prefix or path.startswith(prefix if prefix.endswith("/") else prefix + "/") or path == prefix:
                    key = f"{bucket}:{client_ip(scope, self.trust_proxy)}"
                    if not self.limiter.allow(key, self.per_min[bucket], 60):
                        if scope["type"] == "websocket":
                            await send({"type": "websocket.close", "code": 1013})
                            return
                        resp = JSONResponse(
                            {"error": "rate_limited", "error_description": "Demasiadas peticiones"},
                            status_code=429,
                            headers={"Retry-After": str(self.limiter.retry_after(key, 60))},
                        )
                        await resp(scope, receive, send)
                        return
                    break
        await self.app(scope, receive, send)
