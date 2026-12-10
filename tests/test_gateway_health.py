"""No polling, explicit connection probes, and call-derived MCP health."""
import asyncio
import os
import threading
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from gateway.health_status import failure_health, retry_after_utc
from gateway.registry import Registry


TOOL = {
    "name": "faq_search", "description": "Find an FAQ",
    "inputSchema": {"type": "object", "properties": {}},
    "annotations": {"readOnlyHint": True, "destructiveHint": False,
                    "openWorldHint": True},
}


class HealthTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        environment = patch.dict(os.environ, {
            "GATEWAY_BOOTSTRAP_LEGACY_SOURCES": "0",
            "GATEWAY_MINIMAL_LOCAL_TOOLS": "1",
        })
        environment.start()
        self.addCleanup(environment.stop)
        self.r = Registry.provision(Path(self.tmp.name) / "registry.db", private_unattended=False)
        self.r.set_source("carjet", url="http://carjet.test/mcp")
        with self.r._connect() as db:
            source = dict(db.execute("SELECT * FROM sources WHERE id='carjet'").fetchone())
        self.r._store_discovery(source, [TOOL])
        self.r.set_tool("carjet/faq_search", {"review": True, "grants": ["interactive"]})
        self.r.take_refresh_requests()

    def source(self):
        return next(s for s in self.r.sources() if s["id"] == "carjet")

    def test_rate_limit_retry_after_is_safely_parsed(self):
        now = datetime(2026, 11, 21, 12, 0, tzinfo=timezone.utc)
        self.assertEqual("2026-11-21T13:00:00+00:00", retry_after_utc("3600", now))
        self.assertEqual("2026-11-21T13:00:00+00:00",
                         retry_after_utc("Sat, 21 Nov 2026 13:00:00 GMT", now))
        for raw in ("-1", "secret", None, "x" * 200):
            self.assertIsNone(retry_after_utc(raw, now))
        secret = "secret-token-do-not-store"
        exc = RuntimeError(secret)
        self.assertEqual(("offline", "RuntimeError", None), failure_health(exc))

    def test_429_has_distinct_status_and_does_not_save_body(self):
        class TooManyRequests(Exception):
            response = SimpleNamespace(status_code=429, headers={"retry-after": "3600"})
        status, error, retry_at = failure_health(TooManyRequests("Bearer secret"))
        self.assertEqual(("rate_limited", "HTTP 429"), (status, error))
        self.assertIsNotNone(retry_at)
        self.assertNotIn("Bearer", error)
        self.assertEqual(("rate_limited", "HTTP 429"),
                         failure_health(RuntimeError("opaque"), {"status_code": 429})[:2])

    async def test_existing_catalog_is_not_discovered_again_on_restart(self):
        with patch.object(self.r, "refresh", new_callable=AsyncMock) as refresh:
            await self.r.refresh_on_startup()
            self.assertEqual(1, refresh.await_count)
            # Local and Control are in-process; CarJet already has contracts.
            self.assertEqual({"switchboard"}, refresh.await_args.args[0])
        self.r.set_source("newmcp", url="http://new.test/mcp")
        with patch.object(self.r, "refresh", new_callable=AsyncMock) as refresh:
            await self.r.refresh_on_startup()
            self.assertIn("newmcp", refresh.await_args.args[0])
            self.assertNotIn("carjet", refresh.await_args.args[0])

    async def test_source_configuration_queues_target_not_all_upstreams(self):
        self.r.set_source("carjet", enabled=False)
        self.r.set_source("carjet", enabled=True)
        self.assertEqual({"carjet"}, self.r.take_refresh_requests())
        self.assertEqual(set(), self.r.take_refresh_requests())
        self.r.request_refresh("carjet")
        self.r.request_refresh()
        self.assertEqual({"carjet", "switchboard"}, self.r.take_refresh_requests())
        self.assertEqual(set(), self.r.take_refresh_requests())

    async def test_manual_handshake_updates_health_without_list_tools(self):
        with self.r._connect() as db:
            db.execute("UPDATE sources SET status='offline',error='previous failure' "
                       "WHERE id='carjet'")
        class Handshake:
            async def __aenter__(self):
                return self
            async def __aexit__(self, *_):
                return False
        with patch.object(self.r, "_upstream_transport", return_value=object()), \
             patch("gateway.dispatch.Client", return_value=Handshake()):
            result = await self.r.test_connection("carjet")
        self.assertEqual("online", result["status"])
        self.assertIsNone(self.source()["error"])
        self.assertEqual("active", next(t for t in self.r.tools()
                                        if t["id"] == "carjet/faq_search")["status"])

    async def test_real_tool_response_restores_online_despite_cached_offline(self):
        with self.r._connect() as db:
            db.execute("UPDATE sources SET status='offline',error='timeout' WHERE id='carjet'")
        class WorkingClient:
            async def __aenter__(self):
                return self
            async def __aexit__(self, *_):
                return False
            async def call_tool(self, *_args, **_kwargs):
                # MCP is reachable even if the specific tool failed.
                return SimpleNamespace(content=[], structured_content=None, is_error=True)
        with patch.object(self.r, "_upstream_transport", return_value=object()), \
             patch("gateway.dispatch.Client", return_value=WorkingClient()):
            result = await self.r.call("carjet/faq_search", "interactive", {})
        self.assertTrue(result.is_error)
        self.assertEqual("online", self.source()["status"])

    async def test_provider_lookup_does_not_block_event_loop(self):
        from gateway.catalog import RegistryProvider

        provider = RegistryProvider(self.r, "interactive")
        entered, release = threading.Event(), threading.Event()
        original = self.r.public_tools

        def blocked(*args, **kwargs):
            entered.set()
            if not release.wait(2):
                raise AssertionError("event loop did not release storage operation")
            return original(*args, **kwargs)

        with patch.object(self.r, "public_tools", side_effect=blocked):
            pending = asyncio.create_task(provider._list_tools())
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 1))
                self.assertFalse(pending.done())
            finally:
                release.set()
                await pending

    async def test_local_reconciliation_failure_does_not_record_upstream_failure(self):
        source = self.r.enabled_source_config("carjet")
        with patch.object(self.r, "_store_discovery", side_effect=sqlite3.OperationalError("locked")), \
             patch.object(self.r, "_record_health") as health, \
             patch("gateway.discovery.rest_adapter.discover", return_value=[TOOL]):
            with self.assertRaises(sqlite3.OperationalError):
                await self.r._refresh_source({**source, "kind": "http-get", "http_get_tools": "{}"})
            health.assert_not_called()

    async def test_call_health_failure_preserves_result_and_original_error(self):
        class UpstreamError(Exception):
            pass

        original = UpstreamError("upstream failed")
        for failure in (False, True):
            with self.subTest(failure=failure):
                operation = AsyncMock(side_effect=original) if failure else AsyncMock(
                    return_value=SimpleNamespace(content=[], structured_content={"ok": True},
                                                 is_error=False))

                class ClientFixture:
                    async def __aenter__(self):
                        return self

                    async def __aexit__(self, *_):
                        return False

                    call_tool = operation

                with patch.object(self.r, "_upstream_transport", return_value=object()), \
                     patch("gateway.dispatch.Client", return_value=ClientFixture()), \
                     patch.object(self.r, "_record_health", side_effect=sqlite3.OperationalError("locked")), \
                     self.assertLogs("gateway.dispatch", level="WARNING"):
                    if failure:
                        with self.assertRaises(UpstreamError) as caught:
                            await self.r.call("carjet/faq_search", "interactive", {})
                        self.assertIs(original, caught.exception)
                    else:
                        result = await self.r.call("carjet/faq_search", "interactive", {})
                        self.assertEqual({"ok": True}, result.structured_content)
                        self.assertFalse(result.is_error)
                operation.assert_awaited_once()

    async def test_429_tool_call_preserves_grants_and_retry_deadline(self):
        class TooManyRequests(Exception):
            response = SimpleNamespace(status_code=429, headers={"retry-after": "40739"})
        class LimitedClient:
            async def __aenter__(self):
                raise TooManyRequests("token/private/path")
            async def __aexit__(self, *_):
                return False
        with patch.object(self.r, "_upstream_transport", return_value=object()), \
             patch("gateway.dispatch.Client", return_value=LimitedClient()):
            with self.assertRaises(TooManyRequests):
                await self.r.call("carjet/faq_search", "interactive", {})
        status = self.source()
        self.assertEqual("rate_limited", status["status"])
        self.assertEqual("HTTP 429", status["error"])
        self.assertIsNotNone(status["retry_after"])
        self.assertEqual(["interactive"], next(t for t in self.r.tools()
                                                if t["id"] == "carjet/faq_search")["grants"])
        self.assertNotIn("token", str(self.r.audit()))

    async def test_mcp_sdk_wrapped_429_is_detected_from_http_response_hook(self):
        class OpaqueClient:
            async def __aenter__(self):
                await hook(SimpleNamespace(
                    status_code=429, headers={"retry-after": "40739"}))
                raise RuntimeError("MCPError: private upstream response not retained")
            async def __aexit__(self, *_):
                return False
        def factory(_source, response_hook=None):
            nonlocal hook
            hook = response_hook
            return object()
        hook = None
        with patch.object(self.r, "_upstream_transport", side_effect=factory), \
             patch("gateway.dispatch.Client", return_value=OpaqueClient()):
            result = await self.r.test_connection("carjet")
        self.assertEqual("rate_limited", result["status"])
        self.assertEqual("HTTP 429", result["error"])
        self.assertIsNotNone(result["retry_after"])
        self.assertEqual("rate_limited", self.source()["status"])

    async def test_health_recovery_does_not_fake_fresh_contract_discovery(self):
        self.r.set_source("carjet", url="http://other-carjet.test/mcp")
        self.assertEqual("review", next(t for t in self.r.tools()
                                        if t["id"] == "carjet/faq_search")["status"])
        with self.r._connect() as db:
            source = dict(db.execute("SELECT * FROM sources WHERE id='carjet'").fetchone())
        # A successful ping can recover the connection but cannot certify that
        # the old observed tool contract belongs to the new endpoint.
        self.r._record_health(source, "online")
        self.assertEqual("online", self.source()["status"])
        with self.assertRaisesRegex(ValueError, "Refresh tools"):
            self.r.set_tool("carjet/faq_search", {"review": True})
        preview = self.r.bulk_tools(["carjet/faq_search"], "approve_assign",
                                    ["interactive"])
        self.assertEqual(1, preview["counts"]["blocked"])
        self.r._store_discovery(source, [TOOL])
        self.r.set_tool("carjet/faq_search", {"review": True})
        self.assertEqual("active", next(t for t in self.r.tools()
                                        if t["id"] == "carjet/faq_search")["status"])

    async def test_source_revision_prevents_stale_health_overwrite(self):
        old = self.source()
        self.r.set_source("carjet", url="http://changed.test/mcp")
        outcome = self.r._record_health(old, "online")
        self.assertTrue(outcome["stale"])
        self.assertEqual("pending", self.source()["status"])



class HealthAdminAPITests(unittest.IsolatedAsyncioTestCase):
    async def test_source_test_and_refresh_are_authenticated_and_targeted(self):
        import httpx
        from infrastructure_admin.app import AdminConfig, create_app
        from infrastructure_admin.auth import initialize, set_pin

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = AdminConfig(
                gateway_db_path=root / "gateway.sqlite3",
                admin_db_path=root / "admin.sqlite3",
                session_secret="s" * 40, pin_pepper="p" * 40,
                static_dir=root, secure_cookie=False,
            )
            with patch.dict(os.environ, {
                "GATEWAY_BOOTSTRAP_LEGACY_SOURCES": "0",
                "GATEWAY_MINIMAL_LOCAL_TOOLS": "1",
            }):
                initialize(config.admin_db_path)
                Registry.provision(config.gateway_db_path, private_unattended=False)
                set_pin("123456", config.pin_pepper, config.admin_db_path)
                app = create_app(config)
                app.state.registry.set_source("carjet", url="http://carjet.test/mcp")
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://testserver",
                ) as client:
                    test_url = "/admin/api/gateway/sources/carjet/test"
                    refresh_url = "/admin/api/gateway/sources/carjet/refresh"
                    self.assertEqual(401, (await client.post(test_url, json={})).status_code)
                    session = (await client.get("/admin/api/session")).json()
                    login = await client.post(
                        "/admin/api/login",
                        headers={"x-csrf-token": session["csrf_token"]},
                        json={"pin": "123456"},
                    )
                    self.assertEqual(200, login.status_code)
                    # Both endpoints perform network I/O, so CSRF must reject
                    # unauthenticated mutations BEFORE a remote request.
                    for route in (test_url, refresh_url):
                        self.assertEqual(400, (await client.post(
                            route, json={})).status_code)
                        self.assertEqual(400, (await client.post(
                            route, headers={"x-csrf-token": "incorrect"},
                            json={})).status_code)
                    headers = {"x-csrf-token": login.json()["csrf_token"]}
                    for route in (test_url, refresh_url):
                        self.assertEqual(400, (await client.post(
                            route, headers={**headers, "origin": "https://evil.example"},
                            json={})).status_code)
                    with patch.object(app.state.registry, "test_connection",
                                      new_callable=AsyncMock) as probe:
                        probe.return_value = {"source_id": "carjet", "status": "online",
                                              "error": None, "retry_after": None}
                        response = await client.post(test_url, headers=headers, json={})
                        self.assertEqual(200, response.status_code, response.text)
                        probe.assert_awaited_once_with("carjet")
                    with patch.object(app.state.registry, "refresh",
                                      new_callable=AsyncMock) as refresh:
                        response = await client.post(refresh_url, headers=headers, json={})
                        self.assertEqual(200, response.status_code, response.text)
                        refresh.assert_awaited_once_with({"carjet"})

if __name__ == "__main__":
    unittest.main()
