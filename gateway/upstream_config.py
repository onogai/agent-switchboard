"""Validate external HTTP endpoint configuration."""

from __future__ import annotations

import re
from urllib.parse import urlsplit


ID_RE = re.compile(r"^[a-z][a-z0-9]{0,31}$")


class ConfigError(Exception):
    """A configuration error that never includes URL credentials."""


def validate_id(server_id: str):
    if not isinstance(server_id, str) or not ID_RE.fullmatch(server_id):
        raise ConfigError("Invalid upstream ID")


def validate_url(url: str):
    try:
        parsed = urlsplit(url)
        parsed.port
    except ValueError as exc:
        raise ConfigError("Invalid upstream URL") from exc
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or
            parsed.username or parsed.password or parsed.fragment or
            any(char.isspace() or ord(char) < 32 for char in url)):
        raise ConfigError("Upstream URL must be an absolute HTTP(S) URL without userinfo or fragment")


def masked_url(url: str) -> str:
    parsed = urlsplit(url)
    return f"{parsed.scheme}://{parsed.netloc}/[hidden]"

