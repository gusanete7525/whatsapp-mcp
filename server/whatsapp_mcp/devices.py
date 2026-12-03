"""Emparejamiento y canal seguro con el puente Android.

El móvil abre una conexión WebSocket saliente (wss://…/device/ws). El servidor envía
un reto aleatorio y el móvil lo firma con una clave EC P-256 que nunca sale del
Android Keystore. Así no hay contraseñas ni tokens reutilizables en el dispositivo.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
import time
from typing import TYPE_CHECKING, Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.websockets import WebSocket, WebSocketDisconnect, WebSocketState

from .config import Settings
from .crypto import load_device_public_key, verify_device_signature
from .db import Database

if TYPE_CHECKING:
    from .replies import ReplyService

log = logging.getLogger("whatsapp_mcp.devices")

PAIRING_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
PAIRING_TTL_S = 600
WHATSAPP_PACKAGES = {"com.whatsapp", "com.whatsapp.w4b"}
MAX_TEXT = 4000
MAX_EVENT_BYTES = 256 * 1024
PROTOCOL_VERSION = 1


def create_pairing_code(db: Database, name: str) -> str:
    code = "".join(secrets.choice(PAIRING_ALPHABET) for _ in range(10))
    db.execute(
        "INSERT INTO pairing_codes(code_hash,name,expires_at) VALUES(?,?,?)",
        (db.cipher.token_hash(code), name, time.time() + PAIRING_TTL_S),
    )
    db.audit("admin", "pairing_code_created")
    return code


def pairing_link(server: str, code: str) -> str:
    """Enlace que abre la app y rellena servidor y código (la app pide confirmar antes de vincular)."""
    from urllib.parse import urlencode

    return "wmcp://pair?" + urlencode({"server": server, "code": code})


def _normalize_code(code: str) -> str:
    return "".join(ch for ch in code.upper() if ch.isalnum())


def message_dedupe_hash(device_id: str, conv_key: str, sender: str | None, ts_ms: int, text: str | None) -> str:
    raw = json.dumps([device_id, conv_key, sender or "", int(ts_ms), text or ""], ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _clean(text: Any, limit: int = MAX_TEXT) -> str | None:
    if text is None:
        return None
    return str(text)[:limit]


class DeviceHub:
    def __init__(self, db: Database, settings: Settings):
        self.db = db
        self.settings = settings
        self.connections: dict[str, WebSocket] = {}
        self.replies: ReplyService | None = None
        self._send_locks: dict[str, asyncio.Lock] = {}
        self.connected_since: dict[str, float] = {}

    # -- API para el resto del servidor --------------------------------------------
    def is_online(self, device_id: str) -> bool:
        ws = self.connections.get(device_id)
        return ws is not None and ws.application_state == WebSocketState.CONNECTED

    def active_device_ids(self) -> list[str]:
        return [r["id"] for r in self.db.query("SELECT id FROM devices WHERE revoked_at IS NULL ORDER BY created_at")]

    async def send(self, device_id: str, message: dict[str, Any]) -> bool:
        ws = self.connections.get(device_id)
        if ws is None:
            return False
        lock = self._send_locks.setdefault(device_id, asyncio.Lock())
        try:
            async with lock:
                await ws.send_text(json.dumps(message, ensure_ascii=False))
            return True
        except Exception:
            log.info("Fallo al enviar al dispositivo %s", device_id)
            self.connections.pop(device_id, None)
            return False

    async def disconnect(self, device_id: str, reason: str) -> None:
        ws = self.connections.pop(device_id, None)
        if ws is not None:
            try:
                await ws.send_text(json.dumps({"type": "revoked", "reason": reason}))
                await ws.close(code=4003)
            except Exception:
                pass

    async def revocation_watchdog(self) -> None:
        """Cierra en pocos segundos las conexiones de dispositivos revocados (p. ej. desde la CLI)."""
        while True:
            await asyncio.sleep(3)
            for device_id in list(self.connections):
                row = self.db.get_device(device_id)
                if row is None or row["revoked_at"] is not None:
                    await self.disconnect(device_id, "revoked")

    # -- HTTP: emparejamiento ---------------------------------------------------------
    async def pair(self, request: Request) -> JSONResponse:
        try:
            body = await request.json()
            code = _normalize_code(str(body["code"]))
            name = str(body.get("name") or "Android")[:80]
            public_key = str(body["public_key"])
            load_device_public_key(public_key)
        except Exception:
            return JSONResponse({"error": "invalid_request"}, status_code=400)
        code_hash = self.db.cipher.token_hash(code)
        with self.db.transaction():
            row = self.db.one("SELECT * FROM pairing_codes WHERE code_hash=?", (code_hash,))
            if not row or row["used"] or row["expires_at"] < time.time():
                self.db.audit("device", "pairing_failed")
                return JSONResponse({"error": "invalid_code", "error_description": "Código no válido o caducado"}, status_code=403)
            self.db.execute("UPDATE pairing_codes SET used=1 WHERE code_hash=?", (code_hash,))
            device_id = self.db.add_device(name or row["name"], public_key)
        self.db.audit("device", "paired", device_id)
        return JSONResponse({"device_id": device_id, "server": self.settings.issuer, "protocol": PROTOCOL_VERSION})

    # -- WebSocket ---------------------------------------------------------------------
    async def websocket(self, ws: WebSocket) -> None:
        await ws.accept()
        nonce = secrets.token_urlsafe(32)
        device_id: str | None = None
        try:
            await ws.send_text(json.dumps({"type": "challenge", "nonce": nonce, "protocol": PROTOCOL_VERSION}))
            auth = json.loads(await asyncio.wait_for(ws.receive_text(), timeout=15))
            if auth.get("type") != "auth":
                await ws.close(code=4001)
                return
            device_id = str(auth.get("device_id", ""))
            row = self.db.get_device(device_id)
            message = f"whatsapp-mcp-ws|{nonce}|{device_id}".encode()
            if (
                row is None
                or row["revoked_at"] is not None
                or not verify_device_signature(row["public_key"], message, str(auth.get("signature", "")))
            ):
                self.db.audit("device", "ws_auth_failed", device_id if row else None)
                await ws.send_text(json.dumps({"type": "auth_failed"}))
                await ws.close(code=4003)
                return
            old = self.connections.get(device_id)
            if old is not None:
                try:
                    await old.close(code=4000)
                except Exception:
                    pass
            self.connections[device_id] = ws
            self.connected_since[device_id] = time.time()
            self.db.touch_device(device_id)
            self.db.audit("device", "connected", device_id)
            await ws.send_text(json.dumps({"type": "ready", "device_id": device_id, "server_time": time.time()}))
            if self.replies:
                await self.replies.on_device_connected(device_id)
            while True:
                raw = await ws.receive_text()
                if len(raw) > MAX_EVENT_BYTES:
                    continue
                try:
                    event = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                await self._handle_event(device_id, event)
        except (WebSocketDisconnect, asyncio.TimeoutError):
            pass
        except Exception:
            log.exception("Error en la conexión del dispositivo")
        finally:
            if device_id and self.connections.get(device_id) is ws:
                self.connections.pop(device_id, None)
                self.db.audit("device", "disconnected", device_id)

    async def _handle_event(self, device_id: str, event: dict[str, Any]) -> None:
        row = self.db.get_device(device_id)
        if row is None or row["revoked_at"] is not None:
            await self.disconnect(device_id, "revoked")
            return
        self.db.touch_device(device_id)
        etype = event.get("type")
        event_id = str(event.get("event_id") or "")
        if etype == "pong":
            return
        if event_id:
            if self.db.seen_event(event_id, device_id):
                await self.send(device_id, {"type": "ack", "event_id": event_id, "duplicate": True})
                return
        handler = {
            "notification": self._on_notification,
            "notification_removed": self._on_notification_removed,
            "active_notifications": self._on_active_snapshot,
            "reply_result": self._on_reply_result,
            "confirmation": self._on_confirmation,
            "status": self._on_status,
            "contact_policy": self._on_contact_policy,
            "open_chat_result": self._on_open_chat_result,
        }.get(str(etype))
        if handler is not None:
            try:
                await handler(device_id, event)
            except Exception:
                log.exception("Error procesando evento %s", etype)
        if event_id:
            await self.send(device_id, {"type": "ack", "event_id": event_id})

    async def _on_notification(self, device_id: str, ev: dict[str, Any]) -> None:
        package = str(ev.get("package", ""))
        if package not in WHATSAPP_PACKAGES:
            return
        key = _clean(ev.get("conversation_key"), 300)
        title = _clean(ev.get("title"), 200) or "(sin nombre)"
        if not key:
            return
        conv = self.db.upsert_conversation(
            device_id,
            key,
            title,
            package,
            bool(ev.get("is_group")),
            ev.get("muted") if isinstance(ev.get("muted"), bool) else None,
            default_allow_read=self.settings.capture_policy == "all",
        )
        self.db.set_conversation_flags(
            conv.id, reply_available=bool(ev.get("has_reply_action")), notification_active=True
        )
        if not conv.allow_read:
            return  # Conversación no autorizada: no se guarda contenido.
        self_texts = []
        for msg in (ev.get("messages") or [])[:50]:
            ts = int(msg.get("timestamp_ms") or 0) or int(time.time() * 1000)
            sender = _clean(msg.get("sender"), 200)
            text = _clean(msg.get("text"))
            kind = msg.get("kind") if msg.get("kind") in ("text", "media", "system") else "text"
            is_self = bool(msg.get("is_self"))
            self.db.add_message(
                conv.id,
                message_dedupe_hash(device_id, key, sender, ts, text),
                sender,
                text,
                kind,
                is_self,
                ts / 1000.0,
            )
            if is_self and text:
                self_texts.append(text)
        if self_texts and self.replies:
            await self.replies.on_self_messages_seen(conv.id, self_texts)

    async def _on_notification_removed(self, device_id: str, ev: dict[str, Any]) -> None:
        key = _clean(ev.get("conversation_key"), 300)
        if not key:
            return
        conv = self.db.find_conversation_by_key(device_id, key)
        if conv:
            self.db.set_conversation_flags(conv.id, reply_available=False, notification_active=False)

    async def _on_active_snapshot(self, device_id: str, ev: dict[str, Any]) -> None:
        active: dict[str, bool] = {}
        for item in ev.get("items") or []:
            key = _clean(item.get("conversation_key"), 300)
            if key:
                active[self.db.cipher.lookup_hash(key, "conversations.key")] = bool(item.get("has_reply_action"))
        for row in self.db.query("SELECT id, key_hmac FROM conversations WHERE device_id=?", (device_id,)):
            if row["key_hmac"] in active:
                self.db.set_conversation_flags(row["id"], notification_active=True, reply_available=active[row["key_hmac"]])
            else:
                self.db.set_conversation_flags(row["id"], notification_active=False, reply_available=False)

    async def _on_reply_result(self, device_id: str, ev: dict[str, Any]) -> None:
        if self.replies:
            await self.replies.on_device_result(
                device_id, str(ev.get("reply_id", "")), str(ev.get("outcome", "")), _clean(ev.get("detail"), 300)
            )

    async def _on_confirmation(self, device_id: str, ev: dict[str, Any]) -> None:
        if self.replies:
            await self.replies.on_device_confirmation(
                device_id, str(ev.get("reply_id", "")), bool(ev.get("approved")), str(ev.get("text_sha256", ""))
            )

    async def _on_status(self, device_id: str, ev: dict[str, Any]) -> None:
        allowed = {
            "app_version",
            "android_sdk",
            "listener_enabled",
            "listener_connected",
            "notifications_permission",
            "battery_optimization_ignored",
            "whatsapp_installed",
            "whatsapp_business_installed",
            "screen_on",
            "queued_events",
        }
        status = {k: ev[k] for k in allowed if k in ev}
        status["reported_at"] = time.time()
        self.db.set_device_status(device_id, status)

    async def _on_contact_policy(self, device_id: str, ev: dict[str, Any]) -> None:
        key = _clean(ev.get("conversation_key"), 300)
        if not key:
            return
        conv = self.db.find_conversation_by_key(device_id, key)
        if not conv:
            return
        flags = {}
        if isinstance(ev.get("allow_read"), bool):
            flags["allow_read"] = ev["allow_read"]
        if isinstance(ev.get("allow_send"), bool):
            flags["allow_send"] = ev["allow_send"]
        self.db.set_conversation_flags(conv.id, **flags)
        if flags.get("allow_read") is False:
            self.db.wipe_conversation(conv.id)
        self.db.audit("device", "contact_policy_changed", conv.id)

    async def _on_open_chat_result(self, device_id: str, ev: dict[str, Any]) -> None:
        self.db.audit("device", "open_chat_" + str(ev.get("outcome", "unknown"))[:30], device_id)

    async def keepalive(self) -> None:
        while True:
            await asyncio.sleep(25)
            for device_id in list(self.connections):
                await self.send(device_id, {"type": "ping", "t": time.time()})

    def conversations_snapshot_for_device(self, device_id: str) -> list[dict[str, Any]]:
        out = []
        for conv in self.db.list_conversations():
            if conv.device_id == device_id:
                out.append(
                    {"conversation_key": conv.key, "title": conv.title, "allow_read": conv.allow_read, "allow_send": conv.allow_send}
                )
        return out
