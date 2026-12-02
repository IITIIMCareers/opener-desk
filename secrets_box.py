"""Encrypts Instagram access tokens at rest (Fernet: AES-128-CBC + HMAC), keyed from TOKEN_ENCRYPTION_KEY."""
import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

import settings


def ready() -> bool:
    return len(settings.TOKEN_ENCRYPTION_KEY) >= 24


def _fernet() -> Fernet:
    if not ready():
        raise RuntimeError("TOKEN_ENCRYPTION_KEY is missing or too short (use 24+ random characters)")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(settings.TOKEN_ENCRYPTION_KEY.encode()).digest()))


def seal(token: str) -> str:
    return _fernet().encrypt(token.encode()).decode()


def unseal(blob: str) -> str | None:
    """Returns None if the blob was made with a different key or is corrupt."""
    try:
        return _fernet().decrypt(blob.encode()).decode()
    except (InvalidToken, ValueError):
        return None
