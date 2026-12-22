"""Each MCP connection has separate OAuth discovery and transport routes."""

import importlib
import os
import tempfile
import unittest
from unittest.mock import patch

import httpx


class GatewayRouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_mcp_oauth_routes_are_distinct(self):
        with tempfile.TemporaryDirectory() as temporary:
            environment = {
                "GOOGLE_CLIENT_ID": "test-client",
                "GOOGLE_CLIENT_SECRET": "test-secret",
                "JWT_SIGNING_KEY": "test-signing-key-long-enough",
                "ALLOWED_GOOGLE_EMAIL": "test@example.com",
                "PUBLIC_BASE_URL": "https://switchboard.example.test",
                "XDG_DATA_HOME": temporary,
            }
            from tests.key_fixture import key_environment
            with patch.dict(os.environ, environment), key_environment():
                from gateway.registry import Registry
                from pathlib import Path
                registry = Registry.provision(Path(temporary) / "gateway.sqlite3", private_unattended=False)
                registry.set_oauth(dict(public_origin="https://switchboard.example.test", client_id="test-client", allowed_email="test@example.com", client_secret="test-secret"))
                server = importlib.import_module("gateway.server")
                async with server.app.router.lifespan_context(server.app):
                    transport = httpx.ASGITransport(app=server.app)
                    async with httpx.AsyncClient(transport=transport, base_url="https://switchboard.example.test") as client:
                        interactive = await client.get("/mcp/interactive/")
                        unattended = await client.get("/mcp/unattended/")
                        unknown = await client.get("/mcp/profiles/not-configured/")
                        interactive_metadata = await client.get("/.well-known/oauth-protected-resource/mcp/interactive/")
                        unattended_metadata = await client.get("/.well-known/oauth-protected-resource/mcp/unattended/")
                        interactive_authorization = await client.get("/.well-known/oauth-authorization-server/mcp/interactive")
                        unattended_authorization = await client.get("/.well-known/oauth-authorization-server/mcp/unattended")
                        original = registry.oauth_config()
                        registry.set_oauth(dict(public_origin="https://new.example.test", client_id="new-client", allowed_email="new@example.test"))
                        self.assertEqual(original.signing_key, registry.oauth_config().signing_key)
                        self.assertEqual(original, server.oauth)
                        server.registry.create_profile("maintenance", "Maintenance")
                        dynamic = await client.get("/mcp/profiles/maintenance/")
                        dynamic_meta = await client.get(
                            "/.well-known/oauth-protected-resource/mcp/profiles/maintenance/")
                        dynamic_auth = await client.get(
                            "/.well-known/oauth-authorization-server/mcp/profiles/maintenance")
                        self.assertEqual(401, dynamic.status_code)
                        self.assertEqual(200, dynamic_meta.status_code, dynamic_meta.text)
                        self.assertEqual(
                            "https://switchboard.example.test/mcp/profiles/maintenance/",
                            dynamic_meta.json()["resource"])
                        self.assertEqual(200, dynamic_auth.status_code, dynamic_auth.text)
                        server.registry.set_profile("unattended", public_oauth_enabled=False)
                        for path in ("/mcp/unattended", "/mcp/unattended/",
                                     "/mcp/unattended/token",
                                     "/mcp/profiles/unattended/",
                                     "/.well-known/oauth-protected-resource/mcp/unattended/",
                                     "/.well-known/oauth-authorization-server/mcp/unattended"):
                            self.assertEqual(404, (await client.get(path)).status_code, path)
                        self.assertEqual(401, (await client.get("/mcp/interactive/")).status_code)
                        server.registry.set_profile("unattended", public_oauth_enabled=True)
                        server.registry.set_profile("interactive", public_oauth_enabled=False)
                        for path in ("/mcp/interactive/",
                                     "/mcp/profiles/interactive/",
                                     "/.well-known/oauth-protected-resource/mcp/interactive/"):
                            self.assertEqual(404, (await client.get(path)).status_code, path)
                        self.assertEqual(401, (await client.get("/mcp/unattended/")).status_code)
                        server.registry.set_profile("interactive", public_oauth_enabled=True)
                        server.registry.set_profile("maintenance", enabled=False)
                        disabled = await client.get("/mcp/profiles/maintenance/")
                        self.assertEqual(404, disabled.status_code)
                        self.assertEqual(404, (await client.get(
                            "/.well-known/oauth-protected-resource/mcp/profiles/maintenance/")).status_code)

                self.assertEqual(401, interactive.status_code)
                self.assertEqual(401, unattended.status_code)
                self.assertEqual(404, unknown.status_code)
                self.assertEqual("https://switchboard.example.test/mcp/interactive/", interactive_metadata.json()["resource"])
                self.assertEqual("https://switchboard.example.test/mcp/unattended/", unattended_metadata.json()["resource"])

                self.assertEqual("https://switchboard.example.test/mcp/interactive", interactive_authorization.json()["issuer"])
                self.assertEqual("https://switchboard.example.test/mcp/unattended", unattended_authorization.json()["issuer"])
