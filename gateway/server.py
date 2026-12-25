"""Serve MCP profile resources in one gateway process."""

import asyncio
import signal
import time
from contextlib import AsyncExitStack, asynccontextmanager, nullcontext

import uvicorn
from starlette.applications import Starlette
from starlette.responses import RedirectResponse, JSONResponse
from starlette.routing import Mount, Route

from gateway.discovery_loop import refresh_loop
from gateway.host_worker import HostWorker
from gateway.host_deployments import list_deployments, fence_physical_transition
from gateway.host_physical import read_physical_state
from gateway.host_operations import OperationStore
from gateway.profile_dispatch import ProfileDispatcher
from gateway.ingress import IngressMiddleware
from gateway.private_mcp import build_private_app
from gateway.public_profile_gate import PublicProfileGate
from gateway.protocol_debug import ProtocolDebugMiddleware

from gateway.app import (
    interactive_auth,
    interactive_mcp,
    registry,
    oauth,
    unattended_auth,
    unattended_mcp,
)

interactive_app = interactive_mcp.http_app(path="/") if interactive_mcp is not None else None
unattended_app = unattended_mcp.http_app(path="/") if unattended_mcp is not None else None
profile_dispatch = ProfileDispatcher()


@asynccontextmanager
async def lifespan(_app):
    # Existing remote catalogs are persisted. Never probe all upstreams just
    # because Core restarted; only new/changed sources need initial discovery.
    # A managed Host may have stopped on daemon reboot while its last
    # observation and catalog were retained. Fence before serving/discovery.
    if await asyncio.to_thread(read_physical_state, registry) is not None:
        await asyncio.to_thread(fence_physical_transition, registry._connect)
    await registry.refresh_on_startup()
    refresh_task = asyncio.create_task(refresh_loop(registry))
    host_store = OperationStore.for_registry(registry)
    has_host_state = host_store.path.exists() or bool(await asyncio.to_thread(list_deployments, registry._connect))
    host_task = (asyncio.create_task(HostWorker(registry, host_store).run_isolated())
                 if has_host_state else None)
    # Starlette does not start the lifespans of mounted sub-applications.
    async with AsyncExitStack() as stack:
        if oauth is not None:
            await stack.enter_async_context(interactive_app.lifespan(interactive_app))
            await stack.enter_async_context(unattended_app.lifespan(unattended_app))
            await profile_dispatch.startup()
        try:
            yield
        finally:
            if oauth is not None:
                await profile_dispatch.shutdown()
            refresh_task.cancel()
            if host_task is not None:
                host_task.cancel()
            try:
                await refresh_task
            except asyncio.CancelledError:
                pass
            finally:
                if host_task is not None:
                    await asyncio.gather(host_task, return_exceptions=True)


async def health(_request):
    return JSONResponse({"ready": True, "oauth_configured": oauth is not None})


# Serve OAuth discovery only when the startup snapshot is configured.
interactive_discovery_routes = [
    route for route in interactive_auth.get_well_known_routes(mcp_path="/")
    if route.path.endswith(("/mcp/interactive", "/mcp/interactive/"))
] if oauth is not None else []
unattended_discovery_routes = [
    route for route in unattended_auth.get_well_known_routes(mcp_path="/")
    if route.path.endswith(("/mcp/unattended", "/mcp/unattended/"))
] if oauth is not None else []
app = Starlette(
    routes=[Route('/healthz', health)] + ([
        *interactive_discovery_routes,
        *unattended_discovery_routes,
        # Root-level OAuth metadata is resolved by the same auth provider that
        # serves each dynamically configured profile endpoint.
        Route("/.well-known/oauth-protected-resource/mcp/profiles/{profile_id}", profile_dispatch.metadata),
        Route("/.well-known/oauth-protected-resource/mcp/profiles/{profile_id}/{tail:path}", profile_dispatch.metadata),
        Route("/.well-known/oauth-authorization-server/mcp/profiles/{profile_id}", profile_dispatch.metadata),
        Route("/mcp/profiles/{profile_id}", lambda request: RedirectResponse(
            "/mcp/profiles/" + request.path_params["profile_id"] + "/", status_code=308)),
        Mount("/mcp/profiles/{profile_id}", app=profile_dispatch),
        Route("/mcp/interactive", lambda _: RedirectResponse("/mcp/interactive/", status_code=308)),
        Mount("/mcp/interactive", app=interactive_app),
        Route("/mcp/unattended", lambda _: RedirectResponse("/mcp/unattended/", status_code=308)),
        Mount("/mcp/unattended", app=unattended_app),
    ] if oauth is not None else []),
    lifespan=lifespan,
)


# Refresh lazily, at most once per second while MCP traffic is active.
_debug_enabled = False
_debug_checked = float("-inf")
_debug_lock = asyncio.Lock()


async def refresh_protocol_debug():
    global _debug_enabled, _debug_checked
    if time.monotonic() - _debug_checked < 1:
        return
    async with _debug_lock:
        if time.monotonic() - _debug_checked < 1:
            return
        try:
            settings = await asyncio.to_thread(registry.gateway_settings)
            _debug_enabled = settings["protocol_debug_enabled"]
        except Exception:
            _debug_enabled = False
        finally:
            _debug_checked = time.monotonic()


def protocol_debug_enabled():
    return _debug_enabled


app.add_middleware(ProtocolDebugMiddleware, enabled=protocol_debug_enabled, refresh=refresh_protocol_debug)
app.add_middleware(PublicProfileGate, registry=registry)
app.add_middleware(IngressMiddleware, path=registry.path)
private_app = build_private_app(registry)


class _ManagedServer(uvicorn.Server):
    # The supervisor owns process signal handling for both listeners.
    def capture_signals(self):
        return nullcontext()

    def install_signal_handlers(self):
        # Compatibility with older Uvicorn releases.
        return None


async def serve():
    servers = [
        _ManagedServer(uvicorn.Config(app, host="0.0.0.0", port=8766,
                                      proxy_headers=False, lifespan="on")),
        _ManagedServer(uvicorn.Config(private_app, host="0.0.0.0", port=8767,
                                      proxy_headers=False, lifespan="on", access_log=False)),
    ]
    loop = asyncio.get_running_loop()
    stopping = False

    def stop():
        nonlocal stopping
        stopping = True
        for server in servers:
            server.should_exit = True

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop)
    tasks = [asyncio.create_task(server.serve()) for server in servers]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        unexpected = not stopping
        stop()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result
        if unexpected:
            raise RuntimeError("Core MCP listener exited unexpectedly")
    finally:
        stop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.remove_signal_handler(sig)


if __name__ == "__main__":
    asyncio.run(serve())
