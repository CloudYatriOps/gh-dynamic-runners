import base64
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

PREFIX = "enc:v1:"
CREDENTIAL_CONTENT = "credential-content"


class SecretsError(RuntimeError):
    pass


def _master_key() -> bytes:
    raw = os.getenv("APP_MASTER_KEY", "").strip()
    if not raw:
        raise SecretsError("APP_MASTER_KEY is not set")
    try:
        key = base64.b64decode(raw, validate=True)
    except ValueError as exc:
        raise SecretsError("APP_MASTER_KEY is not valid base64") from exc
    if len(key) < 32:
        raise SecretsError("APP_MASTER_KEY must decode to at least 32 bytes")
    return key


def _subkey(purpose: str) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=purpose.encode("utf-8")).derive(_master_key())


def configured() -> bool:
    try:
        _master_key()
        return True
    except SecretsError:
        return False


def is_encrypted(stored: str) -> bool:
    return isinstance(stored, str) and stored.startswith(PREFIX)


def encrypt(purpose: str, context: str, plaintext: str) -> str:
    nonce = os.urandom(12)
    sealed = AESGCM(_subkey(purpose)).encrypt(nonce, plaintext.encode("utf-8"), context.encode("utf-8"))
    return PREFIX + base64.b64encode(nonce + sealed).decode("ascii")


def decrypt(purpose: str, context: str, stored: str) -> str:
    if not is_encrypted(stored):
        return stored
    try:
        blob = base64.b64decode(stored[len(PREFIX):], validate=True)
        return AESGCM(_subkey(purpose)).decrypt(blob[:12], blob[12:], context.encode("utf-8")).decode("utf-8")
    except (InvalidTag, ValueError) as exc:
        raise SecretsError("the stored secret cannot be decrypted with the configured APP_MASTER_KEY") from exc
