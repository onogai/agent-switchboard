"""Private-only MCP boundary; reuse RegistryProvider and FastMCP tool dispatch."""
from __future__ import annotations

import asyncio
import sqlite3

from fastmcp import FastMCP
from fastmcp.server.dependencies import get_http_request
from starlette.responses import PlainTextResponse

from .registry import RegistryAccessDenied, RegistryProvider
from .tool_mode import ToolModeMiddleware

_PROFILE = "switchboard.private_mcp.profile"


class PrivateBearerGate:
    def __init__(self, app, registry):
        self.app = app
        self.registry = registry

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})
        if scope["type"] != "http":
            return
        if scope["path"] != "/mcp":
            return await PlainTextResponse("Not found", status_code=404)(scope, receive, send)
        headers = scope.get("headers", [])
        values = [value for key, value in headers if key.lower() == b"authorization"]
        try:
            if len(values) != 1:
                raise RegistryAccessDenied("Invalid private MCP credential")
            scheme, separator, token = values[0].decode("ascii").partition(" ")
            if scheme.lower() != "bearer" or not separator:
                raise RegistryAccessDenied("Invalid private MCP credential")
            profile = await asyncio.to_thread(self.registry.authenticate_private_token, token)
        except (RegistryAccessDenied, UnicodeError):
            return await PlainTextResponse("Private MCP authentication required", status_code=401,
                                           headers={"WWW-Authenticate": "Bearer"})(scope, receive, send)
        except (sqlite3.Error, OSError):
            return await PlainTextResponse("Private MCP authentication unavailable",
                                           status_code=503)(scope, receive, send)
        if any(key.lower() == b"mcp-session-id" for key, _ in headers):
            return await PlainTextResponse("Private MCP does not use session IDs",
                                           status_code=400)(scope, receive, send)
        scope = dict(scope)
        scope[_PROFILE] = profile
        # FastMCP receives only the authenticated profile, not the credential.
        scope["headers"] = [(key, value) for key, value in headers
                            if key.lower() != b"authorization"]
        return await self.app(scope, receive, send)


class PrivateRegistryProvider(RegistryProvider):
    def __init__(self, registry):
        super().__init__(registry, None)

    def _request_profile(self):
        try:
            return get_http_request().scope.get(_PROFILE)
        except RuntimeError:
            return None


def build_private_app(registry):
    server = FastMCP("Switchboard Private", middleware=[ToolModeMiddleware()])
    server.add_provider(PrivateRegistryProvider(registry))
    # Stateless HTTP is already supported by the pinned FastMCP and the
    # existing ToolModeMiddleware. Public transports remain unchanged.
    app = server.http_app(path="/mcp", stateless_http=True, json_response=True)
    app.add_middleware(PrivateBearerGate, registry=registry)
    return app
