"""Flujo de respuestas: preparar → autorizar → enviar al móvil → resultado real.

Estados:
  pending_authorization  Pendiente de autorización (en el asistente o en el móvil).
  authorized             Autorizado; aún no entregado al móvil.
  sent_to_device         Entregado al puente Android; esperando resultado.
  reply_action_executed  El móvil ejecutó la acción de respuesta de la notificación de WhatsApp.
  delivery_confirmed     Entrega confirmada. Solo con evidencia; hoy no existe ninguna interfaz
                         autorizada que la proporcione, así que este estado no se alcanza.
  error                  Error (detalle en `detail`).
  cancelled              Cancelado por el usuario.
  expired                La autorización caducó sin usarse.

La autorización está ligada al texto exacto (SHA-256), caduca y es de un solo uso.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import secrets
import time
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field

from .config import Settings
from .crypto import sha256_hex
from .db import Database, Reply
from .devices import DeviceHub
from mcp.server.elicitation import AcceptedElicitation, CancelledElicitation, DeclinedElicitation

log = logging.getLogger("whatsapp_mcp.replies")

TERMINAL = {"reply_action_executed", "delivery_confirmed", "error", "cancelled", "expired"}
STATUS_TEXT = {
    "pending_authorization": "Pendiente de autorización",
    "authorized": "Autorizado, pendiente de entregar al móvil",
    "sent_to_device": "Enviado al dispositivo, esperando resultado",
    "reply_action_executed": "Acción de respuesta ejecutada en el móvil (WhatsApp aceptó la respuesta de la notificación)",
    "delivery_confirmed": "Entrega confirmada",
    "error": "Error",
    "cancelled": "Cancelado",
    "expired": "Autorización caducada",
}
DETAIL_TEXT = {
    "awaiting_user": "Muestra al usuario destinatario y texto y espera su confirmación explícita.",
    "awaiting_device_confirmation": "Esperando a que el usuario confirme en la notificación del móvil.",
    "device_offline": "El móvil no está conectado al servidor.",
    "no_reply_action": "No hay ninguna notificación activa de WhatsApp con botón de responder para esta conversación. "
    "El usuario debe abrir WhatsApp y enviarlo manualmente.",
    "text_mismatch": "El texto no coincide exactamente con el preparado.",
    "declined_on_device": "El usuario rechazó el envío en el móvil.",
    "declined_in_assistant": "El usuario rechazó el envío en el asistente.",
    "invalid_code": "Código de confirmación incorrecto.",
}

MAX_REPLY_LEN = 4000


class SendConfirmation(BaseModel):
    confirmar: bool = Field(description="Marca para enviar exactamente este mensaje a este destinatario")


class ReplyError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class PreparedReply:
    reply: Reply
    created: bool
    confirmation_code: str | None


class ReplyService:
    def __init__(self, db: Database, settings: Settings, hub: DeviceHub):
        self.db = db
        self.settings = settings
        self.hub = hub
        self._events: dict[str, asyncio.Event] = {}
        hub.replies = self

    # -- utilidades ------------------------------------------------------------------
    def _notify(self, reply_id: str) -> None:
        ev = self._events.get(reply_id)
        if ev:
            ev.set()

    async def wait_change(self, reply_id: str, from_status: str, timeout: float, from_detail: str | None = None) -> Reply | None:
        deadline = time.monotonic() + timeout
        while True:
            reply = self.db.get_reply(reply_id)
            if reply is None or reply.status != from_status or (from_detail is not None and reply.detail != from_detail):
                return reply
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return reply
            ev = self._events.setdefault(reply_id, asyncio.Event())
            ev.clear()
            try:
                await asyncio.wait_for(ev.wait(), timeout=remaining)
            except asyncio.TimeoutError:
                return self.db.get_reply(reply_id)

    def _set(self, reply_id: str, status: str, **kw: Any) -> bool:
        ok = self.db.update_reply(reply_id, status, **kw)
        if ok:
            self._notify(reply_id)
            log.info("respuesta %s -> %s", reply_id, status)
        return ok

    def describe(self, reply: Reply) -> dict[str, Any]:
        conv = self.db.get_conversation(reply.conversation_id)
        return {
            "reply_id": reply.id,
            "status": reply.status,
            "status_text": STATUS_TEXT.get(reply.status, reply.status),
            "detail": reply.detail,
            "detail_text": DETAIL_TEXT.get(reply.detail or "", reply.detail),
            "recipient": conv.title if conv else None,
            "conversation_id": reply.conversation_id,
            "is_group": conv.is_group if conv else None,
            "text": reply.text,
            "authorized_via": reply.authorized_via,
            "authorization_expires_at": reply.auth_expires_at,
            "evidence": reply.evidence,
            "delivery_confirmed": reply.status == "delivery_confirmed",
            "delivery_note": "WhatsApp no ofrece a otras apps confirmación de entrega (doble check). "
            "'reply_action_executed' significa que la acción de respuesta de la notificación se ejecutó, no que el destinatario lo haya recibido.",
            "history": self.db.reply_history(reply.id),
        }

    # -- preparar --------------------------------------------------------------------
    def prepare(self, client_id: str, conversation_id: str, text: str, idempotency_key: str | None) -> PreparedReply:
        text = (text or "").strip()
        if not text:
            raise ReplyError("empty_text", "El mensaje está vacío.")
        if len(text) > MAX_REPLY_LEN:
            raise ReplyError("text_too_long", f"El mensaje supera {MAX_REPLY_LEN} caracteres.")
        conv = self.db.get_conversation(conversation_id)
        if conv is None:
            raise ReplyError("unknown_conversation", "Conversación desconocida. Usa whatsapp_search_contacts.")
        device = self.db.get_device(conv.device_id)
        if device is None or device["revoked_at"] is not None:
            raise ReplyError("device_revoked", "El dispositivo de esa conversación está revocado.")
        if self.settings.send_requires_allowlist and not conv.allow_send:
            raise ReplyError(
                "recipient_not_authorized",
                "Este contacto no está en la lista de envío autorizada. El usuario puede autorizarlo en la app Android.",
            )
        since = time.time() - 3600
        if self.db.count_recent_sends(client_id, since) >= self.settings.rate_send_per_hour:
            raise ReplyError("rate_limited", "Se ha alcanzado el límite de envíos por hora.")
        text_hash = sha256_hex(text)
        key = idempotency_key or f"auto:{conversation_id}:{text_hash}:{int(time.time() // 600)}"
        code = None
        code_hash = None
        if self.settings.confirmation_mode == "assistant":
            code = f"{secrets.randbelow(10**6):06d}"
            code_hash = self.db.cipher.token_hash(f"{code}|{text_hash}|{conversation_id}")
        reply, created = self.db.create_reply(
            conversation_id,
            conv.device_id,
            client_id,
            key,
            text,
            text_hash,
            code_hash,
            time.time() + self.settings.reply_authorization_ttl_s,
            "pending_authorization",
        )
        if not created:
            if reply.text_sha256 != text_hash or reply.conversation_id != conversation_id:
                raise ReplyError(
                    "idempotency_conflict", "Esa clave de idempotencia ya se usó con otro mensaje o destinatario."
                )
            code = None  # nunca se vuelve a mostrar un código ya emitido
        else:
            self.db.update_reply(reply.id, "pending_authorization", detail="awaiting_user")
            reply = self.db.get_reply(reply.id)  # type: ignore[assignment]
            self.db.audit(client_id, "reply_prepared", reply.id)
        return PreparedReply(reply=reply, created=created, confirmation_code=code)

    # -- enviar ----------------------------------------------------------------------
    async def send(
        self, client_id: str, reply_id: str, text: str, confirmation_code: str | None, elicitation: Any = None
    ) -> Reply:
        reply = self.db.get_reply(reply_id)
        if reply is None or reply.client_id != client_id:
            raise ReplyError("unknown_reply", "Respuesta desconocida.")
        if reply.status != "pending_authorization":
            return reply  # Idempotente: nunca se reenvía una respuesta ya autorizada o terminada.
        if time.time() > reply.auth_expires_at:
            self._set(reply.id, "expired", expect=["pending_authorization"], detail=None)
            return self.db.get_reply(reply.id)  # type: ignore[return-value]
        if not hmac.compare_digest(sha256_hex((text or "").strip()), reply.text_sha256):
            raise ReplyError("text_mismatch", DETAIL_TEXT["text_mismatch"] + " Prepara una respuesta nueva si ha cambiado.")
        conv = self.db.get_conversation(reply.conversation_id)
        if conv is None:
            raise ReplyError("unknown_conversation", "La conversación ya no existe.")
        if not conv.reply_available:
            raise ReplyError("no_reply_action", DETAIL_TEXT["no_reply_action"])
        if not self.hub.is_online(reply.device_id):
            raise ReplyError("device_offline", DETAIL_TEXT["device_offline"] + " Reintenta cuando vuelva a estar conectado.")

        mode = self.settings.confirmation_mode
        if mode == "assistant":
            expected = self.db.cipher.token_hash(f"{(confirmation_code or '').strip()}|{reply.text_sha256}|{reply.conversation_id}")
            if not reply.auth_code_hash or not hmac.compare_digest(expected, reply.auth_code_hash):
                raise ReplyError("invalid_code", DETAIL_TEXT["invalid_code"])
            return await self._authorize_and_dispatch(reply.id, "assistant_code")

        if mode == "elicitation_or_device" and elicitation is not None:
            # Respuesta del usuario en el propio cliente MCP (formulario de elicitación).
            if isinstance(elicitation, AcceptedElicitation) and isinstance(elicitation.data, SendConfirmation):
                if elicitation.data.confirmar:
                    return await self._authorize_and_dispatch(reply.id, "elicitation")
                self._set(reply.id, "cancelled", expect=["pending_authorization"], detail="declined_in_assistant")
                return self.db.get_reply(reply.id)  # type: ignore[return-value]
            if isinstance(elicitation, (DeclinedElicitation, CancelledElicitation)):
                self._set(reply.id, "cancelled", expect=["pending_authorization"], detail="declined_in_assistant")
                return self.db.get_reply(reply.id)  # type: ignore[return-value]
            # Sin elicitación disponible: se confirma en el móvil.

        return await self._request_device_confirmation(reply, conv.title)

    def elicitation_request(self, client_id: str | None, reply_id: str, text: str) -> tuple[str, Reply] | None:
        """Devuelve el mensaje a mostrar si procede pedir confirmación en el cliente MCP."""
        if self.settings.confirmation_mode != "elicitation_or_device":
            return None
        reply = self.db.get_reply(reply_id)
        if reply is None or reply.client_id != client_id or reply.status != "pending_authorization":
            return None
        if time.time() > reply.auth_expires_at or not hmac.compare_digest(sha256_hex((text or "").strip()), reply.text_sha256):
            return None
        conv = self.db.get_conversation(reply.conversation_id)
        if conv is None or not conv.reply_available or not self.hub.is_online(reply.device_id):
            return None
        kind = "al grupo" if conv.is_group else "a"
        return f"¿Enviar este WhatsApp {kind} «{conv.title}»?\n\n«{reply.text}»", reply

    async def _request_device_confirmation(self, reply: Reply, title: str) -> Reply:
        self.db.update_reply(reply.id, "pending_authorization", detail="awaiting_device_confirmation")
        self._notify(reply.id)
        await self.hub.send(
            reply.device_id,
            {
                "type": "confirm_request",
                "reply_id": reply.id,
                "recipient": title,
                "text": reply.text,
                "text_sha256": reply.text_sha256,
                "expires_at": reply.auth_expires_at,
            },
        )
        updated = await self.wait_change(
            reply.id, "pending_authorization", self.settings.device_confirmation_wait_s, from_detail="awaiting_device_confirmation"
        )
        if updated and updated.status == "authorized":
            updated = await self.wait_change(reply.id, "authorized", 5)
        if updated and updated.status == "sent_to_device":
            updated = await self.wait_change(reply.id, "sent_to_device", 15)
        return updated or reply

    async def _authorize_and_dispatch(self, reply_id: str, via: str) -> Reply:
        if not self._set(reply_id, "authorized", expect=["pending_authorization"], authorized_via=via, consume_auth=True, detail=None):
            return self.db.get_reply(reply_id)  # type: ignore[return-value]
        self.db.audit(via, "reply_authorized", reply_id)
        await self._dispatch(reply_id)
        reply = await self.wait_change(reply_id, "sent_to_device", 15)
        return reply  # type: ignore[return-value]

    async def _dispatch(self, reply_id: str) -> None:
        reply = self.db.get_reply(reply_id)
        if reply is None or reply.status not in ("authorized", "sent_to_device"):
            return
        conv = self.db.get_conversation(reply.conversation_id)
        if conv is None:
            self._set(reply_id, "error", detail="unknown_conversation")
            return
        sent = await self.hub.send(
            reply.device_id,
            {
                "type": "send_reply",
                "reply_id": reply.id,
                "conversation_key": conv.key,
                "text": reply.text,
                "text_sha256": reply.text_sha256,
            },
        )
        if sent and reply.status == "authorized":
            self._set(reply_id, "sent_to_device", expect=["authorized"])

    # -- cancelar --------------------------------------------------------------------
    async def cancel(self, client_id: str, reply_id: str) -> Reply:
        reply = self.db.get_reply(reply_id)
        if reply is None or reply.client_id != client_id:
            raise ReplyError("unknown_reply", "Respuesta desconocida.")
        if reply.status in ("pending_authorization", "authorized"):
            self._set(reply.id, "cancelled", expect=["pending_authorization", "authorized"], detail="cancelled_by_user")
            await self.hub.send(reply.device_id, {"type": "cancel_reply", "reply_id": reply.id})
        elif reply.status == "sent_to_device":
            # Puede que ya se haya ejecutado; el móvil decidirá y comunicará el resultado real.
            await self.hub.send(reply.device_id, {"type": "cancel_reply", "reply_id": reply.id})
            await self.wait_change(reply.id, "sent_to_device", 8)
        self.db.audit(client_id, "reply_cancel_requested", reply_id)
        return self.db.get_reply(reply.id)  # type: ignore[return-value]

    # -- eventos del móvil -------------------------------------------------------------
    async def on_device_confirmation(self, device_id: str, reply_id: str, approved: bool, text_sha256: str) -> None:
        reply = self.db.get_reply(reply_id)
        if reply is None or reply.device_id != device_id or reply.status != "pending_authorization":
            return
        if time.time() > reply.auth_expires_at:
            self._set(reply_id, "expired", expect=["pending_authorization"])
            return
        if not approved:
            self._set(reply_id, "cancelled", expect=["pending_authorization"], detail="declined_on_device")
            return
        if not hmac.compare_digest(text_sha256, reply.text_sha256):
            self._set(reply_id, "error", expect=["pending_authorization"], detail="text_mismatch")
            return
        await self._authorize_and_dispatch(reply_id, "device")

    async def on_device_result(self, device_id: str, reply_id: str, outcome: str, detail: str | None) -> None:
        reply = self.db.get_reply(reply_id)
        if reply is None or reply.device_id != device_id:
            return
        if reply.status not in ("sent_to_device", "authorized"):
            return
        if outcome == "executed":
            self._set(reply_id, "reply_action_executed", detail=detail)
        elif outcome == "cancelled":
            self._set(reply_id, "cancelled", detail="cancelled_before_execution")
        elif outcome == "no_reply_action":
            self._set(reply_id, "error", detail="no_reply_action")
        else:
            self._set(reply_id, "error", detail=(detail or outcome or "device_error")[:200])
        self.db.audit("device", f"reply_{outcome}"[:40], reply_id)

    async def on_self_messages_seen(self, conv_id: str, texts: list[str]) -> None:
        hashes = {sha256_hex(t.strip()) for t in texts}
        for reply in self.db.replies_in_status(["reply_action_executed"]):
            if reply.conversation_id == conv_id and reply.text_sha256 in hashes and not reply.evidence:
                self.db.update_reply(
                    reply.id,
                    "reply_action_executed",
                    evidence="WhatsApp actualizó la notificación mostrando la respuesta como enviada por ti",
                )
                self._notify(reply.id)

    async def on_device_connected(self, device_id: str) -> None:
        now = time.time()
        for reply in self.db.replies_in_status(["pending_authorization", "authorized", "sent_to_device"], device_id):
            if reply.status == "pending_authorization":
                if reply.detail == "awaiting_device_confirmation" and now < reply.auth_expires_at:
                    conv = self.db.get_conversation(reply.conversation_id)
                    await self.hub.send(
                        device_id,
                        {
                            "type": "confirm_request",
                            "reply_id": reply.id,
                            "recipient": conv.title if conv else "",
                            "text": reply.text,
                            "text_sha256": reply.text_sha256,
                            "expires_at": reply.auth_expires_at,
                        },
                    )
            else:
                # El móvil guarda los identificadores ya ejecutados y no repite el envío.
                await self._dispatch(reply.id)

    async def expiry_sweeper(self) -> None:
        while True:
            await asyncio.sleep(15)
            now = time.time()
            for reply in self.db.replies_in_status(["pending_authorization"]):
                if now > reply.auth_expires_at:
                    self._set(reply.id, "expired", expect=["pending_authorization"])
                    await self.hub.send(reply.device_id, {"type": "cancel_reply", "reply_id": reply.id})
            for reply in self.db.replies_in_status(["authorized"]):
                if now > reply.auth_expires_at + 600:
                    self._set(reply.id, "error", expect=["authorized"], detail="device_offline")
