"""Enforce current OAuth transport permission at the public ASGI boundary."""
from __future__ import annotations

import asyncio
import sqlite3

from starlette.responses import PlainTextResponse


def public_profile(path: str) -> str:
    # Match the same path segments as server.py's mounts and metadata routes.
    # The established interactive alias and its discovery use interactive.
    parts = path.split("/")
    if len(parts) >= 3 and parts[1] == ".well-known" and parts[2] in {
        "oauth-protected-resource", "oauth-authorization-server", "openid-configuration",
    }:
        parts = ["", *parts[3:]]
    if len(parts) >= 4 and parts[1:3] == ["mcp", "profiles"]:
        return parts[3]
    if len(parts) >= 3 and parts[1:3] == ["mcp", "unattended"]:
        return "unattended"
    # The interactive alias uses the interactive profile.
    return "interactive"


class PublicProfileGate:
    def __init__(self, app, registry):
        self.app = app
        self.registry = registry

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] == "/healthz":
            return await self.app(scope, receive, send)
        try:
            allowed = await asyncio.to_thread(self.registry.profile_oauth_enabled,
                                              public_profile(scope["path"]))
        except (sqlite3.Error, OSError):
            return await PlainTextResponse("OAuth profile policy unavailable",
                                           status_code=503)(scope, receive, send)
        if not allowed:
            return await PlainTextResponse("Unknown or disabled OAuth profile",
                                           status_code=404)(scope, receive, send)
        return await self.app(scope, receive, send)
