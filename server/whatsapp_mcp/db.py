"""Persistencia SQLite con cifrado de campos sensibles.

Todo el contenido privado (texto de mensajes, nombres, títulos de conversación,
claves de conversación y textos de respuesta) se guarda cifrado con AES-256-GCM.
Los secretos (tokens, códigos) se guardan solo como HMAC.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .crypto import FieldCipher

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS kv (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS oauth_clients (
  client_id TEXT PRIMARY KEY,
  info_json TEXT NOT NULL,
  source TEXT NOT NULL,              -- dcr | cimd
  created_at REAL NOT NULL,
  revoked_at REAL
);

CREATE TABLE IF NOT EXISTS oauth_codes (
  code_hash TEXT PRIMARY KEY,
  client_id TEXT NOT NULL,
  scopes TEXT NOT NULL,
  redirect_uri TEXT NOT NULL,
  redirect_explicit INTEGER NOT NULL,
  code_challenge TEXT NOT NULL,
  resource TEXT,
  subject TEXT NOT NULL,
  expires_at REAL NOT NULL,
  used INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS oauth_tokens (
  token_hash TEXT PRIMARY KEY,
  kind TEXT NOT NULL,                -- access | refresh
  client_id TEXT NOT NULL,
  scopes TEXT NOT NULL,
  resource TEXT,
  subject TEXT NOT NULL,
  family_id TEXT NOT NULL,           -- grant: todos los tokens derivados de una autorización
  expires_at REAL,
  revoked INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tokens_family ON oauth_tokens(family_id);

CREATE TABLE IF NOT EXISTS devices (
  id TEXT PRIMARY KEY,
  name_enc BLOB NOT NULL,
  public_key TEXT NOT NULL,
  created_at REAL NOT NULL,
  last_seen_at REAL,
  revoked_at REAL,
  status_enc BLOB
);

CREATE TABLE IF NOT EXISTS pairing_codes (
  code_hash TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  expires_at REAL NOT NULL,
  used INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS conversations (
  id TEXT PRIMARY KEY,
  device_id TEXT NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
  key_hmac TEXT NOT NULL,
  key_enc BLOB NOT NULL,
  title_enc BLOB NOT NULL,
  app_package TEXT NOT NULL,
  is_group INTEGER NOT NULL DEFAULT 0,
  muted INTEGER,                     -- NULL = desconocido
  allow_read INTEGER NOT NULL DEFAULT 1,
  allow_send INTEGER NOT NULL DEFAULT 0,
  reply_available INTEGER NOT NULL DEFAULT 0,
  notification_active INTEGER NOT NULL DEFAULT 0,
  last_message_at REAL,
  created_at REAL NOT NULL,
  UNIQUE(device_id, key_hmac)
);

CREATE TABLE IF NOT EXISTS messages (
  id TEXT PRIMARY KEY,
  conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  dedupe_hash TEXT NOT NULL UNIQUE,
  sender_enc BLOB,
  text_enc BLOB,
  kind TEXT NOT NULL,                -- text | media | system
  is_self INTEGER NOT NULL DEFAULT 0,
  sent_at REAL NOT NULL,
  received_at REAL NOT NULL,
  read_by_assistant INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, sent_at);
CREATE INDEX IF NOT EXISTS idx_messages_unread ON messages(read_by_assistant, sent_at);

CREATE TABLE IF NOT EXISTS replies (
  id TEXT PRIMARY KEY,
  conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  device_id TEXT NOT NULL,
  client_id TEXT NOT NULL,
  idempotency_key TEXT NOT NULL,
  text_enc BLOB NOT NULL,
  text_sha256 TEXT NOT NULL,
  status TEXT NOT NULL,
  auth_code_hash TEXT,
  auth_expires_at REAL NOT NULL,
  auth_used INTEGER NOT NULL DEFAULT 0,
  authorized_via TEXT,
  detail TEXT,
  evidence TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  UNIQUE(client_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS reply_history (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  reply_id TEXT NOT NULL REFERENCES replies(id) ON DELETE CASCADE,
  status TEXT NOT NULL,
  detail TEXT,
  at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS device_events (
  event_id TEXT PRIMARY KEY,
  device_id TEXT NOT NULL,
  at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at REAL NOT NULL,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  ref TEXT
);
"""


@dataclass
class Conversation:
    id: str
    device_id: str
    key: str
    title: str
    app_package: str
    is_group: bool
    muted: bool | None
    allow_read: bool
    allow_send: bool
    reply_available: bool
    notification_active: bool
    last_message_at: float | None


@dataclass
class Message:
    id: str
    conversation_id: str
    sender: str | None
    text: str | None
    kind: str
    is_self: bool
    sent_at: float
    received_at: float
    read_by_assistant: bool


@dataclass
class Reply:
    id: str
    conversation_id: str
    device_id: str
    client_id: str
    idempotency_key: str
    text: str
    text_sha256: str
    status: str
    auth_code_hash: str | None
    auth_expires_at: float
    auth_used: bool
    authorized_via: str | None
    detail: str | None
    evidence: str | None
    created_at: float
    updated_at: float


class Database:
    def __init__(self, path: str, cipher: FieldCipher):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self.cipher = cipher
        with self._lock:
            self._conn.executescript(SCHEMA)

    # -- utilidades -----------------------------------------------------------
    def execute(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, tuple(params))

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return list(self._conn.execute(sql, tuple(params)).fetchall())

    def one(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, tuple(params)).fetchone()

    def transaction(self):
        return _Tx(self)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -- kv -------------------------------------------------------------------
    def kv_get(self, key: str) -> str | None:
        row = self.one("SELECT value FROM kv WHERE key=?", (key,))
        return row["value"] if row else None

    def kv_set(self, key: str, value: str) -> None:
        self.execute("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def audit(self, actor: str, action: str, ref: str | None = None) -> None:
        """Registro técnico sin contenido privado: solo identificadores."""
        self.execute("INSERT INTO audit(at,actor,action,ref) VALUES(?,?,?,?)", (time.time(), actor, action, ref))

    # -- dispositivos -----------------------------------------------------------
    def add_device(self, name: str, public_key: str) -> str:
        device_id = "dev_" + uuid.uuid4().hex[:16]
        self.execute(
            "INSERT INTO devices(id,name_enc,public_key,created_at) VALUES(?,?,?,?)",
            (device_id, self.cipher.encrypt(name, "devices.name"), public_key, time.time()),
        )
        return device_id

    def get_device(self, device_id: str) -> sqlite3.Row | None:
        return self.one("SELECT * FROM devices WHERE id=?", (device_id,))

    def device_name(self, row: sqlite3.Row) -> str:
        return self.cipher.decrypt(row["name_enc"], "devices.name") or ""

    def list_devices(self) -> list[dict[str, Any]]:
        out = []
        for row in self.query("SELECT * FROM devices ORDER BY created_at"):
            status = self.cipher.decrypt(row["status_enc"], "devices.status") if row["status_enc"] else None
            out.append(
                {
                    "id": row["id"],
                    "name": self.device_name(row),
                    "created_at": row["created_at"],
                    "last_seen_at": row["last_seen_at"],
                    "revoked": row["revoked_at"] is not None,
                    "status": json.loads(status) if status else None,
                }
            )
        return out

    def set_device_status(self, device_id: str, status: dict[str, Any]) -> None:
        self.execute(
            "UPDATE devices SET status_enc=?, last_seen_at=? WHERE id=?",
            (self.cipher.encrypt(json.dumps(status), "devices.status"), time.time(), device_id),
        )

    def touch_device(self, device_id: str) -> None:
        self.execute("UPDATE devices SET last_seen_at=? WHERE id=?", (time.time(), device_id))

    def revoke_device(self, device_id: str) -> bool:
        cur = self.execute("UPDATE devices SET revoked_at=? WHERE id=? AND revoked_at IS NULL", (time.time(), device_id))
        return cur.rowcount > 0

    # -- conversaciones ---------------------------------------------------------
    def _conv_from_row(self, row: sqlite3.Row) -> Conversation:
        return Conversation(
            id=row["id"],
            device_id=row["device_id"],
            key=self.cipher.decrypt(row["key_enc"], "conversations.key") or "",
            title=self.cipher.decrypt(row["title_enc"], "conversations.title") or "",
            app_package=row["app_package"],
            is_group=bool(row["is_group"]),
            muted=None if row["muted"] is None else bool(row["muted"]),
            allow_read=bool(row["allow_read"]),
            allow_send=bool(row["allow_send"]),
            reply_available=bool(row["reply_available"]),
            notification_active=bool(row["notification_active"]),
            last_message_at=row["last_message_at"],
        )

    def upsert_conversation(
        self,
        device_id: str,
        key: str,
        title: str,
        app_package: str,
        is_group: bool,
        muted: bool | None,
        default_allow_read: bool,
    ) -> Conversation:
        key_hmac = self.cipher.lookup_hash(key, "conversations.key")
        with self._lock:
            row = self.one("SELECT * FROM conversations WHERE device_id=? AND key_hmac=?", (device_id, key_hmac))
            if row is None:
                conv_id = "conv_" + uuid.uuid4().hex[:16]
                self.execute(
                    "INSERT INTO conversations(id,device_id,key_hmac,key_enc,title_enc,app_package,is_group,muted,allow_read,created_at)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        conv_id,
                        device_id,
                        key_hmac,
                        self.cipher.encrypt(key, "conversations.key"),
                        self.cipher.encrypt(title, "conversations.title"),
                        app_package,
                        int(is_group),
                        None if muted is None else int(muted),
                        int(default_allow_read),
                        time.time(),
                    ),
                )
            else:
                conv_id = row["id"]
                self.execute(
                    "UPDATE conversations SET title_enc=?, is_group=?, muted=COALESCE(?, muted) WHERE id=?",
                    (self.cipher.encrypt(title, "conversations.title"), int(is_group), None if muted is None else int(muted), conv_id),
                )
            return self.get_conversation(conv_id)  # type: ignore[return-value]

    def get_conversation(self, conv_id: str) -> Conversation | None:
        row = self.one("SELECT * FROM conversations WHERE id=?", (conv_id,))
        return self._conv_from_row(row) if row else None

    def find_conversation_by_key(self, device_id: str, key: str) -> Conversation | None:
        key_hmac = self.cipher.lookup_hash(key, "conversations.key")
        row = self.one("SELECT * FROM conversations WHERE device_id=? AND key_hmac=?", (device_id, key_hmac))
        return self._conv_from_row(row) if row else None

    def list_conversations(self) -> list[Conversation]:
        rows = self.query(
            "SELECT c.* FROM conversations c JOIN devices d ON d.id=c.device_id WHERE d.revoked_at IS NULL"
            " ORDER BY COALESCE(c.last_message_at,0) DESC"
        )
        return [self._conv_from_row(r) for r in rows]

    def set_conversation_flags(self, conv_id: str, **flags: Any) -> None:
        allowed = {"allow_read", "allow_send", "reply_available", "notification_active", "muted", "last_message_at"}
        sets, params = [], []
        for name, value in flags.items():
            if name not in allowed:
                raise ValueError(name)
            sets.append(f"{name}=?")
            params.append(int(value) if isinstance(value, bool) else value)
        if sets:
            self.execute(f"UPDATE conversations SET {', '.join(sets)} WHERE id=?", (*params, conv_id))

    # -- mensajes ---------------------------------------------------------------
    def add_message(
        self,
        conv_id: str,
        dedupe_hash: str,
        sender: str | None,
        text: str | None,
        kind: str,
        is_self: bool,
        sent_at: float,
    ) -> bool:
        """Devuelve True si el mensaje es nuevo (no duplicado)."""
        try:
            self.execute(
                "INSERT INTO messages(id,conversation_id,dedupe_hash,sender_enc,text_enc,kind,is_self,sent_at,received_at,read_by_assistant)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    "msg_" + uuid.uuid4().hex[:20],
                    conv_id,
                    dedupe_hash,
                    self.cipher.encrypt(sender, "messages.sender"),
                    self.cipher.encrypt(text, "messages.text"),
                    kind,
                    int(is_self),
                    sent_at,
                    time.time(),
                    int(is_self),
                ),
            )
        except sqlite3.IntegrityError:
            return False
        self.execute(
            "UPDATE conversations SET last_message_at=MAX(COALESCE(last_message_at,0), ?) WHERE id=?", (sent_at, conv_id)
        )
        return True

    def _msg_from_row(self, row: sqlite3.Row) -> Message:
        return Message(
            id=row["id"],
            conversation_id=row["conversation_id"],
            sender=self.cipher.decrypt(row["sender_enc"], "messages.sender"),
            text=self.cipher.decrypt(row["text_enc"], "messages.text"),
            kind=row["kind"],
            is_self=bool(row["is_self"]),
            sent_at=row["sent_at"],
            received_at=row["received_at"],
            read_by_assistant=bool(row["read_by_assistant"]),
        )

    def unread_messages(self, limit: int) -> list[Message]:
        rows = self.query(
            "SELECT m.* FROM messages m JOIN conversations c ON c.id=m.conversation_id"
            " JOIN devices d ON d.id=c.device_id"
            " WHERE m.read_by_assistant=0 AND c.allow_read=1 AND d.revoked_at IS NULL"
            " ORDER BY m.sent_at ASC LIMIT ?",
            (limit,),
        )
        return [self._msg_from_row(r) for r in rows]

    def conversation_messages(self, conv_id: str, limit: int, before: float | None = None) -> list[Message]:
        if before is None:
            rows = self.query(
                "SELECT * FROM messages WHERE conversation_id=? ORDER BY sent_at DESC LIMIT ?", (conv_id, limit)
            )
        else:
            rows = self.query(
                "SELECT * FROM messages WHERE conversation_id=? AND sent_at<? ORDER BY sent_at DESC LIMIT ?",
                (conv_id, before, limit),
            )
        return [self._msg_from_row(r) for r in reversed(rows)]

    def all_readable_messages(self, max_rows: int = 5000) -> list[Message]:
        rows = self.query(
            "SELECT m.* FROM messages m JOIN conversations c ON c.id=m.conversation_id"
            " JOIN devices d ON d.id=c.device_id WHERE c.allow_read=1 AND d.revoked_at IS NULL"
            " ORDER BY m.sent_at DESC LIMIT ?",
            (max_rows,),
        )
        return [self._msg_from_row(r) for r in rows]

    def mark_read(self, message_ids: list[str]) -> None:
        if not message_ids:
            return
        placeholders = ",".join("?" * len(message_ids))
        self.execute(f"UPDATE messages SET read_by_assistant=1 WHERE id IN ({placeholders})", message_ids)

    def unread_count(self, conv_id: str) -> int:
        row = self.one("SELECT COUNT(*) AS n FROM messages WHERE conversation_id=? AND read_by_assistant=0", (conv_id,))
        return int(row["n"]) if row else 0

    # -- respuestas ---------------------------------------------------------------
    def _reply_from_row(self, row: sqlite3.Row) -> Reply:
        return Reply(
            id=row["id"],
            conversation_id=row["conversation_id"],
            device_id=row["device_id"],
            client_id=row["client_id"],
            idempotency_key=row["idempotency_key"],
            text=self.cipher.decrypt(row["text_enc"], "replies.text") or "",
            text_sha256=row["text_sha256"],
            status=row["status"],
            auth_code_hash=row["auth_code_hash"],
            auth_expires_at=row["auth_expires_at"],
            auth_used=bool(row["auth_used"]),
            authorized_via=row["authorized_via"],
            detail=row["detail"],
            evidence=row["evidence"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def create_reply(
        self,
        conversation_id: str,
        device_id: str,
        client_id: str,
        idempotency_key: str,
        text: str,
        text_sha256: str,
        auth_code_hash: str | None,
        auth_expires_at: float,
        status: str,
    ) -> tuple[Reply, bool]:
        """Crea la respuesta o devuelve la existente con la misma clave de idempotencia."""
        with self._lock:
            existing = self.one(
                "SELECT * FROM replies WHERE client_id=? AND idempotency_key=?", (client_id, idempotency_key)
            )
            if existing:
                return self._reply_from_row(existing), False
            reply_id = "rpl_" + uuid.uuid4().hex[:20]
            now = time.time()
            self.execute(
                "INSERT INTO replies(id,conversation_id,device_id,client_id,idempotency_key,text_enc,text_sha256,status,"
                "auth_code_hash,auth_expires_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    reply_id,
                    conversation_id,
                    device_id,
                    client_id,
                    idempotency_key,
                    self.cipher.encrypt(text, "replies.text"),
                    text_sha256,
                    status,
                    auth_code_hash,
                    auth_expires_at,
                    now,
                    now,
                ),
            )
            self.execute("INSERT INTO reply_history(reply_id,status,at) VALUES(?,?,?)", (reply_id, status, now))
            return self.get_reply(reply_id), True  # type: ignore[return-value]

    def get_reply(self, reply_id: str) -> Reply | None:
        row = self.one("SELECT * FROM replies WHERE id=?", (reply_id,))
        return self._reply_from_row(row) if row else None

    def update_reply(
        self,
        reply_id: str,
        status: str,
        *,
        expect: Iterable[str] | None = None,
        detail: str | None = None,
        evidence: str | None = None,
        authorized_via: str | None = None,
        consume_auth: bool = False,
    ) -> bool:
        """Transición de estado atómica. Si `expect` se indica, solo cambia desde esos estados."""
        with self._lock:
            row = self.one("SELECT status, auth_used FROM replies WHERE id=?", (reply_id,))
            if row is None:
                return False
            if expect is not None and row["status"] not in set(expect):
                return False
            if consume_auth and row["auth_used"]:
                return False
            now = time.time()
            self.execute(
                "UPDATE replies SET status=?, updated_at=?, detail=COALESCE(?,detail), evidence=COALESCE(?,evidence),"
                " authorized_via=COALESCE(?,authorized_via), auth_used=CASE WHEN ? THEN 1 ELSE auth_used END WHERE id=?",
                (status, now, detail, evidence, authorized_via, int(consume_auth), reply_id),
            )
            self.execute(
                "INSERT INTO reply_history(reply_id,status,detail,at) VALUES(?,?,?,?)", (reply_id, status, detail, now)
            )
            return True

    def reply_history(self, reply_id: str) -> list[dict[str, Any]]:
        return [
            {"status": r["status"], "detail": r["detail"], "at": r["at"]}
            for r in self.query("SELECT * FROM reply_history WHERE reply_id=? ORDER BY id", (reply_id,))
        ]

    def replies_in_status(self, statuses: Iterable[str], device_id: str | None = None) -> list[Reply]:
        statuses = list(statuses)
        placeholders = ",".join("?" * len(statuses))
        sql = f"SELECT * FROM replies WHERE status IN ({placeholders})"
        params: list[Any] = list(statuses)
        if device_id:
            sql += " AND device_id=?"
            params.append(device_id)
        return [self._reply_from_row(r) for r in self.query(sql + " ORDER BY created_at", params)]

    def count_recent_sends(self, client_id: str, since: float) -> int:
        row = self.one(
            "SELECT COUNT(*) AS n FROM replies WHERE client_id=? AND created_at>=? AND status NOT IN ('cancelled')",
            (client_id, since),
        )
        return int(row["n"]) if row else 0

    # -- eventos de dispositivo ------------------------------------------------------
    def seen_event(self, event_id: str, device_id: str) -> bool:
        """Devuelve True si el evento ya se procesó (protección contra repetición)."""
        try:
            self.execute("INSERT INTO device_events(event_id,device_id,at) VALUES(?,?,?)", (event_id, device_id, time.time()))
            return False
        except sqlite3.IntegrityError:
            return True

    # -- conservación ------------------------------------------------------------------
    def purge(self, message_days: int, reply_days: int, audit_days: int) -> dict[str, int]:
        now = time.time()
        result = {}
        with self._lock:
            result["messages"] = self.execute("DELETE FROM messages WHERE received_at < ?", (now - message_days * 86400,)).rowcount
            result["replies"] = self.execute(
                "DELETE FROM replies WHERE updated_at < ? AND status IN ('reply_action_executed','delivery_confirmed','error','cancelled','expired')",
                (now - reply_days * 86400,),
            ).rowcount
            result["device_events"] = self.execute("DELETE FROM device_events WHERE at < ?", (now - 7 * 86400,)).rowcount
            result["audit"] = self.execute("DELETE FROM audit WHERE at < ?", (now - audit_days * 86400,)).rowcount
            result["oauth"] = self.execute(
                "DELETE FROM oauth_tokens WHERE expires_at IS NOT NULL AND expires_at < ?", (now - 86400,)
            ).rowcount + self.execute("DELETE FROM oauth_codes WHERE expires_at < ?", (now - 3600,)).rowcount
            self.execute("DELETE FROM pairing_codes WHERE expires_at < ?", (now - 3600,))
        return result

    def wipe_conversation(self, conv_id: str) -> None:
        self.execute("DELETE FROM messages WHERE conversation_id=?", (conv_id,))


class _Tx:
    def __init__(self, db: Database):
        self.db = db

    def __enter__(self):
        self.db._lock.acquire()
        self.db._conn.execute("BEGIN IMMEDIATE")
        return self.db

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is None:
                self.db._conn.execute("COMMIT")
            else:
                self.db._conn.execute("ROLLBACK")
        finally:
            self.db._lock.release()
        return False
