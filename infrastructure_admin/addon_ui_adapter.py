"""PIN-protected HTTP ingress for host-registered, trusted managed add-on UIs.

The add-on supplies HTML/assets/API under one private prefix; the Manager supplies
its existing session and CSRF checks. This homelab trust model does NOT sandbox
untrusted JavaScript from the Manager origin.
"""
from __future__ import annotations

import asyncio
import re

import httpx
from starlette.responses import Response

from .http import body as admin_body, response

_SAFE_TAIL = re.compile(r"[A-Za-z0-9_./-]{0,512}\Z")
_ALLOWED_CONTENT = (
    "text/html", "text/css", "text/plain", "application/javascript",
    "text/javascript", "application/json", "image/", "font/",
    "application/font-", "application/octet-stream",
)


async def proxy(request):
    instance = request.path_params["instance"]
    tail = request.path_params.get("tail") or ""
    if (not _SAFE_TAIL.fullmatch(tail) or
            any(part in {".", ".."} for part in tail.split("/")) or
            len(request.url.query) > 2048):
        return response({"error": "Invalid add-on UI path"}, 404)

    target = await asyncio.to_thread(request.app.state.registry.ui_target, instance)
    if target is None:
        return response({"error": "Add-on UI not installed"}, 404)

    method = request.method
    payload = None
    if method != "GET":
        # Keep write operations behind the same Manager CSRF protection.
        try:
            payload = await admin_body(request)
        except (ValueError, UnicodeDecodeError):
            return response({"error": "Invalid CSRF token or JSON payload"}, 400)

    url = target["url"] + "/" + tail
    headers = ({"Authorization": "Bearer " + target["token"]}
               if target["token"] else {})
    # Relay only Manager-authenticated session identity. Never trust browser
    # supplied identity headers.
    headers["X-Switchboard-Session-ID"] = request.session["session_id"]
    headers["X-Switchboard-Pin-Version"] = str(request.session["pin_version"])
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
            upstream = await client.request(
                method, url, headers=headers, json=payload,
                params=list(request.query_params.multi_items()),
            )
        if len(upstream.content) > 8_000_000:
            return response({"error": "Add-on UI response too large"}, 502)
        mime = upstream.headers.get("content-type", "application/octet-stream")
        if not mime.lower().startswith(_ALLOWED_CONTENT):
            return response({"error": "Invalid add-on UI content type"}, 502)
        if upstream.status_code not in {200, 201, 202, 204, 400, 401, 403, 404, 409, 422, 500, 502, 503}:
            return response({"error": "Add-on UI returned unexpected status"}, 502)
        return Response(upstream.content, status_code=upstream.status_code, headers={
            "Cache-Control": "no-store",
            "Content-Type": mime,
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "frame-ancestors 'self'",
        })
    except httpx.HTTPError:
        return response({"error": "Add-on UI unavailable"}, 503)
