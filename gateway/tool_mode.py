"""Request-local exposure preference; never an authorization decision."""
from contextvars import ContextVar

from fastmcp.server.dependencies import get_http_request
from fastmcp.server.middleware import Middleware
from mcp import MCPError
from mcp.types import INVALID_PARAMS

HEADER = "x-switchboard-tool-mode"
_STATE_KEY = "switchboard.tool_mode"
direct_tool_mode = ContextVar("switchboard_direct_tool_mode", default=False)


def _mode(headers):
    values = headers.getlist(HEADER)
    if not values:
        return "legacy"
    if values == ["direct"]:
        return "direct"
    # Reject duplicates, empty or unknown values without echoing caller input.
    raise MCPError(code=INVALID_PARAMS, message="Unsupported X-Switchboard-Tool-Mode; use direct or omit the header")


class ToolModeMiddleware(Middleware):
    async def on_message(self, context, call_next):
        try:
            request = get_http_request()
        except RuntimeError:
            # Internal/in-memory tools keep the legacy behavior.
            return await call_next(context)

        mode = _mode(request.headers)
        ctx = context.fastmcp_context
        # The SDK owns session identity, authentication, and expiry. Use its
        # existing FastMCP session-scoped state, not a second session registry.
        # Modern/stateless transports without a session ID select per request.
        if context.method == "initialize" or request.headers.get("mcp-session-id"):
            if ctx is None:
                raise MCPError(code=INVALID_PARAMS, message="MCP session context unavailable")
            bound = await ctx.get_state(_STATE_KEY)
            if context.method != "initialize" and bound is None:
                raise MCPError(code=INVALID_PARAMS, message="Tool mode session state unavailable; reconnect")
            if bound is not None and bound != mode:
                raise MCPError(code=INVALID_PARAMS, message="Tool mode cannot change within an MCP session; reconnect")
            # Refresh the existing session-state TTL for active sessions.
            await ctx.set_state(_STATE_KEY, mode)

        token = direct_tool_mode.set(mode == "direct")
        try:
            return await call_next(context)
        finally:
            direct_tool_mode.reset(token)
