"""Profile endpoints backed by one persistent public-tool registry."""

from fastmcp import FastMCP
from fastmcp.server.middleware import AuthMiddleware

from .auth import google_provider, allowed_google_account
from .registry import Registry, RegistryProvider
from .tool_mode import ToolModeMiddleware


registry = Registry()
registry.validate()
oauth = registry.oauth_config()


def _server(name: str, profile: str, base_url: str):
    if oauth is None:
        raise RuntimeError("OAuth is not configured")
    auth = google_provider(oauth, base_url=base_url)
    server = FastMCP(
        name,
        instructions=(
            "The gateway owns stable public tool contracts. Tools in this catalog "
            "are allowed for this connection. Follow each tool's description and "
            "report errors rather than guessing a replacement action."
        ),
        auth=auth,
        middleware=[ToolModeMiddleware(), AuthMiddleware(auth=allowed_google_account(oauth))],
    )
    server.add_provider(RegistryProvider(registry, profile))
    return auth, server


# No public FastMCP application is constructed without OAuth.
interactive_auth = interactive_mcp = unattended_auth = unattended_mcp = None
if oauth is not None:
    interactive_auth, interactive_mcp = _server("Switchboard Interactive", "interactive",
                                                oauth.public_origin + "/mcp/interactive")
    unattended_auth, unattended_mcp = _server("Switchboard Unattended", "unattended",
                                              oauth.public_origin + "/mcp/unattended")
