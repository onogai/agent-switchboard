"""Per-source Gateway admission and bounded drain for owned Host deployments.

Only the Gateway process owns admission. Its operation executor must close
the durable Registry gate through begin_cutover(), before waiting for drain or
changing the runtime endpoint. Installer physical transitions additionally
advance the durable Registry fence generation, even for closed gates; they
cannot take these process-local locks. Non-Host sources do not use them.
"""
import asyncio
from contextlib import asynccontextmanager

from . import host_deployments
from .registry_errors import RegistryAccessDenied, RegistryConflict


class HostAdmission:
    def __init__(self, connect):
        self.connect = connect
        self.locks = {}
        self.inflight = {}

    def _lock(self, source_id):
        return self.locks.setdefault(source_id, asyncio.Lock())

    @asynccontextmanager
    async def admit_call(self, row, tool_id, profile, lookup):
        source_id = row["source_id"]
        # Re-authorize under the same per-source lock used to close the gate.
        async with self._lock(source_id):
            current = await asyncio.to_thread(lookup, tool_id, profile)
            if (current is None or current["source_id"] != source_id
                    or current["source_revision"] != row["source_revision"]):
                raise RegistryAccessDenied("Host deployment changed or is unavailable")
            lease = asyncio.get_running_loop().create_future()
            calls = self.inflight.setdefault(source_id, {})
            calls[lease] = asyncio.current_task()
        try:
            yield current
        finally:
            # Synchronous removal is safe in the single dispatch event loop.
            calls.pop(lease, None)
            if not lease.done():
                lease.set_result(None)

    async def begin_cutover(self, source_id, operation_id, candidate_version):
        async with self._lock(source_id):
            return await asyncio.to_thread(host_deployments.begin_cutover, self.connect,
                                           source_id, operation_id, candidate_version)

    async def close_gate(self, source_id):
        async with self._lock(source_id):
            return await asyncio.to_thread(host_deployments.close_gate, self.connect, source_id)

    async def drain_calls(self, source_id, *, timeout=30, cancel_timeout=5):
        async with self._lock(source_id):
            state = await asyncio.to_thread(host_deployments.get_deployment, self.connect, source_id)
            if not state["gate_closed"]:
                raise RegistryConflict("Close the deployment gate before draining")
            calls = dict(self.inflight.get(source_id, {}))
        if not calls:
            return
        _, pending = await asyncio.wait(calls, timeout=timeout)
        for lease in pending:
            calls[lease].cancel()
        if pending:
            _, pending = await asyncio.wait(pending, timeout=cancel_timeout)
        if pending:
            raise RegistryConflict("Host calls did not drain; deployment must remain gated")
