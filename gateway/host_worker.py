"""Single Gateway worker: durable claims, sequencing, and boot recovery.

Deployment execution and lifecycle implement transitions. Neither claims a
new operation or owns a worker. The only cross-process publication fence is
the Registry generation, not an asyncio lock that Installer cannot acquire.
"""
import asyncio
import logging

from . import host_deployments as hd
from .host_backend import HostError
from .host_executor import HostExecutor
from .host_lifecycle import HostLifecycle
from .host_physical import physical_execution_permitted, read_physical_state

log = logging.getLogger(__name__)


class HostWorker:
    def __init__(self, registry, store, *, executor=None):
        self.registry = registry
        self.store = store
        self.executor = executor or HostExecutor(registry, store)
        self.connect = self.executor.connect
        self.admission = self.executor.admission
        self.backend = self.executor.backend
        self.lifecycle = HostLifecycle(self.executor)

    async def execute(self, op):
        await self.executor.execute(op, prepare_candidate=self._prepare_candidate)

    async def apply_lifecycle(self, request, *, interrupted=False, offline=False):
        try:
            if offline:
                outcome = await self.lifecycle.apply_offline(request)
            else:
                outcome = await self.lifecycle.apply(request, self.activate, interrupted=interrupted)
            await asyncio.to_thread(self.store.finish_lifecycle, request["id"], succeeded=True, outcome=outcome)
            return True
        except Exception as exc:
            await asyncio.to_thread(self.store.finish_lifecycle, request["id"], succeeded=False,
                                    outcome=f"{type(exc).__name__}: {str(exc)[:300]}")
            return False

    async def process_next_lifecycle(self, actions=None):
        request = await asyncio.to_thread(self.store.claim_lifecycle, actions)
        if request is None:
            return False
        await self.apply_lifecycle(request)
        return True

    async def process_offline(self):
        request = await asyncio.to_thread(self.store.interrupted_lifecycle)
        if request is None:
            request = await asyncio.to_thread(self.store.claim_lifecycle)
        if request is None:
            return False
        await self.apply_lifecycle(request, offline=True)
        return True

    async def activate(self, target, *, restart=False):
        executor = self.executor
        if await asyncio.to_thread(self.store.runtime_activation_requested) and not restart:
            deferred = await asyncio.to_thread(self.store.claim_deferred_request, target)
            if deferred is not None:
                await self.execute(deferred)
                result = await asyncio.to_thread(self.store.get_operation, deferred["id"])
                if result["status"] != "succeeded":
                    raise HostError("Deferred deployment did not commit: " + str(result["outcome"]))
                state = await asyncio.to_thread(hd.get_deployment, executor.connect, target)
                if state["committed_operation"] != deferred["id"] or state["gate_closed"]:
                    raise HostError("Deferred deployment committed but remains gated: " + str(result["outcome"]))
                return True
        installation = await asyncio.to_thread(self.store.lifecycle_target, target)
        if not installation["installed"] and installation["deferred_operation"]:
            return False  # Intent retained until global activation.
        return await executor.verify_authoritative_version(target, restart=restart)

    async def _prepare_candidate(self, body):
        """Cooperatively handle a global disable without a second worker."""
        task = asyncio.create_task(self.backend.request("/prepare", body, timeout=1800))
        try:
            while not task.done():
                await asyncio.wait({task}, timeout=.25)
                if not await asyncio.to_thread(physical_execution_permitted, self.registry):
                    raise HostError("Physical Host stopped during preparation")
                # Disable does not wait for the backend's preparation lock.
                if await self.process_next_lifecycle(("disable",)):
                    raise HostError("Preparation interrupted by runtime disable")
            result = task.result()
            # A stop received during preparation takes effect before cutover.
            while await self.process_next_lifecycle(("disable", "stop")):
                pass
            return result
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def recover_interrupted_operation(self):
        op = await asyncio.to_thread(self.store.running_operation)
        if op is not None:
            await self.executor.recover(op)

    async def _recover_worker_state(self):
        interrupted = await asyncio.to_thread(self.store.interrupted_lifecycle)
        if interrupted is not None and interrupted["action"] == "disable":
            await self.apply_lifecycle(interrupted, interrupted=True)
            interrupted = None
        if interrupted is None:
            await self.process_next_lifecycle(("disable",))
        await self.recover_interrupted_operation()
        if interrupted is not None:
            await self.apply_lifecycle(interrupted, interrupted=True)

    async def _reconcile_physical_start(self):
        # The managed container boots passive. Re-select only authoritative
        # versions before restoring activation; never start Docker from here.
        for state in await asyncio.to_thread(hd.list_deployments, self.connect):
            if not hd.is_empty_reservation(state):
                await self.admission.close_gate(state["source_id"])
        await self._recover_worker_state()
        while await self.process_next_lifecycle(("disable", "stop")):
            pass
        if await asyncio.to_thread(self.store.runtime_activation_requested):
            try:
                await self.lifecycle.enable(self.activate)
            except Exception:
                log.exception("Host startup verification failed; use lifecycle diagnostics")

    async def run(self):
        """One worker; schedule separately from Gateway startup discovery."""
        with self.store.worker_lock():
            await asyncio.to_thread(self.store.validate)
            last_boot = None
            initialized = False
            while True:
                physical = await asyncio.to_thread(read_physical_state, self.registry)
                if physical is not None and physical["observed"] != "running":
                    if initialized:
                        await asyncio.to_thread(hd.fence_physical_transition, self.connect)
                    # No requests can implicitly start a physical container.
                    # Only known local stops permit offline intent changes.
                    if physical["observed"] == "stopped" and physical["desired_running"] is False:
                        await self.process_offline()
                    initialized = False
                    await asyncio.sleep(1)
                    continue
                boot = physical["boot_id"] if physical is not None else None
                if not initialized or boot != last_boot:
                    initialized, last_boot = True, boot
                    if physical is None:
                        await self._recover_worker_state()
                    else:
                        await self._reconcile_physical_start()
                if await self.process_next_lifecycle():
                    continue
                op = await asyncio.to_thread(self.store.claim_approved_request)
                if op is None:
                    await asyncio.sleep(1)
                else:
                    await self.execute(op)

    async def run_isolated(self):
        """An unavailable Host management plane must not take down Gateway."""
        try:
            await self.run()
        except Exception:
            log.exception("MCP Host operation worker stopped; inspect trusted operation journal")
            # Never keep Host sources admitted if their sole operation authority
            # failed. This affects no unrelated source and starts no processes.
            try:
                for state in await asyncio.to_thread(hd.list_deployments, self.connect):
                    if not hd.is_empty_reservation(state):
                        await self.admission.close_gate(state["source_id"])
            except Exception:
                log.exception("Could not close owned Host deployment gates")

