"""Request validation and response helpers shared by Admin modules."""

from __future__ import annotations

from hmac import compare_digest
from secrets import token_urlsafe
from urllib.parse import urlsplit

from starlette.responses import JSONResponse


def response(value, status=200):
    return JSONResponse(value, status_code=status, headers={"Cache-Control": "no-store"})


def csrf(request):
    if "csrf" not in request.session:
        request.session["csrf"] = token_urlsafe(32)
    return request.session["csrf"]


async def body(request):
    origin = request.headers.get("origin")
    if origin and urlsplit(origin).netloc != request.url.netloc:
        raise ValueError("Invalid request origin")
    if not compare_digest(request.headers.get("x-csrf-token", ""), csrf(request)):
        raise ValueError("Invalid CSRF token")
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/json":
        raise ValueError("Expected JSON")
    raw = await request.body()
    if len(raw) > 150_000:
        raise ValueError("Request is too large")
    value = await request.json()
    if not isinstance(value, dict):
        raise ValueError("Expected JSON object")
    return value
