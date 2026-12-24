"""Gateway contracts, grants, drift and stale-catalog enforcement."""

import asyncio
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gateway.registry import Registry, RegistryError, RegistryProvider, _compatible
from fastmcp import Client, FastMCP
import uvicorn


def descriptor(name="status", required=None, extra=None):
    return {
        "name": name, "description": "Read status", "inputSchema": {
            "type": "object", "properties": {"id": {"type": "string"}, **(extra or {})},
            "required": required or [],
        }, "annotations": {"readOnlyHint": True, "destructiveHint": False,
                            "openWorldHint": False},
    }


class RegistryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.registry = Registry.provision(Path(self.temp.name) / "gateway.sqlite3", private_unattended=False)

    async def test_gateway_settings_persistence_and_upgrade(self):
        from contextlib import closing
        r = self.registry
        self.assertEqual({"protocol_debug_enabled": False}, r.gateway_settings())
        with closing(r._connect()) as db, db:
            db.execute("DROP TABLE gateway_settings")
        self.assertTrue(r.upgrade_required())
        r.upgrade()
        self.assertFalse(r.upgrade_required())
        self.assertEqual({"protocol_debug_enabled": False}, r.gateway_settings())
        other = Registry(r.path)
        r.set_gateway_settings({"protocol_debug_enabled": True})
        self.assertTrue(other.gateway_settings()["protocol_debug_enabled"])
        for invalid in ({}, {"protocol_debug_enabled": 1},
                        {"protocol_debug_enabled": True, "extra": False}):
            with self.assertRaises(RegistryError):
                r.set_gateway_settings(invalid)
        other.set_gateway_settings({"protocol_debug_enabled": False})
        self.assertFalse(r.gateway_settings()["protocol_debug_enabled"])

    async def test_authoritative_discovery_requires_all_sdk_pages(self):
        upstream = FastMCP("paginated fixture", list_page_size=1)

        @upstream.tool
        def first() -> str:
            return "first"

        @upstream.tool
        def second() -> str:
            return "second"

        r = self.registry
        r.set_source("paged", url="http://example.test/mcp")
        with patch.object(r, "_upstream_transport", return_value=upstream):
            async with Client(upstream) as client:
                first_page = await client.list_tools_mcp()
                payload = first_page.model_dump(by_alias=True, exclude_none=True)
                self.assertEqual(1, len(payload["tools"]))
                self.assertIsNotNone(payload.get("nextCursor"))
            await r.refresh({"paged"})
            self.assertEqual({"paged/first", "paged/second"},
                             {t["id"] for t in r.tools() if t["source_id"] == "paged"})
            for name in ("first", "second"):
                r.set_tool("paged/" + name, {"review": True, "grants": ["interactive"]})
            # A failed later page or repeated cursor is not an authoritative omission.
            for responses in ([first_page, RuntimeError("later page failed")],
                              [first_page, first_page]):
                with patch.object(Client, "list_tools_mcp", side_effect=responses):
                    await r.refresh({"paged"})
                self.assertEqual("offline", next(s["status"] for s in r.sources()
                                                if s["id"] == "paged"))
                for name in ("first", "second"):
                    self.assertIsNotNone(r.public_tool("paged_" + name, "interactive"))
            # Reaching the safety bound without a terminal page also fails closed.
            from types import SimpleNamespace
            pages = [SimpleNamespace(model_dump=lambda i=i, **kw: {
                "tools": payload["tools"], "nextCursor": str(i)}) for i in range(250)]
            with patch.object(Client, "list_tools_mcp", side_effect=pages):
                await r.refresh({"paged"})
            self.assertEqual("offline", next(s["status"] for s in r.sources()
                                            if s["id"] == "paged"))
            self.assertIsNotNone(r.public_tool("paged_second", "interactive"))

    async def test_catalog_mode_roundtrip_and_live_grants(self):
        from fastmcp.tools import ToolResult
        from mcp.types import TextContent
        from unittest.mock import AsyncMock

        r = self.registry
        r.set_source("catalogdemo", url="http://example.test/mcp")
        source = {"id": "catalogdemo", "bootstrap": False}
        write = descriptor("other")
        write["annotations"] = {"readOnlyHint": False, "destructiveHint": True}
        r._store_discovery(source, [descriptor("status"), write],
                           upstream_instructions="Original instructions")
        for item in [t for t in r.tools() if t["source_id"] == "catalogdemo"]:
            r.set_tool(item["id"], {"review": True, "grants": ["interactive"]})
        name = next(t["public_name"] for t in r.tools() if t["id"] == "catalogdemo/status")
        other = next(t["public_name"] for t in r.tools() if t["id"] == "catalogdemo/other")
        r.set_tool("catalogdemo/status", {"description_override": "Read current temperature"})
        r.set_tool("catalogdemo/other", {"pinned": True})
        direct = next(s for s in r.sources(include_catalog_sizes=True) if s["id"] == "catalogdemo")
        self.assertEqual(3, direct["catalog_sizes"]["interactive"]["tools"])
        from gateway.contracts import _json

        def assert_catalog_size(expected_count):
            tools = r.public_tools("interactive", {"catalogdemo"})
            source = next(s for s in r.sources(include_catalog_sizes=True) if s["id"] == "catalogdemo")
            size = source["catalog_sizes"]["interactive"]
            self.assertEqual(expected_count, len(tools))
            self.assertEqual(expected_count, size["tools"])
            self.assertEqual(sum(len(_json(tool.to_mcp_tool().model_dump(
                by_alias=True, exclude_none=True)).encode("utf-8")) for tool in tools),
                size["bytes"])
            self.assertNotIn("unattended", source["catalog_sizes"])

        assert_catalog_size(3)
        r.set_source("catalogdemo", discovery_mode="catalog", instructions_override="Local guidance",
                     capability_description="Monitor fixture temperature.")
        assert_catalog_size(5)
        gateway = FastMCP("catalog test")
        gateway.add_provider(RegistryProvider(r, "interactive", {"catalogdemo"}))
        search_name, call_name = "sb_catalog_catalogdemo_search", "sb_catalog_catalogdemo_call"
        read_name = "sb_catalog_catalogdemo_read"
        instructions_name = "sb_catalog_catalogdemo_instructions"
        result = ToolResult(content=[TextContent(type="text", text="ok")])
        async with Client(gateway) as client:
            advertised = {t.name: t for t in await client.list_tools()}
            self.assertEqual({search_name, call_name, read_name, instructions_name, other}, set(advertised))
            self.assertTrue(advertised[read_name].annotations.readOnlyHint)
            self.assertFalse(advertised[call_name].annotations.readOnlyHint)
            self.assertIn("Monitor fixture temperature.", advertised[search_name].description)
            self.assertIn(instructions_name, advertised[other].description)
            self.assertTrue(all("Local guidance" not in t.description for t in advertised.values()))
            guidance = await client.call_tool(instructions_name, {})
            self.assertEqual("Local guidance", guidance.structured_content["instructions"])
            hits = await client.call_tool(search_name, {"query": "temperature"})
            self.assertEqual(name, hits.structured_content["tools"][0]["name"])
            self.assertEqual(instructions_name, hits.structured_content["instructions_tool"])
            self.assertEqual(read_name, hits.structured_content["tools"][0]["execute_via"])
            page = await client.call_tool(search_name, {"limit": 1})
            self.assertEqual(1, page.structured_content["next_offset"])
            page2 = await client.call_tool(search_name, {"limit": 1, "offset": 1})
            self.assertIsNone(page2.structured_content["next_offset"])
            self.assertNotEqual(page.structured_content["tools"][0]["name"], page2.structured_content["tools"][0]["name"])
            with patch.object(r, "_call_impl", new=AsyncMock(return_value=result)) as dispatch:
                denied = await client.call_tool(read_name, {"name": other}, raise_on_error=False)
                self.assertTrue(denied.is_error)
                dispatch.assert_not_awaited()
            schema = await client.call_tool(search_name, {"name": name})
            self.assertEqual("Read current temperature", schema.structured_content["tool"]["description"])
            self.assertEqual(instructions_name, schema.structured_content["instructions_tool"])
            task_id = "a" * 32
            with patch.object(r, "_call_impl", new=AsyncMock(return_value=result)) as call:
                await client.call_tool(read_name, {"name": name, "arguments": {"id": "x"}, "_task_id": task_id})
                call.assert_awaited_once_with("catalogdemo/status", "interactive", {"id": "x"}, read_only=True)
            self.assertEqual(1, r.activity(tool_id="catalogdemo/status", task_id=task_id)["summary"]["calls"])
            r.set_grant("catalogdemo/status", "interactive", False)
            denied = await client.call_tool(call_name, {"name": name}, raise_on_error=False)
            self.assertTrue(denied.is_error)
            denied = await client.call_tool(search_name, {"name": name}, raise_on_error=False)
            self.assertTrue(denied.is_error)
        r.set_grant("catalogdemo/status", "interactive", True)
        self.assertEqual([], r.public_tools("unattended", {"catalogdemo"}))
        r._store_discovery(source, [descriptor("status"), write],
                           upstream_instructions="New upstream instructions")
        saved = next(s for s in r.sources() if s["id"] == "catalogdemo")
        self.assertEqual("Local guidance", saved["instructions_override"])
        self.assertEqual("Monitor fixture temperature.", saved["capability_description"])
        self.assertEqual("New upstream instructions", saved["upstream_instructions"])
        r._store_discovery(source, [descriptor("status", required=["id"]), write])
        self.assertIsNone(r.public_tool(name, "interactive", {"catalogdemo"}))
        self.assertEqual([], r.authorized_rows("interactive", {"catalogdemo"}, name))
        r._store_discovery(source, [descriptor("status"), write])
        self.assertEqual("Read current temperature", next(t["description_override"] for t in r.tools()
                                                          if t["id"] == "catalogdemo/status"))
        r.set_source("catalogdemo", instructions_override=None)
        self.assertNotIn("New upstream instructions", r.public_tool(search_name, "interactive", {"catalogdemo"}).description)
        guidance = await r.public_tool(instructions_name, "interactive", {"catalogdemo"}).run({})
        self.assertEqual("New upstream instructions", guidance.structured_content["instructions"])
        r.set_source("catalogdemo", instructions_override="")
        self.assertIsNone(r.public_tool(instructions_name, "interactive", {"catalogdemo"}))
        r.set_source("catalogdemo", capability_description=None)
        self.assertNotIn("Monitor fixture temperature.", r.public_tool(search_name, "interactive", {"catalogdemo"}).description)
        r.set_source("catalogdemo", discovery_mode="direct", instructions_override=None)
        r.set_tool("catalogdemo/status", {"review": True, "description_override": None})
        self.assertEqual({name, other, instructions_name}, {t.name for t in r.public_tools("interactive", {"catalogdemo"})})
        self.assertTrue(r.public_tool(name, "interactive", {"catalogdemo"}).description.startswith("Read status"))
        self.assertIn(instructions_name, r.public_tool(name, "interactive", {"catalogdemo"}).description)
        r.set_source("catalogdemo", instructions_override="")
        self.assertEqual("Read status", r.public_tool(name, "interactive", {"catalogdemo"}).description)
        self.assertIsNone(r.public_tool(instructions_name, "interactive", {"catalogdemo"}))
        with self.assertRaises(RegistryError):
            await r.call("catalogdemo/other", "interactive", {}, read_only=True)
        r.set_source("catalogdemo", enabled=False)
        self.assertEqual([], r.public_tools("interactive", {"catalogdemo"}))

    async def test_legacy_instruction_wrapper_names_preserved(self):
        r = self.registry
        r.set_source("legacy", url="http://example.test/mcp")
        r.set_source("target", url="http://example.test/mcp")
        r._store_discovery({"id": "legacy", "bootstrap": False}, [descriptor()])
        r._store_discovery({"id": "target", "bootstrap": False}, [descriptor()],
                           upstream_instructions="Target guidance")
        for tool_id in ("legacy/status", "target/status"):
            r.set_tool(tool_id, {"review": True, "grants": ["interactive"]})
        base = "sb_catalog_target_instructions"
        # Simulate public names persisted before the reserved prefix was introduced.
        with r._connect() as db:
            db.execute("UPDATE tools SET public_name=?,aliases=? WHERE id=?",
                       (base, '["sb_catalog_target_instructions_2"]', "legacy/status"))
        r.set_source("target", discovery_mode="catalog", instructions_override="Local guidance")
        r.set_tool("target/status", {"pinned": True})
        names = [t.name for t in r.public_tools("interactive")]
        alternative = base + "_3"
        self.assertEqual(len(names), len(set(names)))
        self.assertIn(alternative, names)
        self.assertIn(alternative, r.public_tool("target_status", "interactive").description)
        self.assertEqual("legacy/status", r.public_tool(base, "interactive")._tool_id)
        self.assertEqual("legacy/status", r.public_tool(base + "_2", "interactive")._tool_id)
        wrapper = r.public_tool(alternative, "interactive")
        self.assertEqual("Local guidance", (await wrapper.run({})).structured_content["instructions"])
        r.set_grant("legacy/status", "interactive", False)
        self.assertIsNone(r.public_tool(base, "interactive"))
        self.assertIsNotNone(r.public_tool(alternative, "interactive"))
        r.set_grant("target/status", "interactive", False)
        with self.assertRaises(RegistryError):
            await wrapper.run({})

    async def test_source_presentation_control_api_and_persistence(self):
        r = self.registry
        r.set_source("fixture", url="http://example.test/mcp")
        source = {"id": "fixture", "bootstrap": False}
        r._store_discovery(source, [descriptor("alpha"), descriptor("beta")],
                           upstream_instructions="Original guidance")
        await r._refresh_source({"id": "switchboard", "kind": "control", "bootstrap": False})
        for name in ("inspect_source", "sources", "set_source_presentation"):
            r.set_tool("switchboard/" + name, {"review": True, "grants": ["interactive"]})
        self.assertIsNone(r.public_tool("switchboard_inspect_source_instructions", "interactive"))
        r.set_tool("switchboard/inspect_source_instructions",
                   {"review": True, "grants": ["unattended"]})
        r.take_refresh_requests()
        gateway = FastMCP("presentation management")
        gateway.add_provider(RegistryProvider(r, "interactive"))
        async with Client(gateway) as client:
            async def invoke(name, args):
                result = await client.call_tool("switchboard_" + name, args)
                data = result.structured_content
                return data.get("result", data)
            async def edit(**changes):
                return await invoke("set_source_presentation", {"source_id": "fixture", **changes})
            first = await invoke("inspect_source", {"source_id": "fixture",
                                 "include_descriptions": True, "limit": 1})
            self.assertNotIn("upstream_instructions", first["source"])
            self.assertNotIn("instructions_override", first["source"])
            self.assertEqual(2, first["total_tools"])
            self.assertEqual("Read status", first["tools"][0]["description"])
            self.assertEqual(1, first["next_offset"])
            second = await invoke("inspect_source", {"source_id": "fixture", "offset": 1, "limit": 1})
            self.assertIsNone(second["next_offset"])
            self.assertNotEqual(first["tools"][0]["id"], second["tools"][0]["id"])
            self.assertNotIn("description", second["tools"][0])
            await edit(capability_description="  Monitor   fixtures  ")
            await edit(instructions_override="")
            current = await invoke("inspect_source", {"source_id": "fixture"})
            self.assertEqual("Monitor fixtures", current["source"]["capability_description"])
            raw_tool = r.public_tool("switchboard_inspect_source_instructions", "unattended")
            raw = (await raw_tool.run({"source_id": "fixture"})).structured_content
            raw = raw.get("result", raw)
            self.assertEqual("", raw["instructions_override"])
            self.assertEqual("Original guidance", raw["upstream_instructions"])
            await edit(reset_instructions_override=True)
            await edit(instructions_override="Local guidance")
            await edit(reset_capability_description=True)
            current = await invoke("inspect_source", {"source_id": "fixture"})
            self.assertIsNone(current["source"]["capability_description"])
            await edit(capability_description="Monitor fixtures")
            listed = await invoke("sources", {})
            listed_source = next(item for item in listed["sources"] if item["id"] == "fixture")
            self.assertEqual("Monitor fixtures", listed_source["capability_description"])
            self.assertNotIn("upstream_instructions", listed_source)
            self.assertNotIn("instructions_override", listed_source)
        self.assertEqual(set(), r.take_refresh_requests())
        restored = Registry(r.path)
        saved = next(item for item in restored.sources() if item["id"] == "fixture")
        self.assertEqual("Monitor fixtures", saved["capability_description"])
        self.assertEqual("Local guidance", saved["instructions_override"])
        self.assertEqual("Original guidance", saved["upstream_instructions"])

    async def test_default_capability_and_no_instructions_wrapper(self):
        r = self.registry
        r.set_source("fixture", url="http://example.test/mcp")
        r._store_discovery({"id": "fixture", "bootstrap": False}, [descriptor()])
        r.set_tool("fixture/status", {"review": True, "grants": ["interactive"], "pinned": True})
        restored = Registry(r.path)
        saved = next(item for item in restored.sources() if item["id"] == "fixture")
        self.assertIsNone(saved["capability_description"])
        self.assertEqual(["fixture_status"], [t.name for t in restored.public_tools("interactive", {"fixture"})])
        restored.set_source("fixture", discovery_mode="catalog")
        search = restored.public_tool("sb_catalog_fixture_search", "interactive")
        self.assertIn("Find fixture tools", search.description)
        self.assertIsNone(restored.public_tool("sb_catalog_fixture_instructions", "interactive"))
        self.assertNotIn("instructions_tool", (await search.run({})).structured_content)
        with self.assertRaises(RegistryError):
            restored.set_source("fixture", capability_description="x" * 1001)

    async def test_catalog_real_mcp_dispatch_without_network(self):
        from mcp.types import ToolAnnotations

        upstream = FastMCP("catalog fixture", instructions="Read the fixture temperature")
        calls = []

        @upstream.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
        def temperature(city: str) -> str:
            calls.append(city)
            return f"Temperature in {city}"

        r = self.registry
        r.set_source("catalogfixture", url="http://example.test/mcp")
        with patch.object(r, "_upstream_transport", return_value=upstream):
            await r.refresh()
            tool_id = "catalogfixture/temperature"
            r.set_tool(tool_id, {"review": True, "grants": ["unattended"]})
            r.set_source("catalogfixture", discovery_mode="catalog")
            gateway = FastMCP("gateway")
            gateway.add_provider(RegistryProvider(r, "unattended", {"catalogfixture"}))
            async with Client(gateway) as client:
                names = {tool.name: tool for tool in await client.list_tools()}
                search_name = "sb_catalog_catalogfixture_search"
                read_name = "sb_catalog_catalogfixture_read"
                self.assertNotIn("catalogfixture_temperature", names)
                self.assertNotIn("Read the fixture temperature", names[search_name].description)
                instructions_name = "sb_catalog_catalogfixture_instructions"
                guidance = await client.call_tool(instructions_name, {})
                self.assertEqual("Read the fixture temperature", guidance.structured_content["instructions"])
                hit = await client.call_tool(search_name, {"name": "catalogfixture_temperature"})
                self.assertEqual(read_name, hit.structured_content["execute_via"])
                result = await client.call_tool(read_name, {"name": "catalogfixture_temperature",
                    "arguments": {"city": "Malaga"}, "_task_id": "c" * 32})
                self.assertIn("Temperature in Malaga", str(result.content))
                self.assertEqual(["Malaga"], calls)
                self.assertEqual(1, r.activity(tool_id=tool_id, task_id="c" * 32)["summary"]["calls"])
                r.set_grant(tool_id, "unattended", False)
                denied = await client.call_tool(read_name, {"name": "catalogfixture_temperature",
                    "arguments": {"city": "Madrid"}}, raise_on_error=False)
                self.assertTrue(denied.is_error)
                self.assertEqual(["Malaga"], calls)

    async def test_activity_records_results_and_failures_without_payload(self):
        from fastmcp.tools import ToolResult
        from mcp.types import TextContent
        from unittest.mock import AsyncMock
        r = self.registry
        result = ToolResult(content=[TextContent(type="text", text="secret-result")], is_error=False)
        with patch.object(r, "_call_impl", new=AsyncMock(return_value=result)):
            self.assertIs(result, await r.call("knowledge/read", "interactive", {"secret": "secret-argument"}))
        result = ToolResult(content=[TextContent(type="text", text="secret-error")], is_error=True)
        with patch.object(r, "_call_impl", new=AsyncMock(return_value=result)):
            await r.call("tasks/claim", "unattended", {})
        with patch.object(r, "_call_impl", new=AsyncMock(side_effect=RegistryError("secret-exception"))):
            with self.assertRaises(RegistryError):
                await r.call("tasks/claim", "unattended", {})
        data = r.activity()
        self.assertEqual(3, data["summary"]["calls"])
        self.assertEqual(2, data["summary"]["errors"])
        self.assertNotIn("secret", str(data))
        self.assertEqual(1, r.activity(source_id="knowledge", profile="interactive")["summary"]["calls"])
        errors = r.activity(tool_id="tasks/claim", status="error")
        self.assertEqual(2, errors["summary"]["calls"])
        self.assertEqual({"upstream_error", "internal_error"},
                         {event["error_kind"] for event in errors["events"]})
        self.assertGreater(data["summary"]["response_bytes"], 0)
        self.assertEqual([], r.activity(offset=200)["events"])
        with self.assertRaises(ValueError):
            r.activity(hours=999)

    async def test_activity_page_bounds_preserve_default(self):
        r = self.registry
        for _ in range(201):
            r.activity_log.record_tool_call("2099-01-01T00:00:00+00:00", "interactive",
                                "knowledge/read", 1, "success", 1, 1)
        page = r.activity()
        self.assertEqual(201, page["summary"]["calls"])
        self.assertEqual(200, len(page["events"]))
        self.assertEqual(200, page["next_offset"])
        last = r.activity(offset=page["next_offset"])
        self.assertEqual(1, len(last["events"]))
        self.assertIsNone(last["next_offset"])
        self.assertEqual(page["summary"], last["summary"])
        self.assertGreater(page["events"][-1]["id"], last["events"][0]["id"])
        self.assertEqual(1, len(r.activity(limit=1)["events"]))
        for invalid in (0, -1, 201, True, 1.5):
            with self.assertRaises(ValueError):
                r.activity(limit=invalid)
        for invalid in (-1, 100001):
            with self.assertRaises(ValueError):
                r.activity(offset=invalid)

    async def test_activity_cursor_validation_and_optional_filter_queries(self):
        r = self.registry
        for invalid in ("invalid", "2026-01-01T00:00:00+00:00|0",
                        "2026-01-01T00:00:00+00:00|9223372036854775808",
                        "2026-01-01T00:00:00|1", "x" * 65):
            with self.assertRaises(ValueError):
                r.activity(cursor=invalid)
        with self.assertRaises(ValueError):
            r.activity(cursor="2026-01-01T00:00:00+00:00|1", offset=1)
        original = r.activity_log._connect
        statements = []

        def connect():
            db = original()
            db.set_trace_callback(statements.append)
            return db

        with patch.object(r.activity_log, "_connect", side_effect=connect):
            self.assertNotIn("filters", r.activity(include_filters=False))
            self.assertFalse(any("SELECT DISTINCT" in sql for sql in statements))
            self.assertIn("filters", r.activity())
            self.assertEqual(3, sum("SELECT DISTINCT" in sql for sql in statements))

    async def test_activity_counts_payload_once_and_aggregates(self):
        import json
        from datetime import datetime, timedelta, timezone
        from fastmcp.tools import ToolResult
        from mcp.types import TextContent, ImageContent
        from unittest.mock import AsyncMock

        r = self.registry
        r.set_source("knowledge", url="http://example.test/mcp")
        start = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()

        def text(value):
            return TextContent(type="text", text=value)

        def size(value):
            return len(value.encode("utf-8"))

        payload = {"note": "Київ", "ok": True}
        compact = '{"note":"Київ","ok":true}'
        mirror = json.dumps({"ok": True, "note": "Київ"}, indent=2)
        image = ImageContent(type="image", data="aGVsbG8=", mimeType="image/png")
        image_size = size('{"data":"aGVsbG8=","mimeType":"image/png","type":"image"}')
        cases = [
            (ToolResult(content=[text(mirror)], structured_content=payload), size(compact)),
            (ToolResult(content=[text(compact), text("додатково"), image],
                        structured_content=payload), size(compact) + size("додатково") + image_size),
            (ToolResult(content=[], structured_content=payload), size(compact)),
            (ToolResult(content=[text("Київ"), text("plain")]), size("Київplain")),
            (ToolResult(content=[text('{"x": 1}')]), size('{"x": 1}')),
            (ToolResult(content=[image]), image_size),
            (ToolResult(content=[text("{}")], structured_content={}), 2),
            (ToolResult(content=[text("Київ")], structured_content={"result": "Київ"}),
             size('{"result":"Київ"}')),
            (ToolResult(content=[text("[1, 2]")], structured_content={"result": [1, 2]}),
             size('{"result":[1,2]}')),
            (ToolResult(content=[text('{"ok":1}')], structured_content={"ok": True}),
             size('{"ok":true}{"ok":1}')),
            (ToolResult(content=[], is_error=False), 0),
            (ToolResult(content=[text("error")], is_error=True), 5),
        ]
        expected_total = 0
        for index, (result, expected) in enumerate(cases):
            tool_id = f"knowledge/fixture_{index}"
            with patch.object(r, "_call_impl", new=AsyncMock(return_value=result)):
                self.assertIs(result, await r.call(tool_id, "interactive", {}))
            event = r.activity(tool_id=tool_id)["events"][0]
            self.assertEqual(expected, event["response_bytes"], tool_id)
            self.assertEqual(2, event["request_bytes"])
            expected_total += expected
        self.assertEqual(expected_total, r.activity()["summary"]["response_bytes"])
        rows = {row["source_id"]: row for row in r.source_activity(start)["sources"]}
        self.assertEqual(expected_total, rows["knowledge"]["response_bytes_today"])

    async def test_activity_payload_sizes_survive_restart(self):
        from datetime import datetime, timezone
        r = self.registry
        now = datetime.now(timezone.utc).isoformat()
        r.activity_log.record_tool_call(now, "interactive", "knowledge/read", 1, "success", 7, 100)
        r = Registry(r.path)
        event = r.activity()["events"][0]
        self.assertEqual(100, event["response_bytes"])
        self.assertEqual(7, event["request_bytes"])
        self.assertEqual(1, r.activity()["summary"]["calls"])
        self.assertEqual(100, r.activity()["summary"]["response_bytes"])
        r.activity_log.record_tool_call(now, "interactive", "knowledge/read", 1, "success", 8, 10)
        r = Registry(r.path)
        self.assertEqual(2, r.activity()["summary"]["calls"])
        self.assertEqual(110, r.activity()["summary"]["response_bytes"])

    async def test_task_correlation_is_public_only_and_isolated(self):
        from fastmcp.tools import ToolResult
        from unittest.mock import AsyncMock
        r = self.registry
        r.set_source("weather", url="http://example.test/mcp")
        source = {"id": "weather", "kind": "http", "bootstrap": 0}
        original = descriptor()
        original["inputSchema"]["additionalProperties"] = False
        collision = descriptor(name="collision", extra={"_task_id": {"type": "string"}})
        r._store_discovery(source, [original, collision])
        for name in ("status", "collision"):
            r.set_tool("weather/" + name, {"review": True, "grants": ["interactive"]})
        stored = next(row for row in r.tools() if row["id"] == "weather/status")
        self.assertNotIn("_task_id", stored["input_schema"]["properties"])
        gateway = FastMCP("gateway")
        gateway.add_provider(RegistryProvider(r, "interactive"))
        first, second = "a" * 32, "b" * 32
        result = ToolResult(content=[], is_error=False)
        with patch.object(r, "_call_impl", new=AsyncMock(return_value=result)) as dispatch:
            async with Client(gateway) as client:
                published = {tool.name: tool for tool in await client.list_tools()}
                schema = published["weather_status"].inputSchema
                self.assertIn("_task_id", schema["properties"])
                self.assertNotIn("_task_id", schema.get("required", []))
                self.assertEqual({"type": "string"},
                                 published["weather_collision"].inputSchema["properties"]["_task_id"])
                await asyncio.gather(
                    client.call_tool("weather_status", {"id": "first", "_task_id": first}),
                    client.call_tool("weather_status", {"id": "second", "_task_id": second}),
                )
                await client.call_tool("weather_status", {"id": "plain"})
                await client.call_tool("weather_collision", {"_task_id": "upstream-owned"})
            self.assertEqual(4, dispatch.await_count)
            dispatch.assert_any_await("weather/status", "interactive", {"id": "first"})
            dispatch.assert_any_await("weather/status", "interactive", {"id": "second"})
            dispatch.assert_any_await("weather/status", "interactive", {"id": "plain"})
            dispatch.assert_any_await("weather/collision", "interactive", {"_task_id": "upstream-owned"})
        self.assertEqual(4, r.activity()["summary"]["calls"])
        for tag in (first, second):
            data = r.activity(task_id=tag)
            self.assertEqual(1, data["summary"]["calls"])
            self.assertEqual(tag, data["events"][0]["task_id"])
        self.assertIsNone(r.activity(tool_id="weather/collision")["events"][0]["task_id"])
        self.assertEqual(2, sum(event["task_id"] is None for event in r.activity()["events"]))
        with self.assertRaises(ValueError):
            r.activity(task_id="invalid")

    async def test_uncorrelated_activity_survives_restart(self):
        r = self.registry
        r.activity_log.record_tool_call("2099-01-01T00:00:00+00:00", "interactive",
                            "knowledge/read", 1, "success", 1, 1)
        r = Registry(r.path)
        self.assertEqual(1, r.activity()["summary"]["calls"])
        self.assertIsNone(r.activity()["events"][0]["task_id"])
        with r.activity_log._connect() as db:
            self.assertTrue(db.execute("SELECT name FROM sqlite_master WHERE name='tool_calls_task_time'").fetchone())

    async def test_source_activity_local_day_and_latest_outcome(self):
        from datetime import datetime, timedelta, timezone
        r = self.registry
        for source in ("knowledge", "tasks", "unused"):
            r.set_source(source, url="http://example.test/mcp")
        now = datetime.now(timezone.utc)
        start = now - timedelta(hours=8)
        def record(source, when, status, error=None, response_bytes=1, request_bytes=1):
            r.activity_log.record_tool_call(when.isoformat(), "interactive", source + "/read",
                                1, status, request_bytes, response_bytes, error)
        record("knowledge", start - timedelta(seconds=1), "success")
        record("knowledge", start, "success", response_bytes=2048, request_bytes=100)
        record("knowledge", now - timedelta(minutes=1), "error", "denied", response_bytes=512, request_bytes=50)
        record("knowledge", now - timedelta(minutes=1), "cancelled", response_bytes=None, request_bytes=None)
        record("tasks", start - timedelta(hours=1), "success")
        record("unregistered", now, "error")
        rows = {row["source_id"]: row for row in
                r.source_activity(start.astimezone(timezone(timedelta(hours=5, minutes=30))).isoformat())["sources"]}
        self.assertEqual(3, rows["knowledge"]["calls_today"])
        self.assertEqual(2, rows["knowledge"]["errors_today"])
        self.assertEqual(2560, rows["knowledge"]["response_bytes_today"])
        self.assertEqual(150, rows["knowledge"]["request_bytes_today"])
        self.assertEqual(151, r.activity(source_id="knowledge")["summary"]["request_bytes"])
        self.assertEqual("cancelled", rows["knowledge"]["last_status"])
        self.assertEqual(0, rows["tasks"]["calls_today"])
        self.assertEqual(0, rows["tasks"]["response_bytes_today"])
        self.assertEqual(0, rows["unused"]["response_bytes_today"])
        self.assertEqual(0, rows["tasks"]["request_bytes_today"])
        self.assertEqual(0, rows["unused"]["request_bytes_today"])
        self.assertEqual("success", rows["tasks"]["last_status"])
        self.assertIsNone(rows["unused"]["last_call_at"])
        self.assertNotIn("unregistered", rows)
        for bad in (None, "invalid", "2020-01-01T00:00:00", (now - timedelta(days=3)).isoformat()):
            with self.assertRaises(ValueError):
                r.source_activity(bad)

    async def test_activity_error_kinds_and_cancelled(self):
        from jsonschema.exceptions import ValidationError
        from unittest.mock import AsyncMock
        import httpx2
        r = self.registry
        for error, kind in (
            (ValidationError("private"), "validation"),
            (TimeoutError("private"), "timeout"),
            (httpx2.ConnectError("private"), "transport_error"),
            (ExceptionGroup("private", [TimeoutError("private")]), "timeout"),
        ):
            with patch.object(r, "_call_impl", new=AsyncMock(side_effect=error)):
                with self.assertRaises(type(error)) as caught:
                    await r.call("knowledge/read", "interactive", {})
                self.assertIs(error, caught.exception)
            self.assertEqual(kind, r.activity()["events"][0]["error_kind"])
        with patch.object(r, "_call_impl", new=AsyncMock(side_effect=asyncio.CancelledError)):
            with self.assertRaises(asyncio.CancelledError):
                await r.call("knowledge/read", "interactive", {})
        event = r.activity()["events"][0]
        self.assertEqual("cancelled", event["status"])
        self.assertIsNone(event["error_kind"])

    async def test_activity_offloads_recording_and_preserves_journal(self):
        import threading
        from fastmcp.tools import ToolResult
        from unittest.mock import AsyncMock
        r = self.registry
        r.activity_log.record_tool_call("2099-01-01T00:00:00+00:00", "interactive",
                            "knowledge/read", 1, "success", 1, 1)
        r = Registry(r.path)
        self.assertEqual(1, r.activity()["summary"]["calls"])
        caller = threading.get_ident()
        threads = []
        original = r.activity_log.record_activity
        def record(*args):
            threads.append(threading.get_ident())
            return original(*args)
        result = ToolResult(content=[], is_error=False)
        with patch.object(r.activity_log, "record_activity", side_effect=record), \
             patch.object(r, "_call_impl", new=AsyncMock(return_value=result)):
            self.assertIs(result, await r.call("knowledge/read", "interactive", {}))
        self.assertEqual(1, len(threads))
        self.assertNotEqual(caller, threads[0])
        self.assertEqual(2, r.activity()["summary"]["calls"])

    async def test_activity_prunes_and_does_not_change_result_on_db_failure(self):
        from fastmcp.tools import ToolResult
        from unittest.mock import AsyncMock
        r = self.registry
        r.activity_log.record_tool_call("2000-01-01T00:00:00+00:00", "interactive",
                            "knowledge/read", 1, "success", 1, 1)
        with r.activity_log._connect() as db:
            self.assertEqual(0, db.execute("SELECT COUNT(*) FROM tool_calls").fetchone()[0])
            db.execute("DROP TABLE tool_calls")
        result = ToolResult(content=[], is_error=False)
        with patch.object(r, "_call_impl", new=AsyncMock(return_value=result)):
            self.assertIs(result, await r.call("knowledge/read", "interactive", {}))

    async def test_unattended_is_fail_closed_even_with_stale_tool(self):
        r = self.registry
        await r._refresh_source({"id": "switchboard", "kind": "control"})
        self.assertIsNone(r.public_tool("wallapop_delete_item", "unattended"))
        r.set_tool("switchboard/status", {"review": True, "grants": ["unattended"]})
        stale = r.public_tool("switchboard_status", "unattended")
        self.assertIsNotNone(stale)
        r.set_tool("switchboard/status", {"grants": ["interactive"]})
        with self.assertRaises(RegistryError):
            await stale.run({})
        event = r.activity(tool_id="switchboard/status")["events"][0]
        self.assertEqual("denied", event["error_kind"])
        self.assertEqual("unattended", event["profile"])

    async def test_new_tools_need_review_and_grant(self):
        r = self.registry
        r.set_source("weather", url="http://example.test/mcp")
        source = {"id": "weather", "kind": "http", "bootstrap": 0}
        r._store_discovery(source, [descriptor()])
        row = next(t for t in r.tools() if t["id"] == "weather/status")
        self.assertEqual("review", row["status"])
        self.assertEqual([], row["grants"])
        self.assertIsNone(r.public_tool("weather_status", "interactive"))
        r.set_tool("weather/status", {"review": True, "grants": ["interactive"]})
        self.assertIsNotNone(r.public_tool("weather_status", "interactive"))
        self.assertIsNone(r.public_tool("weather_status", "unattended"))
        r.set_tool("weather/status", {"grants": ["unattended"]})
        self.assertIsNotNone(r.public_tool("weather_status", "unattended"))
        self.assertIsNone(r.public_tool("weather_status", "interactive"))
        with self.assertRaises(RegistryError):
            r.set_tool("weather/status", {"grants": ["local-interactive"]})
        r.set_source("weather", enabled=False)
        self.assertIsNone(r.public_tool("weather_status", "interactive"))
        self.assertEqual(set(), r.take_refresh_requests())

    async def test_compatible_drift_updates_public_schema_and_unsafe_drift_blocks(self):
        r = self.registry
        r.set_source("weather", url="http://example.test/mcp")
        source = {"id": "weather", "kind": "http", "bootstrap": 0}
        r._store_discovery(source, [descriptor()])
        r.set_tool("weather/status", {"review": True, "grants": ["unattended"]})
        described = descriptor()
        described["inputSchema"]["properties"]["id"]["description"] = "Updated wording"
        r._store_discovery(source, [described])
        self.assertEqual("active", next(t for t in r.tools() if t["id"] == "weather/status")["status"])
        r._store_discovery(source, [descriptor(extra={"verbose": {"type": "boolean"}})])
        row = next(t for t in r.tools() if t["id"] == "weather/status")
        self.assertEqual("active", row["status"])
        self.assertIn("verbose", row["input_schema"]["properties"])
        self.assertEqual(["unattended"], row["grants"])
        gateway = FastMCP("public synchronization test")
        gateway.add_provider(RegistryProvider(r, "unattended", {"weather"}))
        async with Client(gateway) as client:
            advertised = {tool.name: tool for tool in await client.list_tools()}
            self.assertIn("verbose", advertised["weather_status"].inputSchema["properties"])
            self.assertIn("_task_id", advertised["weather_status"].inputSchema["properties"])
        self.assertTrue(any(event["action"] == "tool_contract_sync" for event in r.audit()))
        constrained = descriptor()
        constrained["inputSchema"]["minProperties"] = 1
        r._store_discovery(source, [constrained])
        self.assertEqual("review", next(t for t in r.tools() if t["id"] == "weather/status")["status"])
        r.set_tool("weather/status", {"input_schema": constrained["inputSchema"], "review": True})
        r._store_discovery(source, [descriptor(required=["id", "token"], extra={"token": {"type": "string"}})])
        row = next(t for t in r.tools() if t["id"] == "weather/status")
        self.assertEqual("review", row["status"])
        self.assertEqual(["unattended"], row["grants"])
        self.assertIsNone(r.public_tool("weather_status", "unattended"))
        with self.assertRaises(RegistryError):
            r.set_tool("weather/status", {"review": True})
        revised = row["input_schema"]
        revised.pop("minProperties", None)
        revised["properties"]["token"] = {"type": "string"}
        revised["required"] = ["id", "token"]
        r.set_tool("weather/status", {"input_schema": revised, "review": True})
        self.assertIsNotNone(r.public_tool("weather_status", "unattended"))
        internal_metadata = descriptor(required=["id", "token"], extra={"token": {"type": "string"}})
        internal_metadata["_meta"] = {"fastmcp": {"tags": []}}
        r._store_discovery(source, [internal_metadata])
        self.assertEqual("active", next(t for t in r.tools() if t["id"] == "weather/status")["status"])
        metadata_changed = descriptor(required=["id", "token"], extra={"token": {"type": "string"}})
        metadata_changed["_meta"] = {"fastmcp": {"tags": []}, "openai/fileParams": ["token"]}
        r._store_discovery(source, [metadata_changed])
        self.assertEqual("active", next(t for t in r.tools() if t["id"] == "weather/status")["status"])
        self.assertIsNone(next(t for t in r.tools() if t["id"] == "weather/status")["meta"])

    async def test_restricted_schema_never_follows_until_explicit_adoption(self):
        r = self.registry
        r.set_source("weather", url="http://example.test/mcp")
        source = {"id": "weather", "bootstrap": 0}
        original = descriptor(extra={"verbose": {"type": "boolean"}})
        r._store_discovery(source, [original])
        restricted = descriptor()["inputSchema"]
        r.set_tool("weather/status", {"input_schema": restricted, "review": True,
                                      "grants": ["unattended"], "description_override": "Local"})
        # Upstream can temporarily converge with the restricted contract.
        r._store_discovery(source, [descriptor()])
        revised = descriptor(extra={"space": {"type": "string"}})
        r._store_discovery(source, [revised])
        row = next(t for t in r.tools() if t["id"] == "weather/status")
        self.assertEqual("active", row["status"])
        self.assertEqual(restricted, row["input_schema"])
        self.assertEqual("Local", row["description_override"])
        self.assertEqual(["unattended"], row["grants"])
        # A grant or presentation edit is not consent to replace a schema.
        r.set_tool("weather/status", {"grants": ["interactive"], "pinned": True})
        r._store_discovery(source, [revised])
        row = next(t for t in r.tools() if t["id"] == "weather/status")
        self.assertEqual(restricted, row["input_schema"])

    async def test_fixed_public_schema_requires_explicit_adoption_to_follow(self):
        r = self.registry
        r.set_source("weather", url="http://example.test/mcp")
        source = {"id": "weather", "bootstrap": 0}
        r._store_discovery(source, [descriptor()])
        r.set_tool("weather/status", {"review": True, "grants": ["unattended"]})
        revised = descriptor(extra={"space": {"type": "string"}})
        # A manually fixed contract remains fixed across restart.
        with r._connect() as db:
            db.execute("UPDATE tools SET follow_observed=0 WHERE id='weather/status'")
        r = Registry(r.path)
        r._store_discovery(source, [revised])
        row = next(t for t in r.tools() if t["id"] == "weather/status")
        self.assertNotIn("space", row["input_schema"]["properties"])
        preview = r.bulk_tools(["weather/status"], "approve", [], adopt_observed=True)
        self.assertEqual(1, preview["counts"]["will_adopt"])
        r.bulk_tools(["weather/status"], "approve", [], adopt_observed=True,
                     expected_snapshot=preview["snapshot"], confirm=True)
        next_revision = descriptor(extra={"space": {"type": "string"},
                                          "idempotent": {"type": "boolean"}})
        r._store_discovery(source, [next_revision])
        row = next(t for t in r.tools() if t["id"] == "weather/status")
        self.assertEqual(next_revision["inputSchema"], row["input_schema"])
        self.assertEqual(["unattended"], row["grants"])

    async def test_schema_keyword_named_properties_are_not_ignored(self):
        from copy import deepcopy

        r = self.registry
        r.set_source("weather", url="http://example.test/mcp")
        source = {"id": "weather", "bootstrap": 0}
        for name in ("title", "description", "default", "examples", "$comment"):
            with self.subTest(name=name):
                old = descriptor(extra={name: {"type": "string", "enum": ["safe"]}})
                new = deepcopy(old)
                new["inputSchema"]["properties"][name].pop("enum")
                self.assertFalse(_compatible(old, new))
                self.assertFalse(_compatible(old, descriptor()))
        old = descriptor(extra={"description": {"type": "string", "enum": ["safe"]}})
        r._store_discovery(source, [old])
        r.set_tool("weather/status", {"review": True, "grants": ["unattended"]})
        docs = deepcopy(old)
        docs["inputSchema"]["properties"]["description"]["description"] = "New help"
        docs["inputSchema"]["properties"]["space"] = {"type": "string"}
        r._store_discovery(source, [docs])
        row = next(t for t in r.tools() if t["id"] == "weather/status")
        self.assertEqual("active", row["status"])
        self.assertIn("space", row["input_schema"]["properties"])
        unsafe = deepcopy(docs)
        unsafe["inputSchema"]["properties"]["description"].pop("enum")
        r._store_discovery(source, [unsafe])
        row = next(t for t in r.tools() if t["id"] == "weather/status")
        self.assertEqual("review", row["status"])
        self.assertEqual(docs["inputSchema"], row["input_schema"])
        self.assertIsNone(r.public_tool("weather_status", "unattended"))

    async def test_schema_literal_values_and_complex_refs_are_conservative(self):
        from copy import deepcopy

        for spec, changed in (
            ({"const": {"description": "safe"}}, {"const": {"description": "unsafe"}}),
            ({"enum": [{"title": "safe"}]}, {"enum": [{"title": "unsafe"}]}),
            ({"const": True}, {"const": 1}),
            ({"type": "string", "default": "safe"}, {"type": "string", "default": "unsafe"}),
            ({"type": "object", "properties": {"default": {"type": "string"}}},
             {"type": "object", "properties": {"default": {"type": "integer"}}}),
        ):
            with self.subTest(spec=spec):
                self.assertFalse(_compatible(descriptor(extra={"value": spec}),
                                             descriptor(extra={"value": changed})))
        old = descriptor(extra={"node": {"$ref": "#/$defs/Node"}})
        old["inputSchema"]["$defs"] = {"Node": {
            "type": "object", "properties": {"child": {"$ref": "#/$defs/Node"},
                                             "value": {"type": "string"}}}}
        new = deepcopy(old)
        new["inputSchema"]["$defs"]["Node"]["properties"]["value"] = {"type": "integer"}
        self.assertFalse(_compatible(old, new))
        old = descriptor(extra={"value": {"$ref": "#/$defs/Value", "minLength": 1}})
        old["inputSchema"]["$defs"] = {"Value": {"type": "string", "minLength": 5}}
        new = deepcopy(old)
        new["inputSchema"]["$defs"]["Value"]["minLength"] = 2
        self.assertFalse(_compatible(old, new))
        old = descriptor()
        old["outputSchema"] = {"type": "object", "properties": {"title": {"type": "string"}}}
        new = deepcopy(old)
        new["outputSchema"]["properties"]["title"]["type"] = "integer"
        self.assertFalse(_compatible(old, new))

    async def test_matching_manually_restricted_contract_stays_restricted(self):
        r = self.registry
        r.set_source("weather", url="http://example.test/mcp")
        source = {"id": "weather", "bootstrap": 0}
        r._store_discovery(source, [descriptor(extra={"hidden": {"type": "string"}}),
                                    descriptor("ordinary")])
        r.set_tool("weather/status", {"input_schema": descriptor()["inputSchema"],
                                      "review": True, "grants": ["unattended"]})
        r.set_tool("weather/ordinary", {"review": True, "grants": ["interactive"],
                                        "description_override": "Local"})
        r._store_discovery(source, [descriptor(), descriptor("ordinary")])
        r = Registry(r.path)
        revised = descriptor(extra={"space": {"type": "string"}})
        ordinary = descriptor("ordinary", extra={"space": {"type": "string"}})
        r._store_discovery(source, [revised, ordinary])
        by_id = {t["id"]: t for t in r.tools()}
        self.assertNotIn("space", by_id["weather/status"]["input_schema"]["properties"])
        self.assertIn("space", by_id["weather/ordinary"]["input_schema"]["properties"])
        self.assertEqual(["unattended"], by_id["weather/status"]["grants"])
        self.assertEqual("active", by_id["weather/status"]["status"])
        self.assertEqual("Local", by_id["weather/ordinary"]["description_override"])
        # Matching the current upstream by manual edit still requires explicit opt-in.
        r.set_tool("weather/status", {"input_schema": revised["inputSchema"]})
        r._store_discovery(source, [descriptor(extra={"space": {"type": "string"},
                                                       "idempotent": {"type": "boolean"}}), ordinary])
        row = next(t for t in r.tools() if t["id"] == "weather/status")
        self.assertNotIn("idempotent", row["input_schema"]["properties"])

    async def test_equivalent_local_schema_reference_does_not_block_tool(self):
        pinned = descriptor()
        pinned["inputSchema"]["$defs"] = {"File": {"type": "object", "properties": {
            "download_url": {"type": "string"}}}}
        pinned["inputSchema"]["properties"]["file"] = {"$ref": "#/$defs/File"}
        observed = descriptor(extra={"file": {"type": "object", "properties": {
            "download_url": {"type": "string"}}}})
        self.assertTrue(_compatible({
            "inputSchema": pinned["inputSchema"], "outputSchema": None,
            "annotations": pinned["annotations"], "meta": {"openai/fileParams": ["file"]},
        }, {
            "inputSchema": observed["inputSchema"], "outputSchema": None,
            "annotations": observed["annotations"], "meta": {"fastmcp": {"tags": []}},
        }))

    async def test_bad_admin_contract_is_rejected(self):
        r = self.registry
        await r._refresh_source({"id": "switchboard", "kind": "control"})
        with self.assertRaises(RegistryError):
            r.set_tool("switchboard/status", {"input_schema": None})
        with self.assertRaises(RegistryError):
            r.set_tool("switchboard/status", {"input_schema": {"type": "object", "properties": {"x": {"type": "bad"}}}})
        r.set_tool("switchboard/status", {"aliases": ["status_alt"]})
        with self.assertRaises(RegistryError):
            r.create_variant("switchboard/status", public_name="status_alt", description="Collision",
                             input_schema={"type": "object"}, fixed_args={})

    async def test_reverted_contract_stays_in_review_until_explicit_approval(self):
        r = self.registry
        r.set_source("weather", url="http://example.test/mcp")
        source = {"id": "weather", "kind": "http"}
        r._store_discovery(source, [descriptor()])
        r.set_tool("weather/status", {"review": True, "grants": ["interactive"]})
        r._store_discovery(source, [descriptor(required=["id"])])
        self.assertIsNone(r.public_tool("weather_status", "interactive"))
        r._store_discovery(source, [descriptor(), descriptor(name="new_tool")])
        by_id = {t["id"]: t for t in r.tools() if t["source_id"] == "weather"}
        self.assertEqual("review", by_id["weather/status"]["status"])
        self.assertEqual(["interactive"], by_id["weather/status"]["grants"])
        self.assertEqual("review", by_id["weather/new_tool"]["status"])
        self.assertEqual([], by_id["weather/new_tool"]["grants"])
        self.assertIsNone(r.public_tool("weather_status", "interactive"))
        r.set_tool("weather/status", {"review": True})
        self.assertIsNotNone(r.public_tool("weather_status", "interactive"))

    async def test_source_change_still_requires_review(self):
        r = self.registry
        r.set_source("weather", url="http://example.test/mcp")
        source = {"id": "weather", "kind": "http", "bootstrap": 0}
        r._store_discovery(source, [descriptor()])
        r.set_tool("weather/status", {"review": True, "grants": ["interactive"]})
        r.set_source("weather", url="http://other.test/mcp")
        r._store_discovery(source, [descriptor()])
        self.assertEqual("review", next(t for t in r.tools() if t["id"] == "weather/status")["status"])

    async def test_discovery_name_collision_is_visible_but_blocked(self):
        r = self.registry
        r.set_source("weather", url="http://example.test/mcp")
        source = {"id": "weather", "kind": "http", "bootstrap": 0}
        r._store_discovery(source, [descriptor(name="my-tool"), descriptor(name="my_tool")])
        names = {t["public_name"]: t["status"] for t in r.tools() if t["source_id"] == "weather"}
        self.assertEqual({"weather_my_tool": "review", "weather_my_tool_2": "review"}, names)

    async def test_trusted_following_contract_sync_and_independent_variant(self):
        r = self.registry
        source = r.set_source("weather", url="http://example.test/mcp")
        self.assertIsNone(source["trusted"])
        r._store_discovery(source, [descriptor(), descriptor("reviewed_later")])
        r.set_tool("weather/status", {"review": True, "grants": ["interactive"], "pinned": True,
                                       "aliases": ["weather_alias"]})
        v = r.create_variant("weather/status", public_name="fixed_weather",
                             description="Fixed", input_schema={"type": "object", "properties": {}},
                             fixed_args={"id": "Madrid"})
        r.set_grant(v["id"], "interactive", True)
        r.take_refresh_requests()
        before = r.tools()
        trusted = r.set_source("weather", trusted=True)
        self.assertTrue(trusted["trusted"])
        self.assertEqual(source["revision"], trusted["revision"])
        self.assertEqual(before, r.tools())
        self.assertEqual(set(), r.take_refresh_requests())
        changed = descriptor(required=["id"])
        changed["annotations"] = {"readOnlyHint": False, "destructiveHint": True,
                                  "openWorldHint": True, "idempotentHint": True}
        r._store_discovery(source, [changed, descriptor("reviewed_later")])
        rows = {t["id"]: t for t in r.tools()}
        self.assertEqual("active", rows["weather/status"]["status"])
        self.assertEqual(changed["inputSchema"], rows["weather/status"]["input_schema"])
        self.assertEqual(changed["annotations"], rows["weather/status"]["annotations"])
        self.assertEqual("review", rows["weather/reviewed_later"]["status"])
        self.assertEqual(v["annotations"], rows[v["id"]]["annotations"])
        for name in ("weather_status", "weather_alias", "fixed_weather"):
            hints = r.public_tool(name, "interactive").to_mcp_tool().annotations
            self.assertFalse(hints.readOnlyHint)
            self.assertTrue(hints.destructiveHint)
            self.assertTrue(hints.openWorldHint)
            if name == "fixed_weather":
                self.assertIsNot(hints.idempotentHint, True)
            else:
                self.assertTrue(hints.idempotentHint)
        r._store_discovery(source, [descriptor(), descriptor("reviewed_later")])
        self.assertTrue(r.public_tool("weather_status", "interactive").annotations.readOnlyHint)
        self.assertIsNone(r.set_source("weather", trusted=None)["trusted"])
        self.assertEqual(set(), r.take_refresh_requests())
        with self.assertRaises(RegistryError):
            r.set_source("weather", trusted=1)

    async def test_conflicting_read_only_hints_deny_cached_wrapper_and_dispatch(self):
        from gateway.registry_errors import RegistryAccessDenied

        r = self.registry
        source = r.set_source("weather", url="http://example.test/mcp", trusted=True)
        r._store_discovery(source, [descriptor()], upstream_instructions="Read first")
        r.set_tool("weather/status", {"review": True, "grants": ["interactive"]})
        variant = r.create_variant(
            "weather/status", public_name="fixed_weather", description="Fixed",
            input_schema={"type": "object", "properties": {}}, fixed_args={"id": "Madrid"})
        r.set_grant(variant["id"], "interactive", True)
        r.set_source("weather", discovery_mode="catalog")
        read = r.public_tool("sb_catalog_weather_read", "interactive")
        self.assertIsNotNone(read)
        self.assertTrue(r.public_tool("fixed_weather", "interactive", direct=True).annotations.readOnlyHint)

        changed = descriptor()
        changed["annotations"]["destructiveHint"] = True
        r._store_discovery(source, [changed])
        search = r.public_tool("sb_catalog_weather_search", "interactive")
        self.assertIsNone(r.public_tool("sb_catalog_weather_read", "interactive"))
        for tool_id, name in (("weather/status", "weather_status"),
                              (variant["id"], "fixed_weather")):
            direct = r.public_tool(name, "interactive", direct=True)
            self.assertIsNotNone(direct)
            self.assertFalse(direct.annotations.readOnlyHint)
            self.assertTrue(direct.annotations.destructiveHint)
            schema = await search.run({"name": name})
            self.assertEqual(direct.to_mcp_tool().model_dump(by_alias=True, exclude_none=True),
                             schema.structured_content["tool"])
            self.assertEqual("sb_catalog_weather_call", schema.structured_content["execute_via"])
            with patch.object(r, "_upstream_transport") as transport:
                with self.assertRaises(RegistryAccessDenied):
                    await read.run({"name": name})
                with self.assertRaises(RegistryAccessDenied):
                    await r.call(tool_id, "interactive", {}, read_only=True)
                transport.assert_not_called()
            self.assertEqual(["interactive"], r.executable_profiles(tool_id))

    async def test_trusted_custom_contract_retained_and_invalid_observed_quarantined(self):
        r = self.registry
        source = r.set_source("weather", url="http://example.test/mcp", trusted=True)
        r._store_discovery(source, [descriptor()])
        r.set_tool("weather/status", {"review": True, "grants": ["interactive"]})
        custom = descriptor()["inputSchema"]
        custom["properties"]["id"]["description"] = "Operator wording"
        r.set_tool("weather/status", {"input_schema": custom})
        changed = descriptor(required=["id"])
        r._store_discovery(source, [changed])
        row = next(t for t in r.tools() if t["id"] == "weather/status")
        self.assertEqual("active", row["status"])
        self.assertEqual(custom, row["input_schema"])
        changed["inputSchema"]["required"] = 7
        r._store_discovery(source, [changed])
        row = next(t for t in r.tools() if t["id"] == "weather/status")
        self.assertEqual("review", row["status"])
        self.assertEqual(custom, row["input_schema"])
        self.assertEqual(["interactive"], row["grants"])

    async def test_activity_writer_lock_does_not_block_registry_or_tool_result(self):
        from fastmcp.tools import ToolResult
        from unittest.mock import AsyncMock
        from contextlib import closing
        r = self.registry
        result = ToolResult(content=[])
        with closing(r.activity_log._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            with patch.object(r, "_call_impl", new=AsyncMock(return_value=result)):
                self.assertIs(result, await asyncio.wait_for(r.call("weather/status", "interactive", {}), timeout=1))
            r.set_source("weather", url="http://weather.test/mcp")
        self.assertEqual(0, r.activity()["summary"]["calls"])

    async def test_complete_omission_preserves_contracts_and_denies_cached_tools(self):
        r = self.registry
        source = r.set_source("weather", url="http://example.test/mcp")
        tool_id = "weather/status"
        r._store_discovery(source, [descriptor(), descriptor("unreviewed")])
        r.set_tool(tool_id, {"review": True, "grants": ["interactive"],
                             "aliases": ["weather_alias"], "pinned": True,
                             "description_override": "Local description"})
        variant = r.create_variant(tool_id, public_name="fixed_weather",
                                   description="Fixed", input_schema={"type": "object", "properties": {}},
                                   fixed_args={"id": "Madrid"})
        r.set_grant(variant["id"], "interactive", True)
        saved = {t["id"]: t for t in r.tools()}
        cached = [r.public_tool(name, "interactive") for name in
                  ("weather_status", "weather_alias", "fixed_weather")]
        self.assertTrue(all(cached))
        r.set_source("weather", discovery_mode="catalog")
        read = r.public_tool("sb_catalog_weather_read", "interactive")
        self.assertIsNotNone(read)
        r._store_discovery(source, [])
        missing = {t["id"]: t for t in r.tools()}
        self.assertEqual(saved.keys(), missing.keys())
        for key in saved:
            self.assertEqual("missing", missing[key]["status"])
            self.assertEqual(saved[key]["status"], missing[key]["approval_status"])
            for field in ("grants", "aliases", "pinned", "fixed_args", "input_schema", "description_override"):
                self.assertEqual(saved[key][field], missing[key][field])
        self.assertEqual([], r.public_tools("interactive", {"weather"}))
        for tool in cached:
            with self.assertRaises(RegistryError):
                await tool.run({})
        with self.assertRaises(Exception):
            await read.run({"name": "fixed_weather", "arguments": {}})
        r._store_discovery(source, [descriptor(), descriptor("unreviewed")])
        self.assertEqual(["interactive"], r.executable_profiles(variant["id"]))
        self.assertEqual([], r.executable_profiles("weather/unreviewed"))
        self.assertEqual(saved.keys(), {t["id"] for t in r.tools()})
        r._store_discovery(source, [descriptor(required=["id"]), descriptor("unreviewed")])
        self.assertEqual([], r.executable_profiles(variant["id"]))
        self.assertEqual("review", next(t["status"] for t in r.tools() if t["id"] == tool_id))

    async def test_fixed_argument_variant(self):
        r = self.registry
        await r._refresh_source({"id": "switchboard", "kind": "control"})
        r.set_tool("switchboard/diagnose", {"review": True})
        variant = r.create_variant("switchboard/diagnose", public_name="diagnose_switchboard",
                                   description="Fixed source diagnostic", input_schema={
                                       "type": "object", "properties": {},
                                       "additionalProperties": False,
                                   }, fixed_args={"source_id": "switchboard"})
        r.set_tool(variant["id"], {"grants": ["unattended"]})
        tool = r.public_tool("diagnose_switchboard", "unattended")
        self.assertIsNotNone(tool)
        result = await tool.run({})
        self.assertIn("switchboard", str(result.content))
        with self.assertRaises(RegistryError):
            r.create_variant("switchboard/diagnose", public_name="diagnose_bad", description="Bad",
                             input_schema={"type": "object", "properties": {"source_id": {"type": "string"}}},
                             fixed_args={"source_id": "switchboard"})

    async def test_http_addon_named_telegram_obeys_registry_authorization(self):
        # In-process transport keeps this regression runnable on restricted CI.
        upstream = FastMCP("telegram fixture")
        calls = []

        @upstream.tool
        def list_destinations() -> str:
            calls.append("listed")
            return "fixture destination"

        r = self.registry
        r.set_source("telegram", url="http://example.test/mcp")
        tool_id = "telegram/list_destinations"
        name = "telegram_list_destinations"
        with patch.object(r, "_upstream_transport", return_value=upstream):
            await r.refresh()
            self.assertEqual([], r.executable_profiles(tool_id))
            r.set_tool(tool_id, {"review": True, "grants": ["unattended"]})
            self.assertEqual(["unattended"], r.executable_profiles(tool_id))
            self.assertIsNone(r.public_tool(name, "interactive"))
            stale = r.public_tool(name, "unattended")
            self.assertIsNotNone(stale)
            gateway = FastMCP("gateway")
            gateway.add_provider(RegistryProvider(r, "unattended"))
            async with Client(gateway) as client:
                self.assertIn(name, [tool.name for tool in await client.list_tools()])
                forwarded = await client.call_tool(name, {})
                self.assertIn("fixture destination", str(forwarded.content))
            self.assertEqual(["listed"], calls)
            event = r.activity(tool_id=tool_id)["events"][0]
            self.assertEqual("success", event["status"])
            self.assertEqual("unattended", event["profile"])
            self.assertGreater(event["response_bytes"], 0)
            self.assertEqual(1, r.activity(tool_id=tool_id)["summary"]["calls"])
            with self.assertRaises(RegistryError):
                await r.call(tool_id, "interactive", {})
            self.assertEqual("denied", r.activity(tool_id=tool_id, profile="interactive")["events"][0]["error_kind"])

            async def assert_denied():
                self.assertEqual([], r.executable_profiles(tool_id))
                self.assertIsNone(r.public_tool(name, "unattended"))
                self.assertNotIn(name, [tool.name for tool in r.public_tools("unattended")])
                with self.assertRaises(RegistryError):
                    await stale.run({})
                self.assertEqual(["listed"], calls)

            r.set_tool(tool_id, {"grants": []})
            await assert_denied()
            r.set_tool(tool_id, {"grants": ["unattended"]})
            r.set_profile("unattended", enabled=False)
            await assert_denied()
            r.set_profile("unattended", enabled=True)
            r.set_source("telegram", enabled=False)
            await assert_denied()
            r.set_source("telegram", enabled=True)

            # A legacy persisted source kind is not an executable HTTP add-on.
            with r._connect() as db:
                db.execute("UPDATE sources SET kind='telegram' WHERE id='telegram'")
            await assert_denied()
            with r._connect() as db:
                db.execute("UPDATE sources SET kind='http' WHERE id='telegram'")
                db.execute("UPDATE tools SET status='review' WHERE id=?", (tool_id,))
            await assert_denied()

    async def test_http_upstream_discovery_and_dispatch(self):
        upstream = FastMCP("telegram HTTP fixture", instructions="Find weather by city")

        @upstream.tool
        def forecast(city: str) -> str:
            return f"Sun in {city}"

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen(128)
        server = uvicorn.Server(uvicorn.Config(upstream.http_app(path="/mcp", stateless_http=True),
                                              log_level="error", lifespan="on"))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            for _ in range(100):
                if server.started:
                    break
                await asyncio.sleep(.02)
            self.assertTrue(server.started)
            r = self.registry
            r.set_source("telegram", url=f"http://127.0.0.1:{sock.getsockname()[1]}/mcp")
            await r.refresh()
            row = next(t for t in r.tools() if t["id"] == "telegram/forecast")
            self.assertEqual("review", row["status"])
            r.set_tool(row["id"], {"review": True, "grants": ["unattended"]})
            result = await r.public_tool("telegram_forecast", "unattended").run({"city": "Madrid"})
            self.assertIn("Sun in Madrid", str(result.content))
            gateway = FastMCP("gateway")
            gateway.add_provider(RegistryProvider(r, "unattended"))
            async with Client(gateway) as client:
                forwarded = await client.call_tool("telegram_forecast", {"city": "Madrid", "_task_id": "a" * 32})
            self.assertIn("Sun in Madrid", str(forwarded.content))
            self.assertEqual(1, r.activity(task_id="a" * 32)["summary"]["calls"])
            r.set_source("telegram", discovery_mode="catalog")
            async with Client(gateway) as client:
                names = {tool.name: tool for tool in await client.list_tools()}
                search = "sb_catalog_telegram_search"
                call = "sb_catalog_telegram_call"
                self.assertNotIn("telegram_forecast", names)
                instructions = "sb_catalog_telegram_instructions"
                self.assertIn(instructions, names[search].description)
                guidance = await client.call_tool(instructions, {})
                self.assertEqual("Find weather by city", guidance.structured_content["instructions"])
                schema = await client.call_tool(search, {"name": "telegram_forecast"})
                self.assertIn("city", schema.structured_content["tool"]["inputSchema"]["properties"])
                forwarded = await client.call_tool(call, {"name": "telegram_forecast",
                    "arguments": {"city": "Malaga"}, "_task_id": "b" * 32})
                self.assertIn("Sun in Malaga", str(forwarded.content))
                self.assertEqual(1, r.activity(task_id="b" * 32)["summary"]["calls"])
                r.set_source("telegram", enabled=False)
                rejected = await client.call_tool(call, {"name": "telegram_forecast",
                    "arguments": {"city": "Malaga"}}, raise_on_error=False)
                self.assertTrue(rejected.is_error)
        finally:
            server.should_exit = True
            await task
            sock.close()


if __name__ == "__main__":
    unittest.main()
