"""Single Gateway-side operation executor for approved MCP Host plans.

The authoritative success boundary is the Registry deployment marker. The
journal is a durable queue and diagnostic record, not a second catalog.
No dependency preparation is replayed during recovery.
"""
import asyncio
import logging
import time

from fastmcp import Client

from . import discovery, host_deployments as hd
from .host_backend import HostBackend, HostError

log = logging.getLogger(__name__)


class HostExecutor:
    def __init__(self, registry, store, backend=None, *, readiness=30, reconcile=15, drain=30):
        self.registry = registry
        self.store = store
        self.backend = backend or HostBackend()
        self.connect = registry._connect
        self.admission = registry.host_admission
        self.readiness = readiness
        self.reconcile = reconcile
        self.drain = drain
        # The worker owns runtime actions. Future lifecycle entry points must
        # use this same lock for final intent changes and publication.
        self.lifecycle = asyncio.Lock()

    @staticmethod
    def _identity(state):
        return {"operation_id": state["operation_id"], "generation": state["generation"],
                "version": state["candidate_version"]}

    async def _row(self, target):
        status = await self.backend.status()
        rows = [r for r in status["installations"] if r.get("id") == target]
        if len(rows) > 1:
            raise HostError("Duplicate Host installation identity")
        return status, rows[0] if rows else None

    async def _intent(self, target):
        return (await asyncio.to_thread(self.store.runtime_enabled)
                and (await asyncio.to_thread(self.store.installation, target))["enabled"] == 1)

    async def _assert_intent(self, target):
        if not await self._intent(target):
            raise HostError("Runtime or installation deactivated during deployment")

    @staticmethod
    def _running(status, row, state, version):
        return (status["runtime"].get("phase") == "active" and row is not None
                and row.get("installed") is True and row.get("enabled") is True
                and row.get("version") == version and row.get("port") == state["port"]
                and isinstance(row.get("generation"), str) and isinstance(row.get("process"), dict)
                and row["process"].get("status") == "running"
                and row["process"].get("generation") == row["generation"]
                and row["process"].get("version") == version
                and type(row["process"].get("pid")) is int and row["process"]["pid"] > 0)

    async def _probe(self, source):
        # The endpoint and transport come from Core's Registry, never Host.
        async with Client(self.registry._upstream_transport(source), timeout=5, init_timeout=5):
            pass

    async def _wait_ready(self, target, state, version):
        source = await asyncio.to_thread(hd.source_config, self.connect, target)
        async with asyncio.timeout(self.readiness):
            while True:
                await self._assert_intent(target)
                status, row = await self._row(target)
                if self._running(status, row, state, version):
                    try:
                        await self._probe(source)
                    except Exception:
                        pass  # Only bounded readiness polling, not a deployment retry.
                    else:
                        return row["generation"], row["process"].get("pid")
                await asyncio.sleep(.2)

    async def _verify(self, target, state, version, process):
        await self._assert_intent(target)
        status, row = await self._row(target)
        if (not self._running(status, row, state, version)
                or (row["generation"], row["process"].get("pid")) != process):
            raise HostError("Host process changed during verification")

    async def _catalog(self, target):
        source = await asyncio.to_thread(hd.source_config, self.connect, target)
        tools, instructions = await discovery.fetch_catalog(
            source, control=self.registry.control, upstream_transport=self.registry._upstream_transport)
        return source, tools, instructions

    async def _reconcile(self, target, state, version, process, *, restore=False):
        deadline = time.monotonic() + self.reconcile
        async with asyncio.timeout(self.reconcile):
            source, tools, instructions = await self._catalog(target)
        identity = {**self._identity(state), "version": version}
        async with self.lifecycle:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Host reconciliation deadline exceeded")
            async with asyncio.timeout(remaining):
                await self._verify(target, state, version, process)
            # Never time out the async wrapper of a running SQLite writer:
            # it could otherwise COMMIT after rollback started. The writer
            # enforces the deadline itself and we await its actual outcome.
            result = await asyncio.to_thread(
                self.registry._store_discovery, source, tools,
                upstream_instructions=instructions, deadline=deadline,
                **({"restore": identity} if restore else {"deployment": identity}))
            if not result:
                raise HostError("Stale deployment observation")

    async def _select(self, target, version):
        await self._assert_intent(target)
        await self.backend.request("/select", {"id": target, "version": version, "enabled": True})
        _, row = await self._row(target)
        if (row is None or row.get("version") != version or row.get("installed") is not True
                or row.get("enabled") is not True):
            raise HostError("Host did not select the prepared version")

    async def store_active(self):
        return await asyncio.to_thread(self.store.runtime_enabled)

    async def _retire(self, target):
        _, row = await self._row(target)
        if row is not None and row.get("installed") is True:
            await self.backend.request("/retire", {"id": target})
        async with asyncio.timeout(self.readiness):
            while True:
                _, row = await self._row(target)
                if row is None or (row.get("installed") is False
                                   and row.get("process", {}).get("status") == "stopped"):
                    return
                await asyncio.sleep(.2)

    async def _discard(self, target, version):
        if version:
            try:
                await self.backend.request("/discard", {"id": target, "version": version})
            except Exception:
                # The verified deployment is not undone by cleanup failure.
                log.warning("Host retained obsolete prepared version for %s", target)

    async def _phase(self, op, phase):
        await asyncio.to_thread(self.store.phase, op["id"], phase)

    async def _finish(self, op, committed, outcome):
        return await asyncio.to_thread(self.store.finish, op["id"], committed=committed, outcome=outcome)

    async def execute(self, op):
        """Execute a claimed request, including a previously prepared candidate."""
        # Execute the immutable snapshot from trusted storage, not a caller's
        # copy of the request. claim() checked its expected revision.
        op = await asyncio.to_thread(self.store.get, op["id"])
        if op["status"] != "running":
            raise HostError("Only a claimed operation can execute")
        target, version = op["target"], op["id"]
        try:
            if op["action"] != "uninstall":
                recipe = op["snapshot"]["recipe"]
                reserved = await asyncio.to_thread(hd.reserve, self.connect, target,
                                                    recipe.get("http_path", "/mcp"))
                if op["phase"] != "prepared":
                    await self._phase(op, "preparing")
                    status = await self.backend.status()
                    if status["busy"]:
                        raise HostError("Previous backend work is still in progress")
                    if not await self.store_active():
                        raise HostError("Host runtime is passive or disabling")
                    result = await self.backend.request("/prepare", {
                        "recipe": recipe, "port": reserved["port"], "version": version}, timeout=1800)
                    if result != {"id": target, "port": reserved["port"], "version": version}:
                        raise HostError("Host preparation returned a mismatched identity")
                    await self._phase(op, "prepared")
                if not await self.store_active():
                    raise HostError("Host runtime was disabled during preparation")
                if not await self._intent(target):
                    await asyncio.to_thread(self.store.defer, op["id"])
                    return
            else:
                reserved = await asyncio.to_thread(hd.get, self.connect, target)
            previous = reserved["committed_version"]
            # Persist the Registry intent before the process can be changed.
            state = await self.admission.begin(target, op["id"], version)
            await self._phase(op, "draining")
            await self.admission.drain(target, timeout=self.drain)
            if op["action"] == "uninstall":
                await self._phase(op, "retiring")
                await self._retire(target)
                await asyncio.to_thread(hd.commit_removal, self.connect, target, self._identity(state))
                await self._finish(op, True, "Uninstalled; persistent data and contracts retained")
                await self._discard(target, previous)
                return
            await self._phase(op, "switching")
            async with asyncio.timeout(self.readiness):
                await self._select(target, version)
                process = await self._wait_ready(target, state, version)
            await self._phase(op, "reconciling")
            await self._reconcile(target, state, version, process)
            # This is after the authoritative SQLite COMMIT, not a journal commit.
            await self._phase(op, "verifying_committed")
            async with self.lifecycle:
                await self._verify(target, state, version, process)
                await asyncio.to_thread(hd.open_committed, self.connect, target, self._identity(state))
            await self._finish(op, True, "Deployment committed and verified")
            if previous != version:
                await self._discard(target, previous)
        except Exception as exc:
            await self.recover(op, reason=f"{type(exc).__name__}: {str(exc)[:300]}")

    async def _restore(self, target, state):
        """Restore the authoritative version, without dependency work."""
        version = state["committed_version"]
        if version is None:
            await self._retire(target)
            if state["operation_id"] != state["committed_operation"]:
                await asyncio.to_thread(hd.abandon_empty, self.connect, target,
                                        state["generation"], state["operation_id"])
            return True

        # Do not start a physically stopped or intentionally passive runtime.
        async with asyncio.timeout(self.readiness):
            status, row = await self._row(target)
            pending = state["operation_id"]
            if pending is not None and pending != state["committed_operation"]:
                operation = await asyncio.to_thread(self.store.get, pending)
                recipe = operation["snapshot"]["recipe"] or {}
                if recipe.get("migration_warning") and operation["phase"] != "draining":
                    # Candidate may have modified persistent state irreversibly.
                    # Stop it, preserve trusted activation intent and block.
                    if row is not None and row.get("installed") and row.get("enabled"):
                        await self.backend.request("/lifecycle", {"id": target, "action": "stop"})
                    raise HostError("Known incompatible state migration; automatic rollback prohibited. "
                                    "Inspect persistent data before a reviewed recovery")
            active = await self.store_active()
            individual = (await asyncio.to_thread(self.store.installation, target))["enabled"] == 1
            if not active and status["runtime"].get("enabled") is True:
                await self.backend.request("/runtime", {"enabled": False})
            # Explicit intent prevents a retired/disabled record from starting
            # unexpectedly. Global disable never overwrites individual intent.
            await self.backend.request("/select", {"id": target, "version": version,
                                                   "enabled": individual})
            if not active or not individual or not status["runtime"].get("enabled"):
                # Verification awaits an explicit lifecycle activation; gate stays closed.
                return False
            process = await self._wait_ready(target, state, version)
        await self._reconcile(target, state, version, process, restore=True)
        return True

    async def recover(self, op, *, reason="Interrupted operation"):
        target = op["target"]
        deployments = await asyncio.to_thread(hd.all_deployments, self.connect)
        state = next((r for r in deployments if r["source_id"] == target), None)
        committed = state is not None and state["committed_operation"] == op["id"]
        if state is None or (state["operation_id"] != op["id"] and not committed):
            # Preparation may have left an isolated app directory. Never replay it.
            await self._finish(op, False, reason + "; no uncommitted cutover to recover")
            return
        try:
            state = await self.admission.close(target)
            await self.admission.drain(target, timeout=self.drain)
            verified = await self._restore(target, state)
            if not verified:
                outcome = "; authoritative version selected; verification awaits activation; source gated"
            elif committed:
                outcome = "; committed deployment recovered and verified"
            else:
                outcome = "; previous deployment restored and verified"
            await self._finish(op, committed, reason + outcome)
            if verified and not committed:
                await self._discard(target, op["id"])
        except Exception as exc:
            # The Registry gate stays closed. Other sources must keep working.
            await self._finish(op, committed, reason + "; recovery failed; source gated: "
                               + type(exc).__name__ + ": " + str(exc)[:300])

    async def verify_committed(self, target):
        """Explicit activation/recovery path, without replay or new approval.

        Caller coordinates the trusted lifecycle intent and uses the same worker.
        The source remains blocked if readiness or reconciliation fails.
        """
        state = await self.admission.close(target)
        await self.admission.drain(target, timeout=self.drain)
        return await self._restore(target, state)

    async def recover_running(self):
        op = await asyncio.to_thread(self.store.running)
        if op is not None:
            await self.recover(op)

    async def run(self):
        """One worker; schedule separately from Gateway startup discovery."""
        with self.store.worker_lock():
            await asyncio.to_thread(self.store.validate)
            await self.recover_running()
            while True:
                op = await asyncio.to_thread(self.store.claim)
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
                for state in await asyncio.to_thread(hd.all_deployments, self.connect):
                    await self.admission.close(state["source_id"])
            except Exception:
                log.exception("Could not close owned Host deployment gates")

