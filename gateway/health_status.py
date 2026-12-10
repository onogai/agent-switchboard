"""Minimal, credential-safe MCP upstream health classification.

Raw exception messages and response bodies can contain private endpoint paths,
tokens or remote-controlled content. Only store exception class names, a
bounded HTTP code, and Retry-After translated into a timestamp.
"""

from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime


def _exceptions(exc):
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        exc = exc.__cause__ or exc.__context__


def retry_after_utc(header: str | None, now: datetime | None = None) -> str | None:
    if not isinstance(header, str) or len(header) > 128:
        return None
    now = now or datetime.now(timezone.utc)
    try:
        seconds = int(header.strip())
        if seconds < 0:
            return None
        return (now + timedelta(seconds=min(seconds, 7 * 86400))).isoformat()
    except ValueError:
        try:
            date = parsedate_to_datetime(header)
            if date.tzinfo is None:
                return None
            return date.astimezone(timezone.utc).isoformat()
        except (TypeError, ValueError, OverflowError):
            return None


def capture_rate_limit():
    """Capture HTTP 429 even if the SDK wraps or discards the response."""
    captured = {}

    async def hook(response):
        if response.status_code == 429:
            captured.update(status_code=429, retry_after=response.headers.get("retry-after"))

    return captured, hook


def failure_health(exc: BaseException, captured: dict | None = None) -> tuple[str, str, str | None]:
    """Return (status, safe error code, optional retry-until timestamp)."""
    captured = captured or {}
    status_code = captured.get("status_code")
    retry_header = captured.get("retry_after")
    types = []
    for error in _exceptions(exc):
        types.append(type(error).__name__)
        response = getattr(error, "response", None)
        if status_code is None:
            value = getattr(response, "status_code", None)
            if isinstance(value, int):
                status_code = value
        if retry_header is None and response is not None:
            retry_header = getattr(response, "headers", {}).get("retry-after")
        if status_code is None:
            value = getattr(error, "status_code", None)
            if isinstance(value, int):
                status_code = value
    if status_code == 429:
        return "rate_limited", "HTTP 429", retry_after_utc(retry_header)
    if isinstance(status_code, int) and 400 <= status_code <= 599:
        return "offline", f"HTTP {status_code}", None
    return "offline", " <- ".join(types[:3]) or "UnknownError", None
