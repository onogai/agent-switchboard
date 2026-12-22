"""Read the canonical private Fernet key; only the host installer provisions it."""
from __future__ import annotations

import base64
import binascii
import os
import stat
from pathlib import Path


class MasterKeyError(ValueError):
    """Secret-free error describing an invalid or missing key."""


def validate_key(value: str) -> bytes:
    try:
        encoded = value.strip().encode("ascii")
        raw = base64.b64decode(encoded, altchars=b"-_", validate=True)
        if len(raw) != 32 or base64.urlsafe_b64encode(raw) != encoded:
            raise ValueError
        return encoded
    except (UnicodeError, ValueError, binascii.Error):
        raise MasterKeyError("Invalid Fernet master key") from None


def resolve_key(key_path: Path | None = None) -> bytes:
    """Never create, migrate, or fall back to an environment-value key."""
    if key_path is None:
        raise MasterKeyError("Master key file is not configured")
    path = Path(key_path)
    try:
        info = path.lstat()
        if path.is_symlink():
            raise MasterKeyError("Master key path must not be a symlink")
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise MasterKeyError("Master key must be an owner-private regular file (0600)")
        return validate_key(path.read_text(encoding="ascii"))
    except (OSError, UnicodeError):
        raise MasterKeyError("Cannot read master key file") from None
