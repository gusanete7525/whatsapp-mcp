"""Infraestructura de pruebas: servidor real (uvicorn) en un puerto libre, cliente MCP oficial
con OAuth completo y un simulador del puente Android que habla el mismo protocolo WebSocket."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import socket
import threading
import time
import uuid
from contextlib import asynccontextmanager
from urllib.parse import parse_qs, urlencode, urlparse

import httpx2
import pytest
import uvicorn
import websockets
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from mcp import Client
from mcp.client.auth.oauth2 import OAuthClientProvider
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import AuthorizationCodeResult, OAuthClientInformationFull, OAuthClientMetadata, OAuthToken

from whatsapp_mcp.app import build_app
from whatsapp_mcp.config import Settings
from whatsapp_mcp.devices import create_pairing_code

OWNER_PASSWORD = "contraseña-de-prueba-larga"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class LiveServer:
    def __init__(self, tmp_path, **overrides):
        port = _free_port()
        self.base = f"http://127.0.0.1:{port}"
        self.settings = Settings(
            public_url=self.base,
            host="127.0.0.1",
            port=port,
            db_path=str(tmp_path / "test.sqlite3"),
            data_key=os.urandom(32),
            device_confirmation_wait_s=3,
            trust_proxy_headers=False,
            rate_auth_per_min=1000,
            **overrides,
        )
        self.bundle = build_app(self.settings)
        self.bundle.owner.set_password(OWNER_PASSWORD)
        config = uvicorn.Config(self.bundle.app, host="127.0.0.1", port=port, log_level="warning", lifespan="on")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def start(self):
        self.thread.start()
        deadline = time.time() + 10
        while not self.server.started:
            if time.time() > deadline:
                raise RuntimeError("El servidor no arrancó")
            time.sleep(0.05)

    def stop(self):
        self.server.should_exit = True
        self.thread.join(timeout=10)

    @property
    def db(self):
        return self.bundle.db


@pytest.fixture
def server(tmp_path):
    srv = LiveServer(tmp_path)
    srv.start()
    yield srv
    srv.stop()


@pytest.fixture
def make_server(tmp_path):
    started = []

    def _make(**overrides):
        (tmp_path / f"s{len(started)}").mkdir()
        srv = LiveServer(tmp_path / f"s{len(started)}", **overrides)
        srv.start()
        started.append(srv)
        return srv

    yield _make
    for srv in started:
        srv.stop()


# ---------------------------------------------------------------------------
# OAuth con el cliente oficial del SDK
# ---------------------------------------------------------------------------


class MemoryStorage:
    def __init__(self):
        self.tokens: OAuthToken | None = None
        self.client_info: OAuthClientInformationFull | None = None

    async def get_tokens(self):
        return self.tokens

    async def set_tokens(self, tokens):
        self.tokens = tokens

    async def get_client_info(self):
        return self.client_info

    async def set_client_info(self, client_info):
        self.client_info = client_info


async def approve_consent(authorize_url: str, password: str = OWNER_PASSWORD, scopes: list[str] | None = None) -> str:
    """Simula al propietario: abre la URL de autorización, rellena la página de consentimiento y devuelve la redirección final."""
    async with httpx2.AsyncClient(follow_redirects=False) as http:
        r = await http.get(authorize_url)
        assert r.status_code == 302, r.text
        consent_url = r.headers["location"]
        r = await http.get(consent_url)
        assert r.status_code == 200
        rid = parse_qs(urlparse(consent_url).query)["rid"][0]
        csrf = r.text.split('name="csrf" value="')[1].split('"')[0]
        data = [("rid", rid), ("csrf", csrf), ("password", password), ("decision", "allow")]
        for s in scopes if scopes is not None else ["whatsapp.read", "whatsapp.send", "offline_access"]:
            data.append(("scope", s))
        r = await http.post(
            consent_url.split("?")[0],
            content=urlencode(data),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        return r.headers.get("location", "") if r.status_code == 302 else r.text


@asynccontextmanager
async def mcp_client(base: str, scopes: list[str] | None = None, storage: MemoryStorage | None = None, elicitation_callback=None):
    storage = storage or MemoryStorage()
    captured: dict[str, str] = {}

    async def redirect_handler(url: str) -> None:
        captured["redirect"] = await approve_consent(url, scopes=scopes)

    async def callback_handler():
        qs = parse_qs(urlparse(captured["redirect"]).query)
        return AuthorizationCodeResult(code=qs["code"][0], state=qs.get("state", [None])[0], iss=qs.get("iss", [None])[0])

    provider = OAuthClientProvider(
        server_url=base + "/mcp",
        client_metadata=OAuthClientMetadata(
            client_name="Cliente de prueba",
            redirect_uris=["http://localhost:9999/callback"],
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            token_endpoint_auth_method="none",
        ),
        storage=storage,
        redirect_handler=redirect_handler,
        callback_handler=callback_handler,
    )
    async with httpx2.AsyncClient(auth=provider, timeout=30) as http:
        async with Client(
            streamable_http_client(base + "/mcp", http_client=http), elicitation_callback=elicitation_callback
        ) as client:
            client.storage = storage  # type: ignore[attr-defined]
            yield client


def tool_json(result) -> dict:
    if result.is_error:
        raise AssertionError("Error de herramienta: " + result.content[0].text)
    if result.structured_content is not None:
        sc = result.structured_content
        return sc.get("result", sc) if isinstance(sc, dict) and set(sc) == {"result"} else sc
    return json.loads(result.content[0].text)


def tool_error(result) -> str:
    assert result.is_error, "Se esperaba un error"
    return result.content[0].text


# ---------------------------------------------------------------------------
# Simulador del puente Android
# ---------------------------------------------------------------------------


class FakeAndroid:
    def __init__(self, base: str, db):
        self.base = base
        self.db = db
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.device_id: str | None = None
        self.ws = None
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.acks: set[str] = set()
        self.executed: dict[str, str] = {}
        self.auto_confirm: bool | None = None
        self.reply_outcome = "executed"
        self._task = None

    @property
    def public_key_b64(self) -> str:
        der = self.key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        return base64.b64encode(der).decode()

    async def pair(self, name="Pixel de prueba"):
        code = create_pairing_code(self.db, name)
        async with httpx2.AsyncClient() as http:
            r = await http.post(self.base + "/device/pair", json={"code": code, "name": name, "public_key": self.public_key_b64})
            r.raise_for_status()
            self.device_id = r.json()["device_id"]
        return self.device_id

    async def connect(self):
        url = self.base.replace("http", "ws") + "/device/ws"
        self.ws = await websockets.connect(url)
        challenge = json.loads(await self.ws.recv())
        msg = f"whatsapp-mcp-ws|{challenge['nonce']}|{self.device_id}".encode()
        sig = base64.b64encode(self.key.sign(msg, ec.ECDSA(hashes.SHA256()))).decode()
        await self.ws.send(json.dumps({"type": "auth", "device_id": self.device_id, "signature": sig}))
        ready = json.loads(await self.ws.recv())
        if ready.get("type") != "ready":
            raise PermissionError(ready)
        self._task = asyncio.create_task(self._loop())
        await self.emit("status", listener_enabled=True, battery_optimization_ignored=True, app_version="test", android_sdk=36)

    async def _loop(self):
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                t = msg.get("type")
                if t == "ack":
                    self.acks.add(msg["event_id"])
                elif t == "ping":
                    await self.ws.send(json.dumps({"type": "pong"}))
                elif t == "confirm_request" and self.auto_confirm is not None:
                    await self.emit("confirmation", reply_id=msg["reply_id"], approved=self.auto_confirm, text_sha256=msg["text_sha256"])
                elif t == "send_reply":
                    if msg["reply_id"] in self.executed:
                        outcome = self.executed[msg["reply_id"]]
                    else:
                        outcome = self.reply_outcome
                        self.executed[msg["reply_id"]] = outcome
                    await self.emit("reply_result", reply_id=msg["reply_id"], outcome=outcome, detail=None)
                    await self.inbox.put(msg)
                else:
                    await self.inbox.put(msg)
        except websockets.ConnectionClosed:
            pass

    async def emit(self, type_: str, event_id: str | None = None, **fields):
        event_id = event_id or uuid.uuid4().hex
        await self.ws.send(json.dumps({"type": type_, "event_id": event_id, **fields}))
        for _ in range(100):
            if event_id in self.acks:
                return event_id
            await asyncio.sleep(0.02)
        return event_id

    async def notify(self, key: str, title: str, messages: list[tuple[str | None, str, int]], is_group=False, has_reply_action=True, event_id=None):
        return await self.emit(
            "notification",
            event_id=event_id,
            package="com.whatsapp",
            conversation_key=key,
            title=title,
            is_group=is_group,
            has_reply_action=has_reply_action,
            messages=[{"sender": s, "text": t, "timestamp_ms": ts, "is_self": s is None, "kind": "text"} for s, t, ts in messages],
        )

    async def next(self, type_: str, timeout=5.0):
        deadline = time.monotonic() + timeout
        while True:
            msg = await asyncio.wait_for(self.inbox.get(), timeout=max(0.01, deadline - time.monotonic()))
            if msg.get("type") == type_:
                return msg

    async def close(self):
        if self.ws:
            await self.ws.close()
        if self._task:
            self._task.cancel()


@pytest.fixture
async def android(server):
    dev = FakeAndroid(server.base, server.db)
    await dev.pair()
    await dev.connect()
    yield dev
    await dev.close()
