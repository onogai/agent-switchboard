"""Real MCP HTTP dispatch and authorization with disposable credentials."""
import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from tests.key_fixture import key_environment
from gateway.private_mcp import build_private_app
from fastmcp import Client, FastMCP
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier
from fastmcp.server.middleware import AuthMiddleware
from mcp.types import ToolAnnotations

from gateway.auth import allowed_google_account
from types import SimpleNamespace
from gateway.registry import Registry, RegistryProvider
from gateway.tool_mode import ToolModeMiddleware

HEADER = "X-Switchboard-Tool-Mode"
INIT = {"protocolVersion": "2025-03-26", "capabilities": {},
        "clientInfo": {"name": "direct-mode-test", "version": "1"}}
SOURCE = "directfixture"
TARGET = SOURCE + "_status"
PINNED = SOURCE + "_pinned"
PRIVATE = SOURCE + "_private"
WRAPPER = "sb_catalog_" + SOURCE + "_call"
SEARCH = "sb_catalog_" + SOURCE + "_search"
SCOPES = ["openid", "https://www.googleapis.com/auth/userinfo.email"]


class DirectModeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.registry = Registry.provision(Path(temp.name) / "gateway.sqlite3", private_unattended=False)
        self.calls = []
        upstream = FastMCP("fixture", instructions="Fixture guidance")

        @upstream.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
        def status(city: str) -> str:
            self.calls.append(city)
            return "Status: " + city

        @upstream.tool
        def pinned() -> str:
            return "pinned"

        @upstream.tool
        def private() -> str:
            return "private"

        @upstream.tool
        def pending() -> str:
            return "not reviewed"

        @upstream.tool
        def disabled() -> str:
            return "disabled"

        r = self.registry
        r.set_source(SOURCE, url="http://fixture.invalid/mcp")
        async with Client(upstream) as client:
            descriptors = [t.model_dump(by_alias=True, exclude_none=True)
                           for t in await client.list_tools()]
        r._store_discovery({"id": SOURCE, "bootstrap": False}, descriptors,
                           upstream_instructions="Fixture guidance")
        for name in ("status", "pinned", "disabled"):
            r.set_tool(SOURCE + "/" + name, {"review": True, "grants": ["unattended"]})
        r.set_tool(SOURCE + "/private", {"review": True, "grants": ["interactive"]})
        r.set_tool(SOURCE + "/pinned", {"pinned": True})
        # A previously granted tool disappears from the observed catalog.
        r._store_discovery({"id": SOURCE, "bootstrap": False},
                           [t for t in descriptors if t["name"] != "disabled"],
                           upstream_instructions="Fixture guidance")
        r.set_source(SOURCE, discovery_mode="catalog")
        upstream_patch = patch.object(r, "_upstream_transport", return_value=upstream)
        upstream_patch.start()
        self.addCleanup(upstream_patch.stop)
        email = patch.dict(os.environ, {"ALLOWED_GOOGLE_EMAIL": "allowed@example.test"})
        email.start()
        self.addCleanup(email.stop)

    def _app(self, *, stateless=False):
        claims = {"client_id": "fixture", "scopes": SCOPES, "email_verified": True,
                  "email": "allowed@example.test"}
        auth = StaticTokenVerifier({"allowed": claims, "other": {**claims, "client_id": "other"},
                                    "wrong-email": {**claims, "email": "wrong@example.test"},
                                    "unverified": {**claims, "email_verified": False}},
                                   required_scopes=SCOPES)
        gateway = FastMCP("fixture gateway", auth=auth, middleware=[
            ToolModeMiddleware(), AuthMiddleware(auth=allowed_google_account(SimpleNamespace(allowed_email='allowed@example.test')))])
        gateway.add_provider(RegistryProvider(self.registry, "unattended", {SOURCE}))
        return gateway.http_app(path="/mcp", json_response=True, stateless_http=stateless)

    async def _rpc(self, client, method, params=None, *, mode=None, session=None, bearer="allowed",
                   notification=False, extra=None):
        headers = {"Accept": "application/json, text/event-stream"}
        if bearer is not None:
            headers["Authorization"] = "Bearer " + bearer
        if mode is not None:
            headers[HEADER] = mode
        if session:
            headers.update({"Mcp-Session-Id": session, "Mcp-Protocol-Version": INIT["protocolVersion"]})
        if extra:
            headers.update(extra)
        body = {"jsonrpc": "2.0", "method": method}
        if not notification:
            body["id"] = 1
        if params is not None:
            body["params"] = params
        return await client.post("/mcp", headers=headers, json=body)

    def _result(self, response):
        self.assertEqual(200, response.status_code, response.text)
        body = response.json()
        self.assertNotIn("error", body, body)
        return body["result"]

    def _denied(self, response):
        if response.status_code >= 400:
            return
        body = response.json()
        self.assertTrue("error" in body or body.get("result", {}).get("isError"), body)

    async def _initialize(self, client, mode=None, bearer="allowed"):
        response = await self._rpc(client, "initialize", INIT, mode=mode, bearer=bearer)
        self._result(response)
        session = response.headers.get("mcp-session-id")
        self.assertTrue(session)
        response = await self._rpc(client, "notifications/initialized", mode=mode, session=session,
                                   bearer=bearer, notification=True)
        self.assertEqual(202, response.status_code, response.text)
        return session

    async def test_stateful_http_modes_contracts_and_live_authorization(self):
        app = self._app()
        async with app.lifespan(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://fixture.test") as client:
                legacy = await self._initialize(client)
                direct = await self._initialize(client, "direct")
                async def rpc(method, params=None, *, session=direct, mode="direct", **kw):
                    return await self._rpc(client, method, params, session=session, mode=mode, **kw)

                listed = self._result(await rpc("tools/list"))["tools"]
                tools = {t["name"]: t for t in listed}
                self.assertEqual({TARGET, PINNED}, set(tools))
                legacy_tools = {t["name"]: t for t in self._result(await rpc(
                    "tools/list", session=legacy, mode=None))["tools"]}
                self.assertIn(PINNED, legacy_tools)
                self.assertIn(WRAPPER, legacy_tools)
                self.assertNotIn(TARGET, legacy_tools)
                schema = self._result(await rpc("tools/call", {"name": SEARCH,
                    "arguments": {"name": TARGET}}, session=legacy, mode=None))
                # Same published contract (including _task_id and annotations).
                expected = schema["structuredContent"]["tool"]
                for key in ("name", "description", "inputSchema", "outputSchema", "annotations", "title", "_meta"):
                    self.assertEqual(expected.get(key), tools[TARGET].get(key), key)
                task_id = "a" * 32
                args = {"city": "Malaga", "_task_id": task_id}
                result = self._result(await rpc("tools/call", {"name": TARGET, "arguments": args}))
                self.assertFalse(result.get("isError"), result)
                self.assertIn("Status: Malaga", str(result["content"]))
                legacy_result = self._result(await rpc("tools/call", {"name": WRAPPER,
                    "arguments": {"name": TARGET, "arguments": {"city": "Malaga"}, "_task_id": task_id}},
                    session=legacy, mode=None))
                self.assertEqual(result["content"], legacy_result["content"])
                self.assertEqual(2, self.registry.activity(tool_id=SOURCE + "/status",
                    task_id=task_id)["summary"]["calls"])

                for name, arguments in ((TARGET, {"city": 1}), (PRIVATE, {}),
                    (WRAPPER, {"name": TARGET, "arguments": {"city": "Madrid"}})):
                    self._denied(await rpc("tools/call", {"name": name, "arguments": arguments}))
                self._denied(await rpc("tools/call", {"name": TARGET, "arguments": {"city": "Madrid"}},
                                       session=legacy, mode=None))
                for session, mode in ((direct, None), (legacy, "direct"), (direct, "unsupported"),
                                      (direct, ""), (direct, "direct,direct")):
                    response = await rpc("tools/list", session=session, mode=mode)
                    self._denied(response)
                self._denied(await rpc("tools/call", {"name": TARGET, "arguments": {"city": "Madrid"}},
                                       session=direct, mode=None))
                self._denied(await rpc("tools/call", {"name": TARGET, "arguments": {"city": "Madrid"}},
                                       bearer="other"))
                unauth = await rpc("tools/list", bearer=None)
                self.assertEqual(401, unauth.status_code)
                wrong = await self._initialize(client, "direct", bearer="wrong-email")
                self.assertEqual([], self._result(await rpc("tools/list", session=wrong,
                    bearer="wrong-email"))["tools"])
                self._denied(await rpc("tools/call", {"name": TARGET, "arguments": {"city": "Madrid"}},
                                       session=wrong, bearer="wrong-email"))

                self.registry.set_grant(SOURCE + "/status", "unattended", False)
                self.assertEqual({PINNED}, {t["name"] for t in self._result(await rpc("tools/list"))["tools"]})
                self._denied(await rpc("tools/call", {"name": TARGET, "arguments": {"city": "Madrid"}}))
                self.registry.set_source(SOURCE, enabled=False)
                self.assertEqual([], self._result(await rpc("tools/list"))["tools"])
                self.assertEqual(["Malaga", "Malaga"], self.calls)

    async def test_stateless_mode_and_invalid_header(self):
        app = self._app(stateless=True)
        async with app.lifespan(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://fixture.test") as client:
                direct = self._result(await self._rpc(client, "tools/list", mode="direct"))
                self.assertEqual({TARGET, PINNED}, {t["name"] for t in direct["tools"]})
                legacy = self._result(await self._rpc(client, "tools/list"))
                self.assertIn(WRAPPER, {t["name"] for t in legacy["tools"]})
                self.assertNotIn(TARGET, {t["name"] for t in legacy["tools"]})
                self._denied(await self._rpc(client, "tools/list", mode="legacy"))
                self._denied(await self._rpc(client, "tools/call",
                    {"name": TARGET, "arguments": {"city": "Malaga"}}, bearer=None, mode="direct"))
                self.assertEqual([], self.calls)

    async def test_private_bearer_dispatch_isolation_and_live_permissions(self):
        r = self.registry
        with key_environment():
            for profile in ("interactive", "unattended"):
                r.set_profile(profile, private_token_enabled=True)
            a = r.private_profile_token("unattended")
            b = r.private_profile_token("interactive")
            # Discover without legacy bootstrap grants; authorize exactly one tool.
            await r._refresh_source({"id": "switchboard", "kind": "control", "bootstrap": 0})
            r.set_tool("switchboard/set_tool_grant", {"review": True, "grants": ["interactive"]})
            admin_tool = next(t["public_name"] for t in r.tools() if t["id"] == "switchboard/set_tool_grant")
            app = build_private_app(r)
            async with app.lifespan(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                             base_url="http://fixture.test") as client:
                    for token in (a, b):
                        response = await self._rpc(client, "initialize", INIT, mode="direct", bearer=token)
                        self._result(response)
                        self.assertNotIn("mcp-session-id", response.headers)
                        self.assertEqual(202, (await self._rpc(client, "notifications/initialized",
                            mode="direct", bearer=token, notification=True)).status_code)
                    async def names(token):
                        result = self._result(await self._rpc(client, "tools/list", mode="direct", bearer=token))
                        return {tool["name"] for tool in result["tools"]}
                    results = await asyncio.gather(*(names(token) for token in (a, b) * 4))
                    self.assertEqual([{TARGET, PINNED}, {PRIVATE, admin_tool}] * 4, results)
                    result = self._result(await self._rpc(client, "tools/call",
                        {"name": TARGET, "arguments": {"city": "Malaga"}}, mode="direct", bearer=a))
                    self.assertFalse(result.get("isError"), result)
                    self._denied(await self._rpc(client, "tools/call",
                        {"name": TARGET, "arguments": {"city": "Madrid"}}, mode="direct", bearer=b))
                    self._denied(await self._rpc(client, "tools/call",
                        {"name": admin_tool, "arguments": {"tool_id": SOURCE + "/status",
                         "profile_id": "interactive", "enabled": True}}, mode="direct", bearer=a))
                    legacy = self._result(await self._rpc(client, "tools/list", bearer=a))
                    self.assertIn(WRAPPER, {tool["name"] for tool in legacy["tools"]})
                    for bad in (None, "invalid"):
                        self.assertEqual(401, (await self._rpc(client, "tools/list", bearer=bad)).status_code)
                    self.assertEqual(400, (await self._rpc(client, "tools/list", bearer=a,
                        session="forged")).status_code)
                    r.set_grant(SOURCE + "/status", "unattended", False)
                    self.assertEqual({PINNED}, await names(a))
                    r.set_profile("unattended", private_token_enabled=False)
                    self.assertEqual(401, (await self._rpc(client, "tools/list", bearer=a)).status_code)
                    self.assertEqual({PRIVATE, admin_tool}, await names(b))
                    r.set_profile("unattended", private_token_enabled=True)
                    self.assertEqual({PINNED}, await names(a))
                    self.assertEqual(["Malaga"], self.calls)
