"""Limitación de peticiones en memoria (ventana deslizante) y middleware ASGI."""

from __future__ import annotations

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


def client_ip(scope: Scope, trust_proxy: bool) -> str:
    if trust_proxy:
        for name, value in scope.get("headers", []):
            if name == b"x-forwarded-for":
                return value.decode().split(",")[0].strip()
            if name == b"x-real-ip":
                return value.decode().strip()
    client = scope.get("client")
    return client[0] if client else "unknown"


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
