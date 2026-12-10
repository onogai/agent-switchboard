import asyncio
import threading
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from gateway import dispatch, host_deployments as hd
from gateway.registry import Registry, RegistryAccessDenied


def descriptor():
    return {"name": "status", "description": "Read status",
            "inputSchema": {"type": "object", "properties": {}},
            "annotations": {"readOnlyHint": True, "destructiveHint": False,
                            "openWorldHint": False}}


class AdmissionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.r = Registry.provision(Path(self.temp.name) / "gateway.sqlite3", private_unattended=False)
        hd.reserve_source(self.r._connect, "example", "/mcp")
        first = hd.begin_cutover(self.r._connect, "example", "a"*32, "a"*32)
        self.commit(first)
        self.r.set_tool("example/status", {"review": True, "grants": ["interactive"]})
        self.r.set_source("unrelated", url="http://unrelated.test/mcp")
        self.r._store_discovery({"id": "unrelated"}, [descriptor()])
        self.r.set_tool("unrelated/status", {"review": True, "grants": ["interactive"]})

    def commit(self, state):
        candidate = {"operation_id": state["operation_id"], "generation": state["generation"],
                     "version": state["candidate_version"]}
        self.assertTrue(self.r._store_discovery({"id": "example"}, [descriptor()], deployment=candidate))
        hd.open_committed_gate(self.r._connect, "example", candidate)

    async def test_lookup_before_swap_cannot_reach_replacement(self):
        looked_up, resume = threading.Event(), threading.Event()
        real_lookup = self.r._execution_row

        def paused_lookup(*args):
            row = real_lookup(*args)
            if not looked_up.is_set():
                looked_up.set()
                if not resume.wait(10):
                    raise RuntimeError("test lookup timed out")
            return row

        with patch.object(self.r, "_execution_row", side_effect=paused_lookup), patch.object(
                dispatch, "_execute_row", new_callable=AsyncMock) as invoke:
            task = asyncio.create_task(self.r._call_impl("example/status", "interactive", {}))
            try:
                self.assertTrue(await asyncio.to_thread(looked_up.wait, 5))
                state = await self.r.host_admission.begin_cutover("example", "b"*32, "b"*32)
                await self.r.host_admission.drain_calls("example", timeout=.1)
                self.commit(state)
            finally:
                resume.set()
            with self.assertRaises(RegistryAccessDenied):
                await task
            invoke.assert_not_awaited()

    async def test_drain_cancels_only_affected_source(self):
        entered = asyncio.Event()
        release = asyncio.Event()
        async def invoke(row, *args, **kwargs):
            if row["source_id"] == "example":
                entered.set()
                await release.wait()
            return "unrelated-ok"
        with patch.object(dispatch, "_execute_row", side_effect=invoke):
            task = asyncio.create_task(self.r._call_impl("example/status", "interactive", {}))
            try:
                await asyncio.wait_for(entered.wait(), 5)
                await self.r.host_admission.begin_cutover("example", "c"*32, "c"*32)
                with self.assertRaises(RegistryAccessDenied):
                    await self.r._call_impl("example/status", "interactive", {})
                self.assertEqual(await self.r._call_impl("unrelated/status", "interactive", {}), "unrelated-ok")
                await self.r.host_admission.drain_calls("example", timeout=.01)
                with self.assertRaises(asyncio.CancelledError):
                    await task
            finally:
                release.set()
                if not task.done():
                    await task

    async def test_direct_catalog_and_variant_share_cutover_drain(self):
        variant = self.r.create_variant("example/status", public_name="example_variant",
                                        description="Read fixture status",
                                        input_schema={"type": "object", "properties": {}}, fixed_args={})
        self.r.set_grant(variant["id"], "interactive", True)
        direct = self.r.public_tool("example_status", "interactive", direct=True)
        variant_tool = self.r.public_tool("example_variant", "interactive", direct=True)
        self.r.set_source("example", discovery_mode="catalog")
        wrapper = self.r.public_tool("sb_catalog_example_call", "interactive")
        self.assertIsNotNone(direct)
        self.assertIsNotNone(variant_tool)
        self.assertIsNotNone(wrapper)
        calls = [(direct, {}), (variant_tool, {}),
                 (wrapper, {"name": "example_status", "arguments": {}})]
        entered, release = asyncio.Event(), asyncio.Event()
        admitted = []

        async def invoke(row, *args, **kwargs):
            from fastmcp.tools import ToolResult
            admitted.append(row["id"])
            if len(admitted) == 3:
                entered.set()
            await release.wait()
            return ToolResult(content=[])

        with patch.object(dispatch, "_execute_row", side_effect=invoke):
            tasks = [asyncio.create_task(tool.run(args)) for tool, args in calls]
            try:
                await asyncio.wait_for(entered.wait(), 5)
                self.assertCountEqual(admitted, ["example/status", "example/status", variant["id"]])
                state = await self.r.host_admission.begin_cutover("example", "d"*32, "d"*32)
                # Previously obtained presentation objects cannot bypass admission.
                for tool, args in calls:
                    with self.assertRaises(RegistryAccessDenied):
                        await tool.run(args)
                await self.r.host_admission.drain_calls("example", timeout=.01)
                results = await asyncio.gather(*tasks, return_exceptions=True)
                self.assertTrue(all(isinstance(result, asyncio.CancelledError) for result in results))
                self.r.set_source("example", enabled=False)
                self.commit(state)
                self.assertIsNone(self.r.public_tool("example_status", "interactive", direct=True))
                self.assertIsNone(self.r.public_tool("example_variant", "interactive", direct=True))
                self.assertIsNone(self.r.public_tool("sb_catalog_example_call", "interactive"))
                self.r.set_source("example", enabled=True)
                self.assertIsNotNone(self.r.public_tool("example_variant", "interactive", direct=True))
                self.assertIsNotNone(self.r.public_tool("sb_catalog_example_call", "interactive"))
            finally:
                release.set()
                await asyncio.gather(*tasks, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()
