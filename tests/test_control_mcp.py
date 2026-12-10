"""Control MCP is a normal, opt-in source with ordinary Registry grants."""
import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastmcp import FastMCP
from fastmcp.tools import ToolResult
from mcp.types import TextContent

from gateway.registry import Registry, RegistryError


class ControlMCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        with patch.dict(os.environ, {"GATEWAY_BOOTSTRAP_LEGACY_SOURCES": "0",
                                      "GATEWAY_MINIMAL_LOCAL_TOOLS": "1"}):
            self.registry = Registry.provision(Path(self.tmp.name) / "registry.db", private_unattended=False)
        self.assertEqual("control", next(s for s in self.registry.sources()
                                         if s["id"] == "switchboard")["kind"])
        await self.registry.refresh({"switchboard"})

    def tool(self, name):
        return next(t for t in self.registry.tools()
                    if t["id"] == "switchboard/" + name)

    async def activate(self, name, profile="interactive"):
        r = self.registry
        r.set_tool("switchboard/" + name, {"review": True, "grants": [profile]})
        return r.public_tool("switchboard_" + name, profile)

    async def test_host_tools_create_requests_but_cannot_approve(self):
        from gateway.host_operations import OperationStore
        store = OperationStore.for_registry(self.registry)
        store.provision()
        store.set_runtime_intent(True)
        names = {t["id"] for t in self.registry.tools() if t["source_id"] == "switchboard"}
        self.assertIn("switchboard/host_request", names)
        self.assertFalse(any("host_" in n and ("approve" in n or "decision" in n or "reject" in n)
                             for n in names))
        self.assertIsNone(self.registry.public_tool("switchboard_host_request", "interactive"))
        put = await self.activate("host_recipe_put")
        request = await self.activate("host_request")
        recipe = {"repository": "https://github.com/example/server.git", "commit": "a"*40,
                  "recipe": "python-project", "transport": "stdio", "command": ["server"]}
        await put.run({"recipe_id": "example", "recipe": recipe})
        result = await request.run({"action": "install", "target": "example", "recipe_id": "example"})
        self.assertEqual("pending", result.structured_content["status"])
        self.assertIsNone(store.claim_approved_request())
        self.assertIsNone(self.registry.public_tool("switchboard_host_request", "unattended"))
        lifecycle = await self.activate("host_lifecycle")
        result = await lifecycle.run({"action": "disable"})
        self.assertEqual("queued", result.structured_content["status"])
        self.assertEqual("disable", store.claim_lifecycle()["action"])

    async def test_control_tools_start_in_review_without_grants(self):
        items = [t for t in self.registry.tools() if t["source_id"] == "switchboard"]
        self.assertGreaterEqual(len(items), 13)
        self.assertTrue(all(t["status"] == "review" and not t["grants"] for t in items))
        self.assertIsNone(self.registry.public_tool("switchboard_status", "interactive"))

    async def test_readonly_status_and_inspection_are_callable_through_normal_grants(self):
        t = await self.activate("status")
        result = await t.run({})
        self.assertIn("cached_registry", str(result.content) + str(result.structured_content))
        self.assertIsNone(self.registry.public_tool("switchboard_status", "unattended"))
        t2 = await self.activate("inspect_source")
        inspected = await t2.run({"source_id": "switchboard"})
        self.assertIn("switchboard", str(inspected.content))

    async def test_activity_is_readonly_and_requires_normal_grants(self):
        self.assertEqual("review", self.tool("activity")["status"])
        self.assertIsNone(self.registry.public_tool("switchboard_activity", "interactive"))
        runner = await self.activate("activity")
        self.assertTrue(runner.annotations.read_only_hint)
        self.assertFalse(runner.annotations.destructive_hint)
        self.assertIsNone(self.registry.public_tool("switchboard_activity", "unattended"))
        result = await runner.run({})
        self.assertEqual(50, result.structured_content["limit"])
        self.assertEqual([], result.structured_content["events"])
        self.assertIsNone(result.structured_content["next_cursor"])

    async def test_activity_filters_pages_and_returns_only_metadata(self):
        r = self.registry
        task, other = "a" * 32, "b" * 32
        success = ToolResult(content=[TextContent(type="text", text="private-result")],
                             is_error=False)
        failure = ToolResult(content=[TextContent(type="text", text="private-error")],
                             is_error=True)
        with patch.object(r, "_call_impl", new=AsyncMock(side_effect=[
                success, failure, success, success, success])):
            for tool, profile, tag in (
                ("knowledge/read", "unattended", task),
                ("knowledge/read", "unattended", task),
                ("knowledge/read", "unattended", other),
                ("knowledge/write", "unattended", task),
                ("knowledge/read", "interactive", task),
            ):
                await r.call(tool, profile, {"secret": "private-request"}, task_id=tag)

        runner = await self.activate("activity")
        query = {"hours": 1, "source_id": "knowledge", "tool_id": "knowledge/read",
                 "profile": "unattended", "task_id": task, "limit": 1}
        first = (await runner.run(query)).structured_content
        second = (await runner.run({**query, "cursor": first["next_cursor"]})).structured_content
        self.assertEqual({"summary", "events", "limit", "next_cursor"}, set(first))
        self.assertEqual(first["summary"], second["summary"])
        self.assertEqual(2, first["summary"]["calls"])
        self.assertEqual(1, first["summary"]["errors"])
        self.assertIsInstance(first["next_cursor"], str)
        self.assertIsNone(second["next_cursor"])
        self.assertEqual(1, len(first["events"]))
        self.assertEqual(1, len(second["events"]))
        latest, earliest = first["events"][0], second["events"][0]
        self.assertGreater(latest["id"], earliest["id"])
        self.assertEqual("error", latest["status"])
        self.assertEqual("upstream_error", latest["error_kind"])
        self.assertEqual("success", earliest["status"])
        self.assertEqual(task, latest["task_id"])
        self.assertEqual({"id", "started_at", "profile", "source_id", "tool_id",
                          "duration_ms", "status", "error_kind", "request_bytes",
                          "response_bytes", "task_id"}, set(latest))
        for key in ("request_bytes", "response_bytes"):
            self.assertGreater(latest[key], 0)
            self.assertEqual(latest[key] + earliest[key], first["summary"][key])
        self.assertNotIn("private-", str(first) + str(second))
        errors = (await runner.run({**query, "status": "error"})).structured_content
        self.assertEqual(1, errors["summary"]["calls"])
        self.assertEqual([latest], errors["events"])
        self.assertIsNone(errors["next_cursor"])

    async def test_activity_cursor_survives_new_calls_and_timestamp_ties(self):
        from datetime import datetime, timedelta, timezone

        r = self.registry
        runner = await self.activate("activity")
        task = "a" * 32
        timestamp = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        for _ in range(4):
            r.activity_log.record_tool_call(timestamp, "interactive", "knowledge/read",
                                1, "success", 1, 1, task_id=task)
        expected = [event["id"] for event in r.activity(task_id=task)["events"]]
        query = {"task_id": task, "_task_id": task, "limit": 2}
        first = (await runner.run(query)).structured_content
        # The first Activity read records itself with the same task ID.
        self.assertEqual(5, r.activity(task_id=task)["summary"]["calls"])
        # Another newer call arrives before the next page.
        r.activity_log.record_tool_call(datetime.now(timezone.utc).isoformat(), "interactive",
                            "knowledge/write", 1, "success", 1, 1, task_id=task)
        second = (await runner.run({**query, "cursor": first["next_cursor"]})).structured_content
        self.assertEqual(expected, [event["id"] for page in (first, second)
                                    for event in page["events"]])
        self.assertEqual(6, second["summary"]["calls"])
        self.assertIsNone(second["next_cursor"])

    async def test_grant_mutation_uses_registry_and_audits_profile(self):
        r = self.registry
        r.create_profile("maintenance", "Maintenance")
        tool = await self.activate("set_tool_grant", "maintenance")
        await self.activate("status")
        output = await tool.run({"tool_id": "switchboard/status",
                                 "profile_id": "maintenance", "enabled": True})
        self.assertIn("maintenance", str(output.content))
        self.assertIsNotNone(r.public_tool("switchboard_status", "maintenance"))
        self.assertTrue(any(x["actor"] == "control:maintenance" and
                            x["action"] == "tool_grant" for x in r.audit()))
        with self.assertRaises(RegistryError):
            r.set_grant("switchboard/status", "invalid", True)

    async def test_disable_source_or_profile_blocks_calls_through_stale_handle(self):
        r = self.registry
        await self.activate("status")
        stale = r.public_tool("switchboard_status", "interactive")
        r.set_source("switchboard", enabled=False)
        with self.assertRaises(RegistryError):
            await stale.run({})
        r.set_source("switchboard", enabled=True)
        r.set_profile("interactive", enabled=False)
        with self.assertRaises(RegistryError):
            await stale.run({})

    async def test_manual_connection_test_reports_health_without_catalog_discovery(self):
        runner = await self.activate("test_connection")
        before = {item["id"]: item["status"] for item in self.registry.tools()
                  if item["source_id"] == "switchboard"}
        result = await runner.run({"source_id": "switchboard"})
        self.assertIn("online", str(result.content) + str(result.structured_content))
        after = {item["id"]: item["status"] for item in self.registry.tools()
                 if item["source_id"] == "switchboard"}
        self.assertEqual(before, after)
        self.assertIsNone(self.registry.public_tool("switchboard_test_connection", "unattended"))

    async def test_diagnostics_do_not_change_registry_state(self):
        t = await self.activate("diagnose")
        before = self.registry.sources()
        result = await t.run({"source_id": "switchboard", "live": True})
        self.assertIn("observed_tool_count", str(result.content) + str(result.structured_content))
        self.assertEqual(before, self.registry.sources())


    async def test_register_remote_mcp_discover_review_and_call(self):
        """Registration changes Gateway configuration, never the host or grants."""
        configure = await self.activate("configure_source")
        refresh = await self.activate("refresh_source")
        await configure.run({"source_id": "example", "url": "https://example.invalid/mcp"})

        source = next(s for s in self.registry.sources() if s["id"] == "example")
        self.assertEqual("http", source["kind"])
        self.assertEqual("pending", source["status"])
        self.assertTrue(source["enabled"])
        self.assertFalse(any(t["source_id"] == "example" for t in self.registry.tools()))

        upstream = FastMCP("Example remote MCP")

        @upstream.tool
        def hello(name: str) -> str:
            return f"Hello {name}"

        # FastMCP supports an in-memory client transport, so the test does not
        # require a real HTTP service, Docker, Git, or a host worker.
        with patch.object(self.registry, "_upstream_transport", return_value=upstream):
            await refresh.run({"source_id": "example"})
            registered = next(t for t in self.registry.tools()
                              if t["id"] == "example/hello")
            self.assertEqual("review", registered["status"])
            self.assertEqual([], registered["grants"])
            self.assertIsNone(self.registry.public_tool("example_hello", "interactive"))
            self.assertIsNone(self.registry.public_tool("example_hello", "unattended"))

            # Existing Manager/Registry review grants the tool to only the
            # explicitly chosen profile.
            self.registry.set_tool("example/hello",
                                   {"review": True, "grants": ["interactive"]})
            public = self.registry.public_tool("example_hello", "interactive")
            self.assertIsNotNone(public)
            self.assertIsNone(self.registry.public_tool("example_hello", "unattended"))
            result = await public.run({"name": "Ada"})
            self.assertIn("Hello Ada", str(result.content))

        self.assertTrue(any(e["action"] == "source_set" and
                            e["actor"] == "control:interactive" and
                            e["target"] == "example" for e in self.registry.audit()))

    async def test_changing_registered_endpoint_requires_review_again(self):
        configure = await self.activate("configure_source")
        self.registry.set_source("example", url="https://one.invalid/mcp")
        upstream = FastMCP("Existing MCP")

        @upstream.tool
        def ping() -> str:
            return "pong"

        with patch.object(self.registry, "_upstream_transport", return_value=upstream):
            await self.registry.refresh({"example"})
        self.registry.set_tool("example/ping",
                               {"review": True, "grants": ["interactive"]})
        stale = self.registry.public_tool("example_ping", "interactive")
        self.assertIsNotNone(stale)

        await configure.run({"source_id": "example",
                             "url": "https://two.invalid/mcp"})
        changed = next(s for s in self.registry.sources() if s["id"] == "example")
        tool = next(t for t in self.registry.tools() if t["id"] == "example/ping")
        self.assertEqual("pending", changed["status"])
        self.assertEqual("review", tool["status"])
        self.assertEqual(["interactive"], tool["grants"])
        self.assertIsNone(self.registry.public_tool("example_ping", "interactive"))
        with self.assertRaises(RegistryError):
            await stale.run({})

    async def test_source_display_name_and_delete_through_control_mcp(self):
        configure = await self.activate("configure_source")
        delete = await self.activate("delete_source")
        self.assertIsNone(self.registry.public_tool("switchboard_delete_source", "unattended"))
        created = await configure.run({
            "source_id": "temporary", "url": "https://example.invalid/mcp",
            "label": "Temporary source",
        })
        self.assertIn("Temporary source", str(created.content))
        source = next(s for s in self.registry.sources() if s["id"] == "temporary")
        renamed = await configure.run({
            "source_id": "temporary", "label": "Renamed source",
        })
        self.assertIn("Renamed source", str(renamed.content))
        after = next(s for s in self.registry.sources() if s["id"] == "temporary")
        self.assertEqual(source["revision"], after["revision"])
        result = await delete.run({
            "source_id": "temporary", "expected_revision": source["revision"],
            "confirm": True,
        })
        self.assertIn("deleted", str(result.content))
        self.assertFalse(any(s["id"] == "temporary" for s in self.registry.sources()))
        with self.assertRaises(RegistryError):
            self.registry.delete_source(
                "switchboard", expected_revision=0, confirm=True)

    async def test_manage_profile_via_tool(self):
        t = await self.activate("create_profile")
        result = await t.run({"profile_id": "local-agent", "label": "Personal agent"})
        self.assertIn("local-agent", str(result.content))
        self.assertTrue(self.registry.profile_enabled("local-agent"))


if __name__ == "__main__":
    unittest.main()
