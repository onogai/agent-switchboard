"""Redact upstream URL secrets from gateway and dependency log records."""

import logging
import traceback
from urllib.parse import urlsplit


_secrets: set[str] = set()
_installed = False


def protect_secret(secret: str):
    if secret:
        _secrets.add(secret)
    _install()


def protect_url(url: str):
    parts = urlsplit(url)
    _secrets.add(url)
    if parts.path and parts.path != "/":
        _secrets.add(parts.path)
        if parts.path.startswith("/private_"):
            _secrets.add(parts.path.lstrip("/"))
    if parts.query:
        _secrets.add(parts.query)
    _install()


def _redact(value: str) -> str:
    for secret in sorted(_secrets, key=len, reverse=True):
        value = value.replace(secret, "[hidden]")
    return value


def _redact_arg(value):
    # Keep printf-style argument shape and non-string types. Uvicorn's
    # AccessFormatter unpacks exactly five record.args to render access logs.
    if isinstance(value, str):
        return _redact(value)
    if isinstance(value, bytes):
        for secret in sorted(_secrets, key=len, reverse=True):
            value = value.replace(secret.encode("utf-8"), b"[hidden]")
        return value
    if isinstance(value, tuple):
        return tuple(_redact_arg(item) for item in value)
    if isinstance(value, list):
        return [_redact_arg(item) for item in value]
    if isinstance(value, dict):
        return {key: _redact_arg(item) for key, item in value.items()}
    # Keep unaffected values and their original types: formatting directives
    # such as Uvicorn's %d status code depend on this.
    #
    # httpx/httpcore may pass httpx.URL (not str) to %-style log calls.
    # Convert an object to safe text only when its str/repr contains a secret.
    # Check repr too, as log templates may use %r instead of %s.
    rendered = str(value)
    if _redact(rendered) != rendered:
        return _redact(rendered)
    representation = repr(value)
    if _redact(representation) != representation:
        return _redact(representation)
    return value


def _install():
    global _installed
    if _installed:
        return
    previous = logging.getLogRecordFactory()

    def factory(*args, **kwargs):
        record = previous(*args, **kwargs)
        if isinstance(record.msg, str):
            record.msg = _redact(record.msg)
        else:
            # LogRecord.msg can itself be a URL object without arguments.
            record.msg = _redact_arg(record.msg)
        if record.args:
            record.args = _redact_arg(record.args)
        # Uvicorn's colored formatter can use a separate, pre-rendered string.
        if isinstance(record.__dict__.get("color_message"), str):
            record.__dict__["color_message"] = _redact(record.__dict__["color_message"])
        if record.exc_info:
            record.exc_text = _redact("".join(traceback.format_exception(*record.exc_info)))
            record.exc_info = None
        return record

    logging.setLogRecordFactory(factory)
    _installed = True
