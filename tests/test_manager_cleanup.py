"""Manager-only projections and asynchronous proxy regressions."""
import asyncio
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from gateway.registry import Registry, RegistryConflict
from infrastructure_admin.addon_ui_adapter import proxy


def descriptor(annotations):
    return {"name": "read", "inputSchema": {"type": "object", "properties": {}},
            "annotations": annotations}


class ManagerProjectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.r = Registry.provision(Path(tmp.name) / "registry.sqlite3", private_unattended=False)
        self.source = self.r.set_source("weather", url="http://weather.test/mcp", trusted=True)
        self.tool_id = "weather/read"
        self.r._store_discovery(self.source, [descriptor({"readOnlyHint": True})])

    def records(self):
        rows = {t["id"]: t for t in self.r.tools()}
        for tool_id, row in rows.items():
            self.assertEqual(self.r.executable_profiles(tool_id), row["executable_profiles"])
        return rows

    def test_eligibility_matches_registry_and_retains_grants(self):
        r, tool_id = self.r, self.tool_id
        r.set_tool(tool_id, {"review": True, "grants": ["interactive"]})
        variant = r.create_variant(tool_id, public_name="fixed_weather", description="Fixed",
                                   input_schema={"type": "object"}, fixed_args={})
        r.set_grant(variant["id"], "interactive", True)
        self.assertEqual(["interactive"], self.records()[tool_id]["executable_profiles"])
        r._record_health(self.source, "offline")
        self.assertEqual(["interactive"], self.records()[tool_id]["executable_profiles"])
        r.set_profile("interactive", enabled=False)
        self.assertEqual(["interactive"], self.records()[tool_id]["grants"])
        self.assertEqual([], self.records()[tool_id]["executable_profiles"])
        r.set_profile("interactive", enabled=True)
        r.set_source("weather", enabled=False)
        self.assertEqual([], self.records()[tool_id]["executable_profiles"])
        source = r.set_source("weather", enabled=True)
        r._store_discovery(source, [descriptor({"readOnlyHint": True})])
        r.set_tool(tool_id, {"review": True})
        r._store_discovery(source, [])
        self.assertEqual([], self.records()[variant["id"]]["executable_profiles"])
        self.assertEqual(["interactive"], self.records()[variant["id"]]["grants"])
        r._store_discovery(source, [descriptor({"readOnlyHint": True})])
        with r._connect() as db:
            db.execute("UPDATE tools SET status='review' WHERE id=?", (tool_id,))
        self.assertEqual([], self.records()[variant["id"]]["executable_profiles"])

    def test_preview_safety_keep_adopt_and_parent_snapshot(self):
        r, tool_id = self.r, self.tool_id
        def preview(id, adopt=False):
            return r.bulk_tools([id], "approve", [], adopt_observed=adopt, include_review_tool=True)
        self.assertEqual("read_only", preview(tool_id)["review_safety"])
        r.set_tool(tool_id, {"annotations": {}, "effects": "Operator text"})
        self.assertNotEqual("read_only", preview(tool_id)["review_safety"])
        self.assertEqual("read_only", preview(tool_id, True)["review_safety"])
        self.assertEqual("Operator text", preview(tool_id, True)["review_tool"]["effects"])
        r.set_tool(tool_id, {"annotations": {"readOnlyHint": True}, "review": True})
        variant = r.create_variant(tool_id, public_name="fixed_weather", description="Fixed",
                                   input_schema={"type": "object"}, fixed_args={})
        with r._connect() as db:
            db.execute("UPDATE tools SET status='review' WHERE id=?", (variant["id"],))
        before = preview(variant["id"])
        self.assertEqual("read_only", before["review_safety"])
        r._store_discovery(self.source, [descriptor({"readOnlyHint": True, "destructiveHint": True})])
        after = preview(variant["id"])
        self.assertEqual("destructive", after["review_safety"])
        self.assertNotEqual(before["snapshot"], after["snapshot"])
        with self.assertRaises(RegistryConflict):
            r.bulk_tools([variant["id"]], "approve", [], confirm=True, expected_snapshot=before["snapshot"])
        self.assertEqual("destructive", preview(tool_id, True)["review_safety"])
        r._store_discovery(self.source, [descriptor(None)])
        self.assertNotEqual("read_only", preview(tool_id, True)["review_safety"])


class ProxyLookupTests(unittest.IsolatedAsyncioTestCase):
    async def test_blocked_lookup_does_not_block_loop(self):
        entered, release = threading.Event(), threading.Event()

        def lookup(instance):
            entered.set()
            if not release.wait(2):
                raise AssertionError("event loop blocked by add-on lookup")
            return None

        request = SimpleNamespace(path_params={"instance": "example"}, url=SimpleNamespace(query=""),
                                  app=SimpleNamespace(state=SimpleNamespace(
                                      registry=SimpleNamespace(ui_target=lookup))))
        task = asyncio.create_task(proxy(request))
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 1))
            self.assertFalse(task.done())
        finally:
            release.set()
            result = await task
        self.assertEqual(404, result.status_code)
