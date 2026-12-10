"""Encrypted, per-upstream bearer credentials. The master key stays outside SQLite."""

from __future__ import annotations

import os
from pathlib import Path

from .master_key import MasterKeyError, resolve_key

from cryptography.fernet import Fernet, InvalidToken


class UpstreamCredentialError(ValueError):
    """An intentionally secret-free configuration or decryption error."""


def _cipher() -> Fernet:
    try:
        path = os.environ.get("GATEWAY_MASTER_KEY_FILE")
        key = resolve_key(Path(path) if path else None)
        return Fernet(key)
    except (MasterKeyError, ValueError) as exc:
        raise UpstreamCredentialError("Gateway encryption key is unavailable or invalid") from exc


def encrypt_token(token: str, *, existing: str | None = None) -> str:
    if (not isinstance(token, str) or not token or token != token.strip()
            or any(ord(char) < 32 or ord(char) == 127 for char in token)):
        raise UpstreamCredentialError("Bearer token must be a nonempty single-line secret")
    if existing is not None and decrypt_token(existing) == token:
        return existing
    return _cipher().encrypt(token.encode("utf-8")).decode("ascii")


def decrypt_token(value: str | None) -> str:
    if not value:
        raise UpstreamCredentialError("Bearer token is not configured")
    try:
        return _cipher().decrypt(value.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeError, ValueError) as exc:
        raise UpstreamCredentialError("Could not decrypt Gateway upstream token") from exc
