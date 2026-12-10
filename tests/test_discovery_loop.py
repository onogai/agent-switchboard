"""Background discovery failure and cancellation regression."""
import asyncio
import unittest
from unittest.mock import AsyncMock, Mock

from gateway.discovery_loop import refresh_loop


class DiscoveryLoopTests(unittest.IsolatedAsyncioTestCase):
    async def test_recovers_after_take_and_refresh_failure(self):
        completed = asyncio.Event()
        registry = Mock()
        requests = iter([RuntimeError("private retrieval error"), {"first"}, {"later"}])

        def take():
            pending = next(requests, set())
            if isinstance(pending, Exception):
                raise pending
            return pending

        registry.take_refresh_requests.side_effect = take

        async def refresh(ids):
            if ids == {"first"}:
                raise RuntimeError("private refresh error")
            self.assertEqual({"later"}, ids)
            completed.set()

        registry.refresh = AsyncMock(side_effect=refresh)
        with self.assertLogs("gateway.discovery_loop", level="WARNING") as logs:
            task = asyncio.create_task(refresh_loop(registry, interval=0))
            try:
                await asyncio.wait_for(completed.wait(), 2)
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
        self.assertEqual(2, registry.refresh.await_count)
        self.assertGreaterEqual(len(logs.output), 2)
        self.assertNotIn("private", " ".join(logs.output))
