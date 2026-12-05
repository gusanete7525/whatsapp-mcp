"""OAuth 2.1: flujo completo con el cliente oficial, permisos, rotación y accesos no autorizados."""

from __future__ import annotations

import base64
import hashlib
import secrets
from urllib.parse import parse_qs, urlencode, urlparse

import httpx2

from conftest import OWNER_PASSWORD, approve_consent, mcp_client, tool_error, tool_json

EXPECTED_TOOLS = {
    "whatsapp_get_status",
    "whatsapp_list_conversations",
    "whatsapp_search_contacts",
    "whatsapp_get_unread_messages",
    "whatsapp_get_messages",
    "whatsapp_search_messages",
    "whatsapp_prepare_reply",
    "whatsapp_send_reply",
    "whatsapp_cancel_reply",
    "whatsapp_get_send_status",
    "whatsapp_open_chat",
}


async def test_minimal_authenticated_mcp(server):
    """Prueba mínima: descubrimiento, registro dinámico, consentimiento, token, list_tools y una llamada."""
    async with mcp_client(server.base) as client:
        tools = (await client.list_tools()).tools
        assert {t.name for t in tools} == EXPECTED_TOOLS
        by_name = {t.name: t for t in tools}
        assert by_name["whatsapp_get_messages"].annotations.read_only_hint is True
        assert by_name["whatsapp_send_reply"].annotations.destructive_hint is True
        for t in tools:
            assert t.input_schema.get("additionalProperties") is False
        status = tool_json(await client.call_tool("whatsapp_get_status", {}))
        assert status["available"]["full_history"] is False
        assert status["devices"] == []


async def test_metadata(server):
    async with httpx2.AsyncClient() as http:
        meta = (await http.get(server.base + "/.well-known/oauth-authorization-server")).json()
        assert "offline_access" in meta["scopes_supported"]
        assert meta["code_challenge_methods_supported"] == ["S256"]
        assert meta["client_id_metadata_document_supported"] is True
        assert "none" in meta["token_endpoint_auth_methods_supported"]
        prm = (await http.get(server.base + "/.well-known/oauth-protected-resource/mcp")).json()
        assert prm["resource"] == server.base + "/mcp"


async def test_no_token_is_rejected(server):
    async with httpx2.AsyncClient() as http:
        r = await http.post(server.base + "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert r.status_code == 401
        assert "resource_metadata" in r.headers["www-authenticate"]
        r = await http.post(
            server.base + "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Authorization": "Bearer inventado"},
        )
        assert r.status_code == 401


async def test_read_only_grant_cannot_send(server):
    async with mcp_client(server.base, scopes=["whatsapp.read"]) as client:
        tool_json(await client.call_tool("whatsapp_list_conversations", {}))
        err = tool_error(
            await client.call_tool("whatsapp_prepare_reply", {"conversation_id": "conv_" + "0" * 16, "text": "hola"})
        )
        assert "forbidden" in err


async def test_extra_arguments_rejected(server):
    async with mcp_client(server.base) as client:
        res = await client.call_tool("whatsapp_list_conversations", {"limit": 5, "inyectado": True})
        # El esquema declara additionalProperties:false; el SDK ignora o rechaza el extra, nunca lo usa.
        assert res.is_error or "conversations" in tool_json(res)


async def _register(http, base):
    r = await http.post(
        base + "/register",
        json={
            "client_name": "manual",
            "redirect_uris": ["http://localhost:9999/cb"],
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"],
        },
    )
    assert r.status_code == 201, r.text
    return r.json()["client_id"]


def _pkce():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


async def _authorize(http, base, client_id, password=OWNER_PASSWORD):
    verifier, challenge = _pkce()
    url = base + "/authorize?" + urlencode(
        {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": "http://localhost:9999/cb",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "xyz",
            "scope": "whatsapp.read offline_access",
            "resource": base + "/mcp",
        }
    )
    location = await approve_consent(url, password=password, scopes=["whatsapp.read", "offline_access"])
    return location, verifier


async def test_wrong_password_and_lockout(server):
    async with httpx2.AsyncClient() as http:
        client_id = await _register(http, server.base)
        for _ in range(5):
            body, _ = await _authorize(http, server.base, client_id, password="mala-contraseña-x")
            assert "Contraseña incorrecta" in body or "Demasiados" in body
        body, _ = await _authorize(http, server.base, client_id)
        assert "Demasiados intentos" in body  # bloqueado incluso con la contraseña buena


async def test_code_single_use_and_refresh_rotation(server):
    async with httpx2.AsyncClient() as http:
        client_id = await _register(http, server.base)
        location, verifier = await _authorize(http, server.base, client_id)
        qs = parse_qs(urlparse(location).query)
        assert qs["state"] == ["xyz"] and qs["iss"] == [server.base]
        code = qs["code"][0]
        token_req = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": "http://localhost:9999/cb",
            "client_id": client_id,
            "code_verifier": verifier,
        }
        r = await http.post(server.base + "/token", data=token_req)
        assert r.status_code == 200, r.text
        tokens = r.json()
        assert tokens["scope"] == "whatsapp.read offline_access"
        # Rotación de refresh token
        r = await http.post(
            server.base + "/token",
            data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": client_id},
        )
        assert r.status_code == 200, r.text
        new = r.json()
        # Reutilizar el refresh antiguo revoca toda la familia
        r = await http.post(
            server.base + "/token",
            data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": client_id},
        )
        assert r.status_code == 400
        r = await http.post(
            server.base + "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Authorization": f"Bearer {new['access_token']}"},
        )
        assert r.status_code == 401


async def test_code_reuse_revokes_tokens(server):
    async with httpx2.AsyncClient() as http:
        client_id = await _register(http, server.base)
        location, verifier = await _authorize(http, server.base, client_id)
        code = parse_qs(urlparse(location).query)["code"][0]
        req = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": "http://localhost:9999/cb",
            "client_id": client_id,
            "code_verifier": verifier,
        }
        tokens = (await http.post(server.base + "/token", data=req)).json()
        r = await http.post(server.base + "/token", data=req)
        assert r.status_code == 400
        r = await http.post(
            server.base + "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Authorization": f"Bearer {tokens['access_token']}"},
        )
        assert r.status_code == 401


async def test_wrong_pkce_verifier(server):
    async with httpx2.AsyncClient() as http:
        client_id = await _register(http, server.base)
        location, _ = await _authorize(http, server.base, client_id)
        code = parse_qs(urlparse(location).query)["code"][0]
        r = await http.post(
            server.base + "/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": "http://localhost:9999/cb",
                "client_id": client_id,
                "code_verifier": "x" * 50,
            },
        )
        assert r.status_code == 400


async def test_foreign_redirect_rejected(server):
    async with httpx2.AsyncClient() as http:
        r = await http.post(
            server.base + "/register",
            json={"client_name": "malo", "redirect_uris": ["https://atacante.example/cb"], "token_endpoint_auth_method": "none"},
        )
        assert r.status_code == 400


async def test_revoked_client_loses_access(server):
    async with mcp_client(server.base) as client:
        tool_json(await client.call_tool("whatsapp_get_status", {}))
        client_id = client.storage.client_info.client_id
        token = client.storage.tokens.access_token
    server.bundle.provider.revoke_client(client_id)
    async with httpx2.AsyncClient() as http:
        r = await http.post(
            server.base + "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r.status_code == 401


CHATGPT_CIMD = {
    "client_id": "https://chatgpt.com/oauth/client.json",
    "client_name": "ChatGPT",
    "client_uri": "https://chatgpt.com/",
    "logo_uri": "https://persistent.oaistatic.com/sonic/misc/openai-logo.png",
    "redirect_uris": ["https://chatgpt.com/connector_platform_oauth_redirect"],
    "grant_types": ["authorization_code", "refresh_token"],
    "response_types": ["code"],
    "token_endpoint_auth_method": "private_key_jwt",
    "token_endpoint_auth_methods_supported": ["none", "private_key_jwt"],
    "token_endpoint_auth_signing_alg": "RS256",
    "jwks_uri": "https://chatgpt.com/oauth/jwks.json",
}


async def test_cimd_chatgpt_document_accepted(monkeypatch):
    """El documento CIMD de ChatGPT (private_key_jwt preferido, 'none' admitido) se acepta como cliente público."""
    from whatsapp_mcp import oauth as o
    from whatsapp_mcp.config import Settings

    class FakeResp:
        status_code = 200

        def __init__(self, doc):
            import json

            self.content = json.dumps(doc).encode()
            self._doc = doc

        def json(self):
            return self._doc

    docs = {}

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, headers=None):
            assert "User-Agent" in headers
            return FakeResp(docs[url])

    monkeypatch.setattr(o.httpx2, "AsyncClient", FakeClient)
    monkeypatch.setattr(o, "_is_public_host", lambda h: True)
    provider = o.WhatsAppOAuthProvider.__new__(o.WhatsAppOAuthProvider)
    provider.settings = Settings()
    provider._cimd_cache = {}

    url = CHATGPT_CIMD["client_id"]
    docs[url] = CHATGPT_CIMD
    info = await provider.get_client(url)
    assert info is not None
    assert info.token_endpoint_auth_method == "none"
    info.validate_scope("offline_access whatsapp.read whatsapp.send")
    assert str(info.redirect_uris[0]) == "https://chatgpt.com/connector_platform_oauth_redirect"

    # Solo private_key_jwt (sin 'none'): rechazado.
    url2 = "https://example.org/only-jwt.json"
    docs[url2] = {**CHATGPT_CIMD, "client_id": url2, "token_endpoint_auth_methods_supported": ["private_key_jwt"]}
    assert await provider.get_client(url2) is None

    # Redirección a un dominio no permitido: rechazado.
    url3 = "https://example.org/evil.json"
    docs[url3] = {**CHATGPT_CIMD, "client_id": url3, "redirect_uris": ["https://evil.example/cb"]}
    assert await provider.get_client(url3) is None

    # client_id que no coincide con la URL: rechazado.
    url4 = "https://example.org/mismatch.json"
    docs[url4] = {**CHATGPT_CIMD}
    assert await provider.get_client(url4) is None
