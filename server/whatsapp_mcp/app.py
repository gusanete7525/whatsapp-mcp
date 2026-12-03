"""Composición de la aplicación ASGI y punto de entrada."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from dataclasses import dataclass
from urllib.parse import urlparse

import uvicorn
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.types import ASGIApp, Receive, Scope, Send

from . import __version__
from .config import ALL_SCOPES, Settings
from .crypto import FieldCipher
from .db import Database
from .devices import DeviceHub
from .oauth import (
    ConsentRoutes,
    OwnerAuth,
    WhatsAppOAuthProvider,
    authorization_server_metadata,
    metadata_response,
    protected_resource_metadata,
)
from .ratelimit import RateLimiter, RateLimitMiddleware
from .replies import ReplyService
from .tools import INSTRUCTIONS, ToolContext, register_tools

log = logging.getLogger("whatsapp_mcp")


class AccessLogMiddleware:
    """Registro técnico mínimo: método, ruta sin parámetros, estado y duración. Nunca cuerpos ni consultas."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        start = time.monotonic()
        status = {"code": 0}

        async def _send(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
                headers = list(message.get("headers", []))
                headers += [
                    (b"x-content-type-options", b"nosniff"),
                    (b"referrer-policy", b"no-referrer"),
                    (b"strict-transport-security", b"max-age=31536000"),
                ]
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, _send)
        finally:
            log.info("%s %s %s %.0fms", scope.get("method"), scope.get("path"), status["code"], (time.monotonic() - start) * 1000)


@dataclass
class AppBundle:
    app: Starlette
    settings: Settings
    db: Database
    hub: DeviceHub
    replies: ReplyService
    provider: WhatsAppOAuthProvider
    owner: OwnerAuth
    mcp: MCPServer


def build_app(settings: Settings, db: Database | None = None) -> AppBundle:
    cipher = FieldCipher(settings.data_key)
    db = db or Database(settings.db_path, cipher)
    limiter = RateLimiter()
    owner = OwnerAuth(db, settings)
    provider = WhatsAppOAuthProvider(db, settings, owner)
    hub = DeviceHub(db, settings)
    replies = ReplyService(db, settings, hub)

    mcp = MCPServer(
        name="whatsapp-mcp",
        title="WhatsApp (Gusansoft)",
        description="Leer y responder WhatsApp personal mediante el puente Android",
        instructions=INSTRUCTIONS,
        version=__version__,
        auth_server_provider=provider,
        auth=AuthSettings(
            issuer_url=settings.issuer,
            resource_server_url=settings.mcp_url,
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=ALL_SCOPES, default_scopes=ALL_SCOPES
            ),
            revocation_options=RevocationOptions(enabled=True),
            validate_token_resource=False,
        ),
    )
    register_tools(mcp, ToolContext(db, settings, hub, replies, limiter))

    public_host = urlparse(settings.issuer).netloc
    inner = mcp.streamable_http_app(
        host=settings.host,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[public_host, f"localhost:{settings.port}", f"127.0.0.1:{settings.port}", "localhost", "127.0.0.1"],
            allowed_origins=[settings.issuer, "https://chatgpt.com", "https://claude.ai", "https://claude.com"],
        ),
    )
    consent = ConsentRoutes(provider, limiter, settings)
    as_meta = authorization_server_metadata(settings)
    pr_meta = protected_resource_metadata(settings)

    async def as_metadata(_: Request):
        return metadata_response(as_meta)

    async def pr_metadata(_: Request):
        return metadata_response(pr_meta)

    async def health(_: Request):
        return JSONResponse({"ok": True, "version": __version__, "devices_online": len(hub.connections)})

    @contextlib.asynccontextmanager
    async def lifespan(app):
        tasks = [
            asyncio.create_task(hub.keepalive()),
            asyncio.create_task(hub.revocation_watchdog()),
            asyncio.create_task(replies.expiry_sweeper()),
            asyncio.create_task(_retention_loop(db, settings)),
        ]
        async with inner.router.lifespan_context(inner):
            try:
                yield
            finally:
                for t in tasks:
                    t.cancel()

    routes = [
        Route("/.well-known/oauth-authorization-server", as_metadata, methods=["GET"]),
        Route("/.well-known/oauth-authorization-server/mcp", as_metadata, methods=["GET"]),
        Route("/.well-known/openid-configuration", as_metadata, methods=["GET"]),
        Route("/.well-known/oauth-protected-resource", pr_metadata, methods=["GET"]),
        Route("/.well-known/oauth-protected-resource/mcp", pr_metadata, methods=["GET"]),
        Route("/oauth/consent", consent.get, methods=["GET"]),
        Route("/oauth/consent", consent.post, methods=["POST"]),
        Route("/device/pair", hub.pair, methods=["POST"]),
        WebSocketRoute("/device/ws", hub.websocket),
        Route("/healthz", health, methods=["GET"]),
        Mount("/", app=inner),
    ]
    app = Starlette(
        routes=routes,
        lifespan=lifespan,
        middleware=[
            Middleware(AccessLogMiddleware),
            Middleware(
                RateLimitMiddleware,
                limiter=limiter,
                per_min={"mcp": settings.rate_mcp_per_min, "auth": settings.rate_auth_per_min, "pair": 5},
                trust_proxy=settings.trust_proxy_headers,
            ),
        ],
    )
    return AppBundle(app, settings, db, hub, replies, provider, owner, mcp)


async def _retention_loop(db: Database, settings: Settings) -> None:
    while True:
        try:
            result = await asyncio.to_thread(
                db.purge, settings.message_retention_days, settings.reply_retention_days, settings.audit_retention_days
            )
            log.info("Conservación aplicada: %s", result)
        except Exception:
            log.exception("Error aplicando la política de conservación")
        await asyncio.sleep(3600)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    import importlib.util

    if importlib.util.find_spec("websockets") is None:
        # Sin esto uvicorn responde 404 a /device/ws y el móvil nunca conecta.
        raise SystemExit("Falta la librería 'websockets': el canal con el móvil no funcionaría.")
    settings = Settings.from_env()
    bundle = build_app(settings)
    if not bundle.owner.is_configured():
        log.warning("No hay contraseña de propietario. Ejecuta: whatsapp-mcp-admin set-password")
    uvicorn.run(
        bundle.app,
        host=settings.host,
        port=settings.port,
        proxy_headers=settings.trust_proxy_headers,
        forwarded_allow_ips="*" if settings.trust_proxy_headers else None,
        access_log=False,
        ws_max_size=512 * 1024,
        log_config=None,
    )


if __name__ == "__main__":
    main()
