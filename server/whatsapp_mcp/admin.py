"""CLI de administración: whatsapp-mcp-admin <comando>."""

from __future__ import annotations

import argparse
import base64
import getpass
import json
import os
import sys
import time

import segno

from .config import Settings
from .crypto import FieldCipher
from .db import Database
from .devices import create_pairing_code, pairing_link
from .oauth import OwnerAuth, WhatsAppOAuthProvider


def _open() -> tuple[Settings, Database]:
    settings = Settings.from_env()
    return settings, Database(settings.db_path, FieldCipher(settings.data_key))


def _fmt_ts(ts: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else "-"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="whatsapp-mcp-admin", description="Administración de WhatsApp MCP")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("genkey", help="Genera una clave de cifrado WMCP_DATA_KEY")
    sp = sub.add_parser("set-password", help="Define la contraseña del propietario (pantalla de autorización OAuth)")
    sp.add_argument("--stdin", action="store_true", help="Leer la contraseña de la entrada estándar")
    pp = sub.add_parser("pair", help="Crea un código de emparejamiento para el móvil (10 min)")
    pp.add_argument("--name", default="Android")
    pp.add_argument("--no-qr", action="store_true", help="No mostrar el código QR")
    sub.add_parser("devices", help="Lista dispositivos")
    rd = sub.add_parser("revoke-device", help="Revoca un dispositivo de inmediato")
    rd.add_argument("device_id")
    sub.add_parser("clients", help="Lista clientes OAuth y permisos concedidos")
    rc = sub.add_parser("revoke-client", help="Revoca un cliente OAuth y todos sus tokens")
    rc.add_argument("client_id")
    sub.add_parser("contacts", help="Lista conversaciones y permisos")
    for name in ("allow-send", "deny-send", "allow-read", "deny-read"):
        c = sub.add_parser(name)
        c.add_argument("conversation_id")
    sub.add_parser("purge", help="Aplica ahora la política de conservación")
    args = parser.parse_args(argv)

    if args.cmd == "genkey":
        print(base64.b64encode(os.urandom(32)).decode())
        return 0

    settings, db = _open()
    if args.cmd == "set-password":
        if args.stdin:
            pw = sys.stdin.readline().rstrip("\n")
        else:
            pw = getpass.getpass("Nueva contraseña (mín. 12): ")
            if pw != getpass.getpass("Repite: "):
                print("No coinciden", file=sys.stderr)
                return 1
        OwnerAuth(db, settings).set_password(pw)
        print("Contraseña guardada.")
    elif args.cmd == "pair":
        code = create_pairing_code(db, args.name)
        link = pairing_link(settings.issuer, code)
        print(f"Servidor: {settings.issuer}\nCódigo de emparejamiento (válido 10 min, un solo uso): {code}")
        if not args.no_qr:
            print("\nEscanéalo con la app (botón \"Escanear QR\") o con la cámara del móvil:\n")
            segno.make(link, error="m").terminal(compact=True)
            print(f"\n{link}")
    elif args.cmd == "devices":
        for d in db.list_devices():
            print(f"{d['id']}  {d['name']:<20} creado {_fmt_ts(d['created_at'])}  visto {_fmt_ts(d['last_seen_at'])}  {'REVOCADO' if d['revoked'] else 'activo'}")
            if d["status"]:
                print("    ", json.dumps(d["status"], ensure_ascii=False))
    elif args.cmd == "revoke-device":
        ok = db.revoke_device(args.device_id)
        db.audit("admin", "device_revoked", args.device_id)
        print("Revocado (el servidor cierra su conexión en ≤3 s)." if ok else "No encontrado o ya revocado.")
    elif args.cmd == "clients":
        for row in db.query("SELECT client_id, source, created_at, revoked_at, info_json FROM oauth_clients ORDER BY created_at"):
            info = json.loads(row["info_json"])
            print(f"{row['client_id']}  {info.get('client_name') or '-'}  {row['source']}  {_fmt_ts(row['created_at'])}  {'REVOCADO' if row['revoked_at'] else ''}")
        print("\nConcesiones:")
        for g in WhatsAppOAuthProvider(db, settings, OwnerAuth(db, settings)).list_grants():
            print(f"  {g['client_id']}  permisos={g['scopes']}  tokens_activos={g['active']}  último={_fmt_ts(g['last'])}")
    elif args.cmd == "revoke-client":
        n = WhatsAppOAuthProvider(db, settings, OwnerAuth(db, settings)).revoke_client(args.client_id)
        print(f"Cliente revocado; {n} tokens invalidados.")
    elif args.cmd == "contacts":
        for c in db.list_conversations():
            print(
                f"{c.id}  {c.title[:30]:<30} {'grupo' if c.is_group else 'chat ':5}  lectura={'sí' if c.allow_read else 'no'}  "
                f"envío={'sí' if c.allow_send else 'no'}  responder_ahora={'sí' if c.reply_available else 'no'}"
            )
    elif args.cmd in ("allow-send", "deny-send", "allow-read", "deny-read"):
        flag = "allow_send" if args.cmd.endswith("send") else "allow_read"
        value = args.cmd.startswith("allow")
        if db.get_conversation(args.conversation_id) is None:
            print("Conversación no encontrada", file=sys.stderr)
            return 1
        db.set_conversation_flags(args.conversation_id, **{flag: value})
        if flag == "allow_read" and not value:
            db.wipe_conversation(args.conversation_id)
        db.audit("admin", f"{flag}={value}", args.conversation_id)
        print("Hecho.")
    elif args.cmd == "purge":
        print(db.purge(settings.message_retention_days, settings.reply_retention_days, settings.audit_retention_days))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
