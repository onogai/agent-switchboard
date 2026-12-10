"""Encrypted HTTP MCP credentials: persistence, API secrecy, transport and dispatch."""

import asyncio
import json
import socket
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import httpx2
import uvicorn
from fastmcp import FastMCP
from tests.key_fixture import key_environment
from mcp.types import TextContent

from gateway.registry import Registry, RegistryError
from gateway.upstream_auth import UpstreamCredentialError, decrypt_token


TOOL = {
    "name": "forecast", "description": "Weather forecast",
    "inputSchema": {"type": "object",
                    "properties": {"city": {"type": "string"}},
                    "required": ["city"]},
    "annotations": {"readOnlyHint": True, "destructiveHint": False,
                    "openWorldHint": False},
}


class UpstreamCredentialTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.enterContext(key_environment())
        # Core credential tests run with portable defaults. Only the two
        # historical Coches regression cases explicitly request legacy mode.
        self.env = patch.dict(os.environ, {
            "GATEWAY_BOOTSTRAP_LEGACY_SOURCES": "0",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.path = Path(self.temp.name) / "gateway.sqlite3"
        self.registry = Registry.provision(self.path, private_unattended=False)

    def _stored(self, source_id="previa"):
        with sqlite3.connect(self.path) as db:
            return db.execute("SELECT auth_type, auth_secret FROM sources WHERE id=?",
                              (source_id,)).fetchone()

    async def test_encrypted_persistence_and_no_secret_in_api_or_audit(self):
        token = "previa_secret_very_private_123"
        registry = self.registry
        result = registry.set_source("previa", url="http://moodle/mcp",
                                     auth_type="bearer", bearer_token=token)
        self.assertEqual("bearer", result["auth_type"])
        self.assertTrue(result["auth_configured"])
        self.assertEqual("bearer", self._stored()[0])
        self.assertNotIn(token, self._stored()[1])
        self.assertEqual(token, decrypt_token(self._stored()[1]))
        self.assertNotIn(token, json.dumps(registry.sources()))
        self.assertNotIn(token, json.dumps(registry.audit()))
        self.assertNotIn(self._stored()[1], json.dumps(registry.sources()))
        self.assertNotIn(self._stored()[1], json.dumps(registry.audit()))
        self.assertEqual(0o600, self.path.stat().st_mode & 0o777)

        # Ordinary source updates must leave the encrypted credential intact.
        original = self._stored()[1]
        registry.set_source("previa", enabled=False, auth_type="bearer")
        self.assertEqual(original, self._stored()[1])
        registry.set_source("previa", enabled=True, auth_type="bearer",
                            bearer_token="replacement_token_456")
        self.assertNotEqual(original, self._stored()[1])
        self.assertEqual("replacement_token_456", decrypt_token(self._stored()[1]))
        registry.set_source("previa", auth_type="none")
        self.assertEqual(("none", None), self._stored())
        self.assertFalse(next(x for x in registry.sources() if x["id"] == "previa")["auth_configured"])


    async def test_identical_registration_preserves_approval_and_revision(self):
        r = self.registry
        token = "unchanged_token"
        r.set_source("previa", url="http://moodle/mcp", auth_type="bearer",
                     bearer_token=token)
        r._store_discovery({"id": "previa", "bootstrap": 0}, [TOOL])
        r.set_tool("previa/forecast", {"review": True, "grants": ["interactive"]})
        r.take_refresh_requests()
        stored = self._stored()
        before = r.sources()
        tools = r.tools()
        audit = r.audit()
        r.set_source("previa", url="http://moodle/mcp", auth_type="bearer",
                     bearer_token=token)
        self.assertEqual(stored, self._stored())
        self.assertEqual(before, r.sources())
        self.assertEqual(tools, r.tools())
        self.assertEqual(audit, r.audit())
        self.assertEqual(set(), r.take_refresh_requests())
        self.assertIsNotNone(r.public_tool("previa_forecast", "interactive"))
        with self.assertRaises(RegistryError):
            r.set_source("previa", url="http://other-host/mcp",
                         auth_type="bearer", bearer_token=token)
        self.assertEqual(before, r.sources())
        with key_environment():
            with self.assertRaises(RegistryError):
                r.set_source("previa", bearer_token=token)
        self.assertEqual(stored, self._stored())

    async def test_target_refresh_skips_only_disabled_sources(self):
        r = self.registry
        r.set_source("previa", url="http://moodle/mcp")
        r.set_source("another", url="http://another/mcp")
        r.take_refresh_requests()
        r.request_refresh("previa", skip_disabled=True)
        self.assertEqual({"previa"}, r.take_refresh_requests())
        r.set_source("previa", enabled=False)
        r.request_refresh("previa", skip_disabled=True)
        self.assertEqual(set(), r.take_refresh_requests())
        with self.assertRaises(RegistryError):
            r.request_refresh("previa")
        with self.assertRaises(RegistryError):
            r.request_refresh("unknown", skip_disabled=True)

    async def test_existing_credentials_survive_registry_restart(self):
        r = self.registry
        r.set_source("previa", url="http://moodle/mcp", auth_type="bearer", bearer_token="persistent_token")
        before = self._stored()
        reopened = Registry(r.path)
        self.assertEqual(r.sources(), reopened.sources())
        self.assertEqual(before, self._stored())
        self.assertEqual("persistent_token", decrypt_token(before[1]))

    async def test_fail_closed_without_key_and_with_wrong_key(self):
        token = "unrecoverable_test_secret"
        self.registry.set_source("previa", url="http://moodle/mcp", auth_type="bearer",
                                 bearer_token=token)
        with patch.dict(os.environ, {"GATEWAY_MASTER_KEY_FILE": ""}):
            with self.assertRaises(RegistryError):
                self.registry._upstream_transport(dict(id="previa", url="http://moodle/mcp",
                    auth_type="bearer", auth_secret=self._stored()[1]))
        with key_environment():
            with self.assertRaises(UpstreamCredentialError):
                decrypt_token(self._stored()[1])
        self.assertNotIn(token, json.dumps(self.registry.audit()))

    async def test_invalid_auth_values_and_cross_origin_rebinding(self):
        registry = self.registry
        registry.set_source("previa", url="http://moodle/mcp",
                            auth_type="bearer", bearer_token="old_secret")
        with self.assertRaises(RegistryError):
            registry.set_source("previa", url="http://other-host/mcp")
        with self.assertRaises(RegistryError):
            registry.set_source("previa", url="https://moodle/mcp")
        self.assertEqual("http://moodle/mcp", self._raw_url())
        registry.set_source("previa", url="http://other-host/mcp",
                            auth_type="bearer", bearer_token="new_secret")
        self.assertEqual("http://other-host/mcp", self._raw_url())
        with self.assertRaises(RegistryError):
            registry.set_source("previa", auth_type="bearer", bearer_token="bad\nheader")
        with self.assertRaises(RegistryError):
            registry.set_source("previa", auth_type=[])
        with self.assertRaises(RegistryError):
            registry.set_source("previa", auth_type="unknown")
        with self.assertRaises(RegistryError):
            registry.set_source("previa", auth_type="none", bearer_token="secret")
        # Non-HTTP Control source also accepts the harmless auth_type='none'.
        registry.set_source("switchboard", enabled=False, auth_type="none")

    def _raw_url(self):
        with sqlite3.connect(self.path) as db:
            return db.execute("SELECT url FROM sources WHERE id='previa'").fetchone()[0]

    async def test_discovery_and_tool_dispatch_share_authenticated_transport(self):
        registry = self.registry
        token = "test_secret_sent_to_moodle"
        registry.set_source("previa", url="http://moodle/mcp",
                            auth_type="bearer", bearer_token=token)
        captures = []

        def transport(url, **kwargs):
            captures.append((url, kwargs))
            return SimpleNamespace()

        class FakeClient:
            def __init__(self, value, **kwargs):
                self.transport = value

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def list_tools_mcp(self, cursor=None):
                self_test.assertIsNone(cursor)
                return SimpleNamespace(model_dump=lambda **kwargs: {"tools": [TOOL]})

            async def call_tool(self, name, arguments, **kwargs):
                self_test.assertEqual("forecast", name)
                self_test.assertEqual({"city": "Madrid"}, arguments)
                return SimpleNamespace(content=[TextContent(type="text", text="Sun in Madrid")],
                                       structured_content=None, is_error=False)

        self_test = self
        with patch("gateway.dispatch.StreamableHttpTransport", side_effect=transport), \
             patch("gateway.discovery.Client", FakeClient), \
             patch("gateway.dispatch.Client", FakeClient):
            await registry.refresh({"previa"})
            observed = next(tool for tool in registry.tools() if tool["id"] == "previa/forecast")
            self.assertEqual("review", observed["status"])
            registry.set_tool(observed["id"], {"review": True, "grants": ["interactive"]})
            result = await registry.call(observed["id"], "interactive", {"city": "Madrid"})
        self.assertIn("Sun in Madrid", str(result.content))
        self.assertEqual(2, len(captures))
        for url, kwargs in captures:
            self.assertEqual("http://moodle/mcp", url)
            self.assertEqual(f"Bearer {token}", kwargs["headers"]["Authorization"])
            factory = kwargs["httpx_client_factory"]
            client = factory(headers=kwargs["headers"], follow_redirects=True)
            self.assertIsInstance(client, httpx2.AsyncClient)
            self.assertFalse(client.follow_redirects)
            await client.aclose()

    async def test_schema_validation_never_retrieves_external_references(self):
        registry = self.registry
        from gateway.contracts import validate_instance
        remote = {"type": "object", "properties": {"city": {
            "$ref": "https://schema.invalid/example"}}}
        local = {"type": "object", "$defs": {"city": {"type": "string"}},
                 "properties": {"city": {"$ref": "#/$defs/city"}}}
        payload = {"city": "Madrid"}

        class FakeClient:
            def __init__(self, transport, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def call_tool(self, *args, **kwargs):
                return SimpleNamespace(content=[], structured_content=payload, is_error=False)

        with patch("urllib.request.urlopen", side_effect=AssertionError("unexpected retrieval")) as fetch, \
             patch("gateway.dispatch.Client", FakeClient):
            validate_instance(payload, local)
            for name in ("public", "observed", "output", "localref"):
                with self.subTest(path=name):
                    registry.set_source(name, url="http://fixture.test/mcp")
                    descriptor = {**TOOL, "inputSchema": remote if name in ("public", "observed") else local,
                                  "outputSchema": remote if name == "output" else local}
                    registry._store_discovery({"id": name}, [descriptor])
                    tool_id = name + "/forecast"
                    # A compatible public contract may omit optional upstream fields.
                    public = {"type": "object"} if name == "observed" else descriptor["inputSchema"]
                    registry.set_tool(tool_id, {"review": True, "grants": ["interactive"],
                                      "input_schema": public})
                    if name == "localref":
                        self.assertEqual(payload, (await registry.call(tool_id, "interactive", payload)).structured_content)
                    else:
                        with self.assertRaisesRegex(RegistryError, "Unresolvable JSON Schema reference"):
                            await registry.call(tool_id, "interactive", payload)
            with self.assertRaisesRegex(RegistryError, "Unresolvable JSON Schema reference"):
                registry.create_variant("observed/forecast", public_name="fixed_city",
                    description="Fixed city", input_schema={"type": "object"},
                    fixed_args=payload)
            fetch.assert_not_called()

    async def test_retained_source_url_redacted_before_connection_without_discovery(self):
        from gateway import log_redaction
        url = "http://fixture.test/private_fixture_path?fixture_secret_query=abc"
        self.registry.set_source("retained", url=url)
        self.registry._store_discovery({"id": "retained"}, [TOOL])
        self.registry.set_tool("retained/forecast", {"review": True, "grants": ["interactive"]})
        registry = Registry(self.path)

        def transport(endpoint, **kwargs):
            self.assertEqual(url, endpoint)
            for secret in ("/private_fixture_path", "fixture_secret_query=abc"):
                self.assertNotIn(secret, log_redaction._redact("HTTP request " + secret))
            return SimpleNamespace()

        class FakeClient:
            def __init__(self, transport, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def call_tool(self, *args, **kwargs):
                return SimpleNamespace(content=[], structured_content=None, is_error=False)

        with patch("gateway.dispatch.StreamableHttpTransport", side_effect=transport) as make_transport, \
             patch("gateway.dispatch.Client", FakeClient):
            with patch.object(log_redaction, "_secrets", set()):
                await registry.call("retained/forecast", "interactive", {"city": "Madrid"})
            with patch.object(log_redaction, "_secrets", set()):
                await registry.test_connection("retained")
            self.assertEqual(2, make_transport.call_count)

    async def test_structured_response_with_json_null_output_schema_is_forwarded(self):
        registry = self.registry
        registry.set_source("moodle", url="http://moodle/mcp",
                            auth_type="bearer", bearer_token="test_bearer")
        descriptor = {
            "name": "search_users", "description": "Read user records",
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": None,
            "annotations": {"readOnlyHint": True, "destructiveHint": False,
                            "openWorldHint": False},
        }
        registry._store_discovery({"id": "moodle", "bootstrap": 0}, [descriptor])
        registry.set_tool("moodle/search_users",
                          {"review": True, "grants": ["interactive"]})
        with sqlite3.connect(self.path) as db:
            saved = db.execute("SELECT output_schema FROM tools WHERE id=?",
                               ("moodle/search_users",)).fetchone()[0]
        self.assertEqual("null", saved)  # reproduce persisted JSON null
        payload = {"users": [{"id": 42}]}

        class FakeClient:
            def __init__(self, transport, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def call_tool(self, name, arguments, **kwargs):
                return SimpleNamespace(
                    content=[TextContent(type="text", text="one user")],
                    structured_content=payload, is_error=False,
                )

        with patch("gateway.dispatch.Client", FakeClient):
            response = await registry.call("moodle/search_users", "interactive", {})
        self.assertEqual(payload, response.structured_content)
        self.assertEqual("one user", response.content[0].text)

    async def test_structured_response_validates_real_output_schema(self):
        registry = self.registry
        registry.set_source("moodle", url="http://moodle/mcp",
                            auth_type="bearer", bearer_token="test_bearer")
        descriptor = {
            "name": "search_courses", "description": "Read course records",
            "inputSchema": {"type": "object", "properties": {}},
            "outputSchema": {"type": "object", "required": ["courses"],
                             "properties": {"courses": {"type": "array"}}},
            "annotations": {"readOnlyHint": True, "destructiveHint": False,
                            "openWorldHint": False},
        }
        registry._store_discovery({"id": "moodle", "bootstrap": 0}, [descriptor])
        registry.set_tool("moodle/search_courses",
                          {"review": True, "grants": ["interactive"]})

        class FakeClient:
            def __init__(self, transport, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def call_tool(self, name, arguments, **kwargs):
                return SimpleNamespace(
                    content=[TextContent(type="text", text="invalid")],
                    structured_content={"wrong": []}, is_error=False,
                )

        from jsonschema import ValidationError
        with patch("gateway.dispatch.Client", FakeClient):
            with self.assertRaises(ValidationError):
                await registry.call("moodle/search_courses", "interactive", {})

    async def test_unsupported_legacy_credential_requires_explicit_reconfiguration(self):
        self.registry.set_source("coches", url="http://coches/mcp")
        with self.registry._connect() as db:
            db.execute("UPDATE sources SET auth_type='coches_env' WHERE id='coches'")
        with self.assertRaises(RegistryError):
            self.registry._upstream_transport({
                "id": "coches", "url": "http://coches/mcp",
                "auth_type": "coches_env", "auth_secret": None,
            })
        with self.assertRaises(RegistryError):
            self.registry.set_source("coches", auth_type="coches_env")
        self.registry.set_source("coches", auth_type="none")
        self.assertEqual("none", next(s["auth_type"] for s in self.registry.sources()
                                      if s["id"] == "coches"))

    async def test_credential_changes_block_tools_until_reapproval_even_after_discovery(self):
        r = self.registry
        r.set_source("previa", url="http://moodle/mcp", auth_type="bearer",
                     bearer_token="teacher_one")
        source = {"id": "previa", "bootstrap": 0}
        r._store_discovery(source, [TOOL])
        r.set_tool("previa/forecast", {"review": True, "grants": ["interactive"]})
        self.assertIsNotNone(r.public_tool("previa_forecast", "interactive"))
        saved = r.public_tool("previa_forecast", "interactive")
        r.set_source("previa", auth_type="bearer", bearer_token="teacher_two")
        self.assertIsNone(r.public_tool("previa_forecast", "interactive"))
        with self.assertRaises(RegistryError):
            await saved.run({"city": "Madrid"})
        # Even when a matching schema appears, discovery cannot undo the review.
        r._store_discovery(source, [TOOL])
        row = next(t for t in r.tools() if t["id"] == "previa/forecast")
        self.assertEqual("review", row["status"])
        self.assertEqual(["interactive"], row["grants"])
        r.set_tool("previa/forecast", {"review": True})
        self.assertIsNotNone(r.public_tool("previa_forecast", "interactive"))
        r.set_source("previa", auth_type="none")
        self.assertIsNone(r.public_tool("previa_forecast", "interactive"))
        r._store_discovery(source, [TOOL])
        self.assertEqual("review", next(t for t in r.tools()
                         if t["id"] == "previa/forecast")["status"])

    async def test_real_http_mcp_sends_bearer_for_initialize_list_and_call(self):
        token = "mcp_e2e_test_token"
        upstream = FastMCP("previa-integration")

        @upstream.tool
        def forecast(city: str) -> str:
            return "Sun in " + city

        http_app = upstream.http_app(path="/mcp", stateless_http=True)
        observed = []

        async def guarded(scope, receive, send):
            if scope["type"] == "http" and scope["path"].startswith("/mcp"):
                headers = dict(scope["headers"])
                observed.append((scope["method"], headers.get(b"authorization")))
                if headers.get(b"authorization") != ("Bearer " + token).encode():
                    await send({"type": "http.response.start", "status": 401, "headers": []})
                    await send({"type": "http.response.body", "body": b"Unauthorized"})
                    return
            await http_app(scope, receive, send)

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen(128)
        server = uvicorn.Server(uvicorn.Config(
            guarded, log_level="error", lifespan="on",
        ))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            for _ in range(100):
                if server.started:
                    break
                await asyncio.sleep(0.02)
            self.assertTrue(server.started)
            r = self.registry
            endpoint = f"http://127.0.0.1:{sock.getsockname()[1]}/mcp"
            r.set_source("previa", url=endpoint, auth_type="bearer", bearer_token=token)
            await r.refresh({"previa"})
            self.assertEqual("online", next(s for s in r.sources()
                             if s["id"] == "previa")["status"])
            row = next(t for t in r.tools() if t["id"] == "previa/forecast")
            r.set_tool(row["id"], {"review": True, "grants": ["interactive"]})
            output = await r.public_tool("previa_forecast", "interactive").run(
                {"city": "Madrid"})
            self.assertIn("Sun in Madrid", str(output.content))
            # Both the discovery and call connections perform MCP initialization.
            self.assertGreaterEqual(len([m for m, _ in observed if m == "POST"]), 4)
            self.assertTrue(observed)
            self.assertEqual({("Bearer " + token).encode()},
                             {header for _, header in observed})
        finally:
            server.should_exit = True
            await task
            sock.close()


class AdminCredentialTests(unittest.IsolatedAsyncioTestCase):
    async def test_admin_source_token_is_write_only(self):
        from infrastructure_admin.app import AdminConfig, create_app
        from infrastructure_admin.auth import initialize, set_pin

        with tempfile.TemporaryDirectory() as directory, \
             key_environment():
            root = Path(directory)
            config = AdminConfig(gateway_db_path=root / "gateway.sqlite3",
                                                                  admin_db_path=root / "admin.sqlite3",
                                 session_secret="s" * 40, pin_pepper="p" * 40,
                                 static_dir=root, secure_cookie=False)
            initialize(config.admin_db_path)
            Registry.provision(config.gateway_db_path, private_unattended=False)
            set_pin("123456", config.pin_pepper, config.admin_db_path)
            app = create_app(config)
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                session = (await client.get("/admin/api/session")).json()
                logged = await client.post("/admin/api/login",
                                           json={"pin": "123456"},
                                           headers={"x-csrf-token": session["csrf_token"]})
                self.assertEqual(200, logged.status_code)
                headers = {"x-csrf-token": logged.json()["csrf_token"]}
                token = "moodle_static_supersecret"
                saved = await client.put("/admin/api/gateway/sources/previa", headers=headers,
                                         json={"url": "http://moodle/mcp", "auth_type": "bearer",
                                               "bearer_token": token, "enabled": True})
                self.assertEqual(200, saved.status_code, saved.text)
                self.assertTrue(saved.json()["auth_configured"])
                all_sources = await client.get("/admin/api/gateway/sources")
                audit = await client.get("/admin/api/gateway/audit")
                for response in [saved, all_sources, audit]:
                    self.assertNotIn(token, response.text)
                    self.assertNotIn("gAAAA", response.text)
                self.assertEqual(400, (await client.put(
                    "/admin/api/gateway/sources/previa", headers=headers,
                    json={"auth_type": "bearer", "bearer_token": "invalid\n"})).status_code)


if __name__ == "__main__":
    unittest.main()
