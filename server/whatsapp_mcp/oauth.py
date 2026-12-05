"""Servidor de autorización OAuth 2.1 propio (PKCE, DCR, CIMD, refresh tokens).

Solo existe un propietario (el titular del WhatsApp). Cada cliente MCP (ChatGPT,
Claude, ...) obtiene sus propios tokens tras que el propietario introduzca su
contraseña en la página de consentimiento y elija los permisos: lectura y/o envío.
"""

from __future__ import annotations

import asyncio
import html
import ipaddress
import json
import logging
import secrets
import socket
import time
import uuid
from dataclasses import dataclass, field
from urllib.parse import urlparse

import httpx2
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from .config import ALL_SCOPES, SCOPE_OFFLINE, SCOPE_READ, SCOPE_SEND, Settings
from .crypto import hash_password, new_token, verify_password
from .db import Database
from .ratelimit import RateLimiter

log = logging.getLogger("whatsapp_mcp.oauth")

OWNER_SUBJECT = "owner"
PENDING_TTL_S = 600
CODE_TTL_S = 120
CIMD_MAX_BYTES = 64 * 1024
CIMD_CACHE_S = 3600

SCOPE_LABELS = {
    SCOPE_READ: "Leer los mensajes de WhatsApp registrados por el móvil",
    SCOPE_SEND: "Preparar y enviar respuestas (siempre con confirmación)",
    SCOPE_OFFLINE: "Mantener la conexión sin volver a iniciar sesión",
}


@dataclass
class PendingAuthorization:
    id: str
    csrf: str
    client_id: str
    client_name: str
    params: AuthorizationParams
    requested_scopes: list[str]
    created_at: float = field(default_factory=time.time)


class OwnerAuth:
    """Contraseña del propietario y bloqueo por intentos fallidos."""

    KEY = "owner_password_hash"

    def __init__(self, db: Database, settings: Settings):
        self.db = db
        self.settings = settings
        self._failures: list[float] = []

    def is_configured(self) -> bool:
        return self.db.kv_get(self.KEY) is not None

    def set_password(self, password: str) -> None:
        if len(password) < 12:
            raise ValueError("La contraseña debe tener al menos 12 caracteres")
        self.db.kv_set(self.KEY, hash_password(password))
        self.db.audit("admin", "owner_password_set")

    def locked_for(self) -> float:
        now = time.time()
        window = self.settings.login_lockout_s
        self._failures = [t for t in self._failures if now - t < window]
        if len(self._failures) >= self.settings.login_max_failures:
            return window - (now - self._failures[0])
        return 0.0

    def check(self, password: str) -> bool:
        stored = self.db.kv_get(self.KEY)
        ok = bool(stored) and verify_password(password, stored or "")
        if not ok:
            self._failures.append(time.time())
            self.db.audit("owner", "login_failed")
        else:
            self._failures.clear()
        return ok


def _host_allowed(url: str, allowed_hosts: list[str]) -> bool:
    if not allowed_hosts:
        return True
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("https", "http"):
        return False
    if parsed.scheme == "http" and host not in ("localhost", "127.0.0.1", "::1"):
        return False
    return any(host == h or host.endswith("." + h) for h in allowed_hosts)


def _is_public_host(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    return True


def _cimd_allows_public_client(doc: dict) -> bool:
    """El cliente CIMD puede usarse como público (PKCE, sin secreto).

    ChatGPT publica token_endpoint_auth_method="private_key_jwt" (preferencia heredada) junto a
    token_endpoint_auth_methods_supported=["none","private_key_jwt"]: el método se negocia por
    intersección con nuestros métodos, así que basta con que "none" esté entre los admitidos.
    """
    supported = doc.get("token_endpoint_auth_methods_supported")
    if isinstance(supported, list) and supported:
        return "none" in supported
    return (doc.get("token_endpoint_auth_method") or "none") == "none"


class WhatsAppOAuthProvider:
    """Implementación de OAuthAuthorizationServerProvider del SDK oficial de MCP."""

    def __init__(self, db: Database, settings: Settings, owner: OwnerAuth):
        self.db = db
        self.settings = settings
        self.owner = owner
        self.pending: dict[str, PendingAuthorization] = {}
        self._cimd_cache: dict[str, tuple[float, OAuthClientInformationFull]] = {}

    # -- clientes ---------------------------------------------------------------
    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        if client_id.startswith("https://"):
            if not self.settings.allow_cimd:
                return None
            return await self._get_cimd_client(client_id)
        row = self.db.one("SELECT * FROM oauth_clients WHERE client_id=? AND revoked_at IS NULL", (client_id,))
        if not row:
            return None
        return OAuthClientInformationFull.model_validate_json(row["info_json"])

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        for uri in client_info.redirect_uris or []:
            if not _host_allowed(str(uri), self.settings.allowed_redirect_hosts):
                raise RegistrationError(
                    "invalid_redirect_uri", f"Dominio de redirección no permitido: {urlparse(str(uri)).hostname}"
                )
        self.db.execute(
            "INSERT INTO oauth_clients(client_id,info_json,source,created_at) VALUES(?,?,?,?)",
            (client_info.client_id, client_info.model_dump_json(), "dcr", time.time()),
        )
        self.db.audit("oauth", "client_registered", client_info.client_id)

    async def _get_cimd_client(self, url: str) -> OAuthClientInformationFull | None:
        cached = self._cimd_cache.get(url)
        if cached and time.time() - cached[0] < CIMD_CACHE_S:
            return cached[1]
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.hostname or not parsed.path or parsed.path == "/":
            return None
        if not await asyncio.to_thread(_is_public_host, parsed.hostname):
            log.warning("CIMD rechazado: host no público")
            return None
        try:
            async with httpx2.AsyncClient(timeout=5.0, follow_redirects=False) as client:
                resp = await client.get(
                    url, headers={"Accept": "application/json", "User-Agent": "whatsapp-mcp-oauth/1.0 (+CIMD)"}
                )
                if resp.status_code != 200 or len(resp.content) > CIMD_MAX_BYTES:
                    log.warning("CIMD rechazado: HTTP %s, %d bytes", resp.status_code, len(resp.content))
                    return None
                doc = resp.json()
        except Exception as exc:
            log.warning("No se pudo obtener el documento CIMD (%s)", type(exc).__name__)
            return None
        if not isinstance(doc, dict) or doc.get("client_id") != url:
            log.warning("CIMD rechazado: client_id del documento no coincide con la URL")
            return None
        if not _cimd_allows_public_client(doc):
            # Solo clientes públicos con PKCE; private_key_jwt no está implementado.
            log.warning("CIMD rechazado: el cliente no admite token_endpoint_auth_method=none")
            return None
        allowed_keys = set(OAuthClientInformationFull.model_fields) - {"client_secret", "client_secret_expires_at"}
        doc = {k: v for k, v in doc.items() if k in allowed_keys}
        doc["token_endpoint_auth_method"] = "none"
        # Los documentos CIMD (p. ej. ChatGPT) no declaran "scope": se habilitan todos los permisos
        # anunciados; el propietario decide en la pantalla de consentimiento qué concede.
        doc["scope"] = " ".join(ALL_SCOPES)
        try:
            info = OAuthClientInformationFull.model_validate(doc)
        except Exception as exc:
            log.warning("CIMD rechazado: documento no válido (%s)", type(exc).__name__)
            return None
        for uri in info.redirect_uris or []:
            if not _host_allowed(str(uri), self.settings.allowed_redirect_hosts):
                log.warning("CIMD rechazado: dominio de redirección no permitido (%s)", urlparse(str(uri)).hostname)
                return None
        self._cimd_cache[url] = (time.time(), info)
        return info

    # -- autorización ----------------------------------------------------------------
    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if not _host_allowed(str(params.redirect_uri), self.settings.allowed_redirect_hosts):
            raise AuthorizeError("invalid_request", "Dominio de redirección no permitido")
        if params.resource and params.resource.rstrip("/") not in (
            self.settings.mcp_url.rstrip("/"),
            self.settings.issuer.rstrip("/"),
        ):
            raise AuthorizeError("invalid_target", "Recurso desconocido")
        requested = params.scopes or [SCOPE_READ, SCOPE_SEND, SCOPE_OFFLINE]
        unknown = set(requested) - set(ALL_SCOPES)
        if unknown:
            raise AuthorizeError("invalid_scope", "Permisos desconocidos: " + ", ".join(sorted(unknown)))
        self._gc_pending()
        pending = PendingAuthorization(
            id=new_token(24),
            csrf=new_token(24),
            client_id=client.client_id,
            client_name=client.client_name or client.client_id,
            params=params,
            requested_scopes=requested,
        )
        self.pending[pending.id] = pending
        return f"{self.settings.issuer}/oauth/consent?rid={pending.id}"

    def _gc_pending(self) -> None:
        now = time.time()
        for key in [k for k, v in self.pending.items() if now - v.created_at > PENDING_TTL_S]:
            self.pending.pop(key, None)

    def issue_code(self, pending: PendingAuthorization, scopes: list[str]) -> str:
        code = new_token(32)
        self.db.execute(
            "INSERT INTO oauth_codes(code_hash,client_id,scopes,redirect_uri,redirect_explicit,code_challenge,resource,subject,expires_at)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (
                self.db.cipher.token_hash(code),
                pending.client_id,
                " ".join(scopes),
                str(pending.params.redirect_uri),
                int(pending.params.redirect_uri_provided_explicitly),
                pending.params.code_challenge,
                pending.params.resource,
                OWNER_SUBJECT,
                time.time() + CODE_TTL_S,
            ),
        )
        self.db.audit("owner", "authorization_granted", pending.client_id + " " + " ".join(scopes))
        return code

    async def load_authorization_code(self, client: OAuthClientInformationFull, authorization_code: str):
        row = self.db.one("SELECT * FROM oauth_codes WHERE code_hash=?", (self.db.cipher.token_hash(authorization_code),))
        if not row or row["client_id"] != client.client_id or row["expires_at"] < time.time():
            return None
        if row["used"]:
            # Reutilización de código: posible ataque de repetición. Se revocan los tokens emitidos.
            self._revoke_family(f"code:{row['code_hash']}")
            return None
        return AuthorizationCode(
            code=authorization_code,
            scopes=row["scopes"].split(),
            expires_at=row["expires_at"],
            client_id=row["client_id"],
            code_challenge=row["code_challenge"],
            redirect_uri=row["redirect_uri"],
            redirect_uri_provided_explicitly=bool(row["redirect_explicit"]),
            resource=row["resource"],
            subject=row["subject"],
        )

    async def exchange_authorization_code(self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode) -> OAuthToken:
        code_hash = self.db.cipher.token_hash(authorization_code.code)
        cur = self.db.execute("UPDATE oauth_codes SET used=1 WHERE code_hash=? AND used=0", (code_hash,))
        if cur.rowcount != 1:
            raise TokenError("invalid_grant", "Código ya utilizado")
        return self._issue_tokens(
            client.client_id, authorization_code.scopes, authorization_code.resource, family_id=f"code:{code_hash}"
        )

    def _issue_tokens(self, client_id: str, scopes: list[str], resource: str | None, family_id: str) -> OAuthToken:
        now = time.time()
        access = new_token(32)
        refresh = new_token(48)
        access_exp = now + self.settings.access_token_ttl_s
        refresh_exp = now + self.settings.refresh_token_ttl_s
        for token, kind, exp in ((access, "access", access_exp), (refresh, "refresh", refresh_exp)):
            self.db.execute(
                "INSERT INTO oauth_tokens(token_hash,kind,client_id,scopes,resource,subject,family_id,expires_at,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (self.db.cipher.token_hash(token), kind, client_id, " ".join(scopes), resource, OWNER_SUBJECT, family_id, exp, now),
            )
        return OAuthToken(
            access_token=access,
            token_type="Bearer",
            expires_in=self.settings.access_token_ttl_s,
            refresh_token=refresh,
            scope=" ".join(scopes),
        )

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str):
        row = self.db.one(
            "SELECT * FROM oauth_tokens WHERE token_hash=? AND kind='refresh'", (self.db.cipher.token_hash(refresh_token),)
        )
        if not row or row["client_id"] != client.client_id:
            return None
        if row["revoked"]:
            # Un refresh token ya rotado se ha vuelto a usar: se revoca toda la familia.
            self._revoke_family(row["family_id"])
            self.db.audit("oauth", "refresh_reuse_detected", row["client_id"])
            return None
        if row["expires_at"] and row["expires_at"] < time.time():
            return None
        return RefreshToken(
            token=refresh_token,
            client_id=row["client_id"],
            scopes=row["scopes"].split(),
            expires_at=int(row["expires_at"]) if row["expires_at"] else None,
            resource=row["resource"],
            subject=row["subject"],
        )

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]) -> OAuthToken:
        token_hash = self.db.cipher.token_hash(refresh_token.token)
        row = self.db.one("SELECT family_id FROM oauth_tokens WHERE token_hash=?", (token_hash,))
        cur = self.db.execute("UPDATE oauth_tokens SET revoked=1 WHERE token_hash=? AND revoked=0", (token_hash,))
        if cur.rowcount != 1 or row is None:
            raise TokenError("invalid_grant", "Refresh token no válido")
        new_scopes = scopes or refresh_token.scopes
        if not set(new_scopes).issubset(refresh_token.scopes):
            raise TokenError("invalid_scope", "No se pueden ampliar los permisos")
        return self._issue_tokens(client.client_id, new_scopes, refresh_token.resource, family_id=row["family_id"])

    async def load_access_token(self, token: str) -> AccessToken | None:
        row = self.db.one(
            "SELECT * FROM oauth_tokens WHERE token_hash=? AND kind='access' AND revoked=0", (self.db.cipher.token_hash(token),)
        )
        if not row or (row["expires_at"] and row["expires_at"] < time.time()):
            return None
        client = self.db.one("SELECT revoked_at FROM oauth_clients WHERE client_id=?", (row["client_id"],))
        if client is not None and client["revoked_at"] is not None:
            return None
        return AccessToken(
            token=token,
            client_id=row["client_id"],
            scopes=row["scopes"].split(),
            expires_at=int(row["expires_at"]) if row["expires_at"] else None,
            resource=row["resource"],
            subject=row["subject"],
            claims={"iss": self.settings.issuer},
        )

    async def revoke_token(self, token) -> None:
        row = self.db.one("SELECT family_id FROM oauth_tokens WHERE token_hash=?", (self.db.cipher.token_hash(token.token),))
        if row:
            self._revoke_family(row["family_id"])

    def _revoke_family(self, family_id: str) -> None:
        self.db.execute("UPDATE oauth_tokens SET revoked=1 WHERE family_id=?", (family_id,))

    def revoke_client(self, client_id: str) -> int:
        self.db.execute("UPDATE oauth_clients SET revoked_at=? WHERE client_id=?", (time.time(), client_id))
        cur = self.db.execute("UPDATE oauth_tokens SET revoked=1 WHERE client_id=?", (client_id,))
        self.db.audit("admin", "client_revoked", client_id)
        return cur.rowcount

    def list_grants(self) -> list[dict]:
        rows = self.db.query(
            "SELECT client_id, scopes, MAX(created_at) AS last, SUM(CASE WHEN revoked=0 AND (expires_at IS NULL OR expires_at>?) THEN 1 ELSE 0 END) AS active"
            " FROM oauth_tokens GROUP BY client_id, scopes ORDER BY last DESC",
            (time.time(),),
        )
        return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Metadatos y página de consentimiento
# ---------------------------------------------------------------------------


def authorization_server_metadata(settings: Settings) -> dict:
    base = settings.issuer
    return {
        "issuer": base,
        "authorization_endpoint": base + "/authorize",
        "token_endpoint": base + "/token",
        "registration_endpoint": base + "/register",
        "revocation_endpoint": base + "/revoke",
        "scopes_supported": ALL_SCOPES,
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "token_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
        "revocation_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
        "code_challenge_methods_supported": ["S256"],
        "client_id_metadata_document_supported": settings.allow_cimd,
        "authorization_response_iss_parameter_supported": True,
        "service_documentation": "https://github.com/gusanete7525/whatsapp-mcp",
    }


def protected_resource_metadata(settings: Settings) -> dict:
    return {
        "resource": settings.mcp_url,
        "authorization_servers": [settings.issuer],
        "scopes_supported": ALL_SCOPES,
        "bearer_methods_supported": ["header"],
        "resource_name": "WhatsApp MCP (Gusansoft)",
    }


_PAGE = """<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>Autorizar acceso a WhatsApp MCP</title>
<style>
body{{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#f4f6f5;color:#1b1f1d;margin:0;padding:16px}}
main{{max-width:460px;margin:24px auto;background:#fff;border-radius:14px;padding:24px;box-shadow:0 2px 12px rgba(0,0,0,.08)}}
h1{{font-size:1.25rem;margin:0 0 8px}} p{{line-height:1.45}} .muted{{color:#5b6460;font-size:.9rem}}
label{{display:block;margin:10px 0}} input[type=password]{{width:100%;padding:10px;font-size:1rem;border:1px solid #c7cfcb;border-radius:8px;box-sizing:border-box}}
.row{{display:flex;gap:10px;margin-top:18px}} button{{flex:1;padding:12px;font-size:1rem;border-radius:8px;border:0;cursor:pointer}}
.ok{{background:#128c4b;color:#fff}} .no{{background:#e6e9e7;color:#1b1f1d}} .err{{background:#fdecea;color:#8a1c12;padding:10px;border-radius:8px}}
code{{background:#eef1ef;padding:2px 5px;border-radius:5px;word-break:break-all}}
@media (prefers-color-scheme:dark){{body{{background:#121614;color:#e7ece9}} main{{background:#1c221f}} .no{{background:#2a322e;color:#e7ece9}} code{{background:#2a322e}} input[type=password]{{background:#121614;color:#e7ece9;border-color:#3a443f}}}}
</style></head><body><main>
<h1>Autorizar acceso a tu WhatsApp</h1>
<p><strong>{client_name}</strong> quiere conectarse a WhatsApp MCP.</p>
<p class="muted">Volverá a: <code>{redirect_host}</code></p>
{error}
<form method="post" action="/oauth/consent">
<input type="hidden" name="rid" value="{rid}"><input type="hidden" name="csrf" value="{csrf}">
{scope_inputs}
<label>Contraseña del propietario<input type="password" name="password" autocomplete="current-password" required autofocus></label>
<div class="row"><button class="no" name="decision" value="deny" formnovalidate>Rechazar</button>
<button class="ok" name="decision" value="allow">Autorizar</button></div>
</form>
<p class="muted">Ningún envío se hará sin una confirmación adicional del mensaje exacto.</p>
</main></body></html>"""


def _render_consent(pending: PendingAuthorization, error: str | None = None) -> HTMLResponse:
    inputs = []
    for scope in pending.requested_scopes:
        label = SCOPE_LABELS.get(scope, scope)
        inputs.append(
            f'<label><input type="checkbox" name="scope" value="{html.escape(scope)}" checked> {html.escape(label)}</label>'
        )
    body = _PAGE.format(
        client_name=html.escape(pending.client_name),
        redirect_host=html.escape(urlparse(str(pending.params.redirect_uri)).hostname or ""),
        rid=html.escape(pending.id),
        csrf=html.escape(pending.csrf),
        scope_inputs="\n".join(inputs),
        error=f'<p class="err">{html.escape(error)}</p>' if error else "",
    )
    return HTMLResponse(
        body,
        headers={
            "Cache-Control": "no-store",
            "X-Frame-Options": "DENY",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self' https: http://localhost:* http://127.0.0.1:*; frame-ancestors 'none'",
        },
    )


class ConsentRoutes:
    def __init__(self, provider: WhatsAppOAuthProvider, limiter: RateLimiter, settings: Settings):
        self.provider = provider
        self.limiter = limiter
        self.settings = settings

    async def get(self, request: Request) -> Response:
        pending = self.provider.pending.get(request.query_params.get("rid", ""))
        if not pending:
            return HTMLResponse("<p>Solicitud caducada o no válida. Vuelve a conectar desde el asistente.</p>", status_code=400)
        if not self.provider.owner.is_configured():
            return HTMLResponse(
                "<p>El servidor aún no tiene contraseña de propietario. Ejecuta <code>whatsapp-mcp-admin set-password</code>.</p>",
                status_code=503,
            )
        return _render_consent(pending)

    async def post(self, request: Request) -> Response:
        form = await request.form()
        pending = self.provider.pending.get(str(form.get("rid", "")))
        if not pending or not secrets.compare_digest(str(form.get("csrf", "")), pending.csrf):
            return HTMLResponse("<p>Solicitud caducada o no válida.</p>", status_code=400)
        redirect = str(pending.params.redirect_uri)
        if form.get("decision") != "allow":
            self.provider.pending.pop(pending.id, None)
            return RedirectResponse(
                construct_redirect_uri(redirect, error="access_denied", state=pending.params.state, iss=self.settings.issuer),
                status_code=302,
            )
        wait = self.provider.owner.locked_for()
        if wait > 0:
            return _render_consent(pending, f"Demasiados intentos. Espera {int(wait // 60) + 1} minutos.")
        if not self.provider.owner.check(str(form.get("password", ""))):
            return _render_consent(pending, "Contraseña incorrecta.")
        chosen = [s for s in form.getlist("scope") if s in pending.requested_scopes]
        if not ({SCOPE_READ, SCOPE_SEND} & set(chosen)):
            return _render_consent(pending, "Marca al menos lectura o envío.")
        if SCOPE_OFFLINE in pending.requested_scopes and SCOPE_OFFLINE not in chosen:
            pass  # sin offline_access igualmente se emite refresh token; solo se informa al usuario
        self.provider.pending.pop(pending.id, None)
        code = self.provider.issue_code(pending, chosen)
        return RedirectResponse(
            construct_redirect_uri(redirect, code=code, state=pending.params.state, iss=self.settings.issuer),
            status_code=302,
        )


def metadata_response(data: dict) -> JSONResponse:
    return JSONResponse(data, headers={"Cache-Control": "public, max-age=3600", "Access-Control-Allow-Origin": "*"})
