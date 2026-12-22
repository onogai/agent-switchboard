"""On-demand MCP profile applications with independent OAuth resource metadata.

Profiles are labels and tool subsets, not promises about consumer behavior.
Applications are cached for the server lifetime; Registry permissions are checked
on every tool listing and invocation, including after profile disable/deletion.
"""
from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack

from starlette.responses import PlainTextResponse
from starlette.routing import Router

from .app import _server, oauth, registry


class ProfileDispatcher:
    def __init__(self):
        self.apps = {}
        self.metadata_routers = {}
        self.lock = asyncio.Lock()
        self.stack = AsyncExitStack()
        self.started = False

    async def startup(self):
        await self.stack.__aenter__()
        self.started = True

    async def shutdown(self):
        self.started = False
        await self.stack.aclose()

    async def _get(self, profile_id):
        if oauth is None or not await asyncio.to_thread(registry.profile_enabled, profile_id):
            return None
        existing = self.apps.get(profile_id)
        if existing:
            return existing
        async with self.lock:
            existing = self.apps.get(profile_id)
            if existing:
                return existing
            if not self.started or not await asyncio.to_thread(registry.profile_enabled, profile_id):
                return None
            base_url = oauth.public_origin + "/mcp/profiles/" + profile_id
            auth, server = _server("Switchboard " + profile_id, profile_id, base_url)
            app = server.http_app(path="/")
            await self.stack.enter_async_context(app.lifespan(app))
            self.apps[profile_id] = app
            self.metadata_routers[profile_id] = Router(
                routes=auth.get_well_known_routes(mcp_path="/"))
            return app

    async def __call__(self, scope, receive, send):
        profile_id = scope.get("path_params", {}).get("profile_id")
        app = await self._get(profile_id)
        if app is None:
            await PlainTextResponse("Unknown or disabled profile", status_code=404)(scope, receive, send)
            return
        await app(scope, receive, send)

    async def metadata(self, request):
        profile_id = request.path_params["profile_id"]
        app = await self._get(profile_id)
        if app is None:
            return PlainTextResponse("Unknown or disabled profile", status_code=404)
        # Dispatch using the provider's own RFC 8414/9728 routes, not reconstructed
        # OAuth JSON that could drift from the actual provider configuration.
        from starlette.responses import Response
        chunks = []
        async def send(message):
            chunks.append(message)
        await self.metadata_routers[profile_id](request.scope, request.receive, send)
        start = next((item for item in chunks if item["type"] == "http.response.start"), None)
        if start is None:
            return PlainTextResponse("Metadata unavailable", status_code=404)
        body = b"".join(item.get("body", b"") for item in chunks
                        if item["type"] == "http.response.body")
        return Response(body, status_code=start["status"],
                        headers=dict((a.decode("latin-1"), b.decode("latin-1"))
                                     for a, b in start.get("headers", [])))
