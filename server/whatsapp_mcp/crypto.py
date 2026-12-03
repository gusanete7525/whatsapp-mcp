"""Cifrado de campos (AES-256-GCM), HMAC para búsquedas exactas y hash de secretos."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt


def _derive(master: bytes, info: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=b"whatsapp-mcp/v1", info=info).derive(master)


class FieldCipher:
    """Cifra cada valor con una clave derivada y un nonce aleatorio.

    El "contexto" (tabla.columna) se usa como datos asociados, de modo que un valor
    cifrado no puede moverse a otra columna sin que falle el descifrado.
    """

    VERSION = b"\x01"

    def __init__(self, master_key: bytes):
        if len(master_key) != 32:
            raise ValueError("La clave maestra debe tener 32 bytes")
        self._aead = AESGCM(_derive(master_key, b"field-encryption"))
        self._hmac_key = _derive(master_key, b"lookup-hmac")
        self._token_key = _derive(master_key, b"token-hash")

    def encrypt(self, plaintext: str | None, context: str) -> bytes | None:
        if plaintext is None:
            return None
        nonce = os.urandom(12)
        ct = self._aead.encrypt(nonce, plaintext.encode("utf-8"), context.encode())
        return self.VERSION + nonce + ct

    def decrypt(self, blob: bytes | None, context: str) -> str | None:
        if blob is None:
            return None
        if blob[:1] != self.VERSION:
            raise ValueError("Versión de cifrado desconocida")
        nonce, ct = blob[1:13], blob[13:]
        return self._aead.decrypt(nonce, ct, context.encode()).decode("utf-8")

    def lookup_hash(self, value: str, context: str) -> str:
        """HMAC determinista para buscar por igualdad sin guardar el valor en claro."""
        msg = context.encode() + b"\x00" + value.strip().casefold().encode("utf-8")
        return hmac.new(self._hmac_key, msg, hashlib.sha256).hexdigest()

    def token_hash(self, token: str) -> str:
        return hmac.new(self._token_key, token.encode(), hashlib.sha256).hexdigest()


def new_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    kdf = Scrypt(salt=salt, length=32, n=2**15, r=8, p=1)
    digest = kdf.derive(password.encode("utf-8"))
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(digest).decode()


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, salt_b64, digest_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        kdf = Scrypt(salt=base64.b64decode(salt_b64), length=32, n=2**15, r=8, p=1)
        kdf.verify(password.encode("utf-8"), base64.b64decode(digest_b64))
        return True
    except Exception:
        return False


def load_device_public_key(spki_b64: str) -> ec.EllipticCurvePublicKey:
    key = serialization.load_der_public_key(base64.b64decode(spki_b64))
    if not isinstance(key, ec.EllipticCurvePublicKey) or key.curve.name != "secp256r1":
        raise ValueError("La clave del dispositivo debe ser EC P-256")
    return key


def verify_device_signature(spki_b64: str, message: bytes, signature_b64: str) -> bool:
    try:
        key = load_device_public_key(spki_b64)
        key.verify(base64.b64decode(signature_b64), message, ec.ECDSA(hashes.SHA256()))
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False
