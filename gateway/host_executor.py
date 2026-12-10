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
from .host_management import render_reserved_plan, render_uninstall_plan
from .host_lifecycle import HostLifecycle
from .host_physical import physical_execution_permitted, read_physical_state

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
        self.drain_timeout = drain
        # The worker owns runtime actions. Future lifecycle entry points must
        # use this same lock for final intent changes and publication.
        self.lifecycle_lock = asyncio.Lock()
        self.lifecycle = HostLifecycle(self)

    @staticmethod
    def _deployment_identity(state):
        return {"operation_id": state["operation_id"], "generation": state["generation"],
                "version": state["candidate_version"]}

    async def _runtime_installation(self, target):
        status = await self.backend.status()
        rows = [r for r in status["installations"] if r.get("id") == target]
        if len(rows) > 1:
            raise HostError("Duplicate Host installation identity")
        return status, rows[0] if rows else None

    async def _activation_requested(self, target):
        return (await asyncio.to_thread(physical_execution_permitted, self.registry)
                and await asyncio.to_thread(self.store.runtime_activation_requested)
                and (await asyncio.to_thread(self.store.installation_record, target))["enabled"] == 1)

    async def _require_activation_requested(self, target):
        if not await self._activation_requested(target):
            raise HostError("Runtime or installation deactivated during deployment")

    @staticmethod
    def _is_expected_process_running(status, row, state, version):
        return (status["runtime"].get("phase") == "active" and row is not None
                and row.get("installed") is True and row.get("enabled") is True
                and row.get("version") == version and row.get("port") == state["port"]
                and isinstance(row.get("generation"), str) and isinstance(row.get("process"), dict)
                and row["process"].get("status") == "running"
                and row["process"].get("generation") == row["generation"]
                and row["process"].get("version") == version
                and type(row["process"].get("pid")) is int and row["process"]["pid"] > 0)

    async def _probe_mcp(self, source):
        # The endpoint and transport come from Core's Registry, never Host.
        async with Client(self.registry._upstream_transport(source), timeout=5, init_timeout=5):
            pass

    async def _wait_ready(self, target, state, version):
        source = await asyncio.to_thread(hd.owned_source_config, self.connect, target)
        async with asyncio.timeout(self.readiness):
            while True:
                await self._require_activation_requested(target)
                status, row = await self._runtime_installation(target)
                if self._is_expected_process_running(status, row, state, version):
                    try:
                        await self._probe_mcp(source)
                    except Exception:
                        pass  # Only bounded readiness polling, not a deployment retry.
                    else:
                        return row["generation"], row["process"].get("pid")
                await asyncio.sleep(.2)

    async def _verify_process_identity(self, target, state, version, process):
        await self._require_activation_requested(target)
        status, row = await self._runtime_installation(target)
        await self._require_activation_requested(target)
        if (not self._is_expected_process_running(status, row, state, version)
                or (row["generation"], row["process"].get("pid")) != process):
            raise HostError("Host process changed during verification")

    async def _fetch_catalog(self, target):
        source = await asyncio.to_thread(hd.owned_source_config, self.connect, target)
        tools, instructions = await discovery.fetch_catalog(
            source, control=self.registry.control, upstream_transport=self.registry._upstream_transport)
        return source, tools, instructions

    async def _reconcile_catalog(self, target, state, version, process, *, restore=False):
        deadline = time.monotonic() + self.reconcile
        async with asyncio.timeout(self.reconcile):
            source, tools, instructions = await self._fetch_catalog(target)
        identity = {**self._deployment_identity(state), "version": version}
        async with self.lifecycle_lock:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Host reconciliation deadline exceeded")
            async with asyncio.timeout(remaining):
                await self._verify_process_identity(target, state, version, process)
            # Never time out the async wrapper of a running SQLite writer:
            # it could otherwise COMMIT after rollback started. The writer
            # enforces the deadline itself and we await its actual outcome.
            result = await asyncio.to_thread(
                self.registry._store_discovery, source, tools,
                upstream_instructions=instructions, deadline=deadline,
                **({"restore": identity} if restore else {"deployment": identity}))
            if not result:
                raise HostError("Stale deployment observation")

    async def _select_candidate(self, target, version):
        await self._require_activation_requested(target)
        await self.backend.request("/select", {"id": target, "version": version, "enabled": True})
        _, row = await self._runtime_installation(target)
        if (row is None or row.get("version") != version or row.get("installed") is not True
                or row.get("enabled") is not True):
            raise HostError("Host did not select the prepared version")

    async def _runtime_activation_requested(self):
        return await asyncio.to_thread(self.store.runtime_activation_requested)

    async def _retire_installation(self, target):
        _, row = await self._runtime_installation(target)
        if row is not None and row.get("installed") is True:
            await self.backend.request("/retire", {"id": target})
        async with asyncio.timeout(self.readiness):
            while True:
                _, row = await self._runtime_installation(target)
                if row is None or (row.get("installed") is False
                                   and row.get("process", {}).get("status") in ("stopped", "exited", "failed")):
                    return
                await asyncio.sleep(.2)

    async def _discard_version(self, target, version):
        if version:
            try:
                await self.backend.request("/discard", {"id": target, "version": version})
            except Exception:
                # The verified deployment is not undone by cleanup failure.
                log.warning("Host retained obsolete prepared version for %s", target)

    async def _set_phase(self, op, phase):
        await asyncio.to_thread(self.store.set_operation_phase, op["id"], phase)

    async def _record_outcome(self, op, committed, outcome):
        return await asyncio.to_thread(self.store.record_outcome, op["id"], committed=committed, outcome=outcome)

    async def _prepare_candidate(self, body):
        """Cooperatively handle a global disable without a second worker."""
        task = asyncio.create_task(self.backend.request("/prepare", body, timeout=1800))
        try:
            while not task.done():
                await asyncio.wait({task}, timeout=.25)
                if not await asyncio.to_thread(physical_execution_permitted, self.registry):
                    raise HostError("Physical Host stopped during preparation")
                # Disable does not wait for the backend's preparation lock.
                if await self.lifecycle.process_next(("disable",)):
                    raise HostError("Preparation interrupted by runtime disable")
            result = task.result()
            # A stop received during preparation takes effect before cutover.
            while await self.lifecycle.process_next(("disable", "stop")):
                pass
            return result
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def execute(self, op):
        """Execute a claimed request, including a previously prepared candidate."""
        # Execute the immutable snapshot from trusted storage, not a caller's
        # copy of the request. claim_approved_request() checked its expected revision.
        op = await asyncio.to_thread(self.store.get_operation, op["id"])
        if op["status"] != "running":
            raise HostError("Only a claimed operation can execute")
        target, version = op["target"], op["id"]
        try:
            physical_start = await asyncio.to_thread(read_physical_state, self.registry)
            if not await asyncio.to_thread(physical_execution_permitted, self.registry):
                raise HostError("Physical Host unavailable")
            # A retained Installer observation permits an attempt, not proof
            # of backend reachability. Probe before mutating deployment state.
            await self.backend.status()
            if op["action"] != "uninstall":
                recipe = op["snapshot"]["recipe"]
                reserved = await asyncio.to_thread(hd.reserve_source, self.connect, target,
                                                    recipe.get("http_path", "/mcp"))
                if op["snapshot"].get("plan") != render_reserved_plan(
                        recipe, target, version, reserved["port"]):
                    raise HostError("Approved recipe plan no longer matches pinned execution semantics")
                if op["phase"] != "prepared":
                    await self._set_phase(op, "preparing")
                    status = await self.backend.status()
                    if status["busy"]:
                        raise HostError("Previous backend work is still in progress")
                    if not await self._runtime_activation_requested():
                        raise HostError("Host runtime is passive or disabling")
                    result = await self._prepare_candidate({
                        "recipe": recipe, "port": reserved["port"], "version": version})
                    if result != {"id": target, "port": reserved["port"], "version": version}:
                        raise HostError("Host preparation returned a mismatched identity")
                    await self._set_phase(op, "prepared")
                if not await self._runtime_activation_requested():
                    raise HostError("Host runtime was disabled during preparation")
                if not await self._activation_requested(target):
                    await asyncio.to_thread(self.store.defer_prepared_request, op["id"])
                    return
            else:
                reserved = await asyncio.to_thread(hd.get_deployment, self.connect, target)
                if op["snapshot"].get("plan") != await asyncio.to_thread(
                        render_uninstall_plan, self.registry, self.store, target):
                    raise HostError("Approved uninstall plan no longer matches committed installation")
            previous = reserved["committed_version"]
            # A request prepared on an old physical boot must not cut over on
            # a different boot. A fence after this check invalidates publication.
            if (await asyncio.to_thread(read_physical_state, self.registry)) != physical_start or not await asyncio.to_thread(physical_execution_permitted, self.registry):
                raise HostError("Physical Host observation changed during operation")
            # Persist the Registry intent before the process can be changed.
            state = await self.admission.begin_cutover(target, op["id"], version)
            if (await asyncio.to_thread(read_physical_state, self.registry)) != physical_start:
                raise HostError("Physical Host observation changed before cutover")
            await self._set_phase(op, "draining")
            await self.admission.drain_calls(target, timeout=self.drain_timeout)
            if op["action"] == "uninstall":
                if not await asyncio.to_thread(physical_execution_permitted, self.registry):
                    raise HostError("Physical Host transition before retirement")
                await self._set_phase(op, "retiring")
                await self._retire_installation(target)
                await asyncio.to_thread(hd.commit_uninstall, self.connect, target, self._deployment_identity(state))
                await self._record_outcome(op, True, "Uninstalled; persistent data and contracts retained")
                await self._discard_version(target, previous)
                return
            await self._set_phase(op, "switching")
            async with asyncio.timeout(self.readiness):
                await self._select_candidate(target, version)
                process = await self._wait_ready(target, state, version)
            await self._set_phase(op, "reconciling")
            await self._reconcile_catalog(target, state, version, process)
            # This is after the authoritative SQLite COMMIT, not a journal commit.
            await self._set_phase(op, "verifying_committed")
            async with self.lifecycle_lock:
                await self._verify_process_identity(target, state, version, process)
                await asyncio.to_thread(hd.open_committed_gate, self.connect, target, self._deployment_identity(state))
            await self._record_outcome(op, True, "Deployment committed and verified")
            if previous != version:
                await self._discard_version(target, previous)
        except Exception as exc:
            await self.recover(op, reason=f"{type(exc).__name__}: {str(exc)[:300]}")

    async def _restore_authoritative_version(self, target, state, *, restart=False):
        """Restore the authoritative version, without dependency work."""
        version = state["committed_version"]
        if not await asyncio.to_thread(physical_execution_permitted, self.registry):
            return False  # Do not start a physically unavailable container.
        if version is None:
            await self._retire_installation(target)
            if state["operation_id"] != state["committed_operation"]:
                await asyncio.to_thread(hd.abandon_uncommitted_install, self.connect, target,
                                        state["generation"], state["operation_id"])
            return True

        # Do not start a physically stopped or intentionally passive runtime.
        async with asyncio.timeout(self.readiness):
            status, row = await self._runtime_installation(target)
            pending = state["operation_id"]
            if pending is not None and pending != state["committed_operation"]:
                operation = await asyncio.to_thread(self.store.get_operation, pending)
                recipe = operation["snapshot"]["recipe"] or {}
                if recipe.get("migration_warning") and operation["phase"] != "draining":
                    # Candidate may have modified persistent state irreversibly.
                    # Stop it, preserve trusted activation intent and block.
                    if row is not None and row.get("installed") and row.get("enabled"):
                        await self.backend.request("/lifecycle", {"id": target, "action": "stop"})
                    raise HostError("Known incompatible state migration; automatic rollback prohibited. "
                                    "Inspect persistent data before a reviewed recovery")
            active = await self._runtime_activation_requested()
            individual = (await asyncio.to_thread(self.store.installation_record, target))["enabled"] == 1
            if not active and status["runtime"].get("enabled") is True:
                await self.backend.request("/runtime", {"enabled": False})
            # Explicit intent prevents a retired/disabled record from starting
            # unexpectedly. Global disable never overwrites individual intent.
            await self.backend.request("/select", {"id": target, "version": version,
                                                   "enabled": individual})
            if not active or not individual or not status["runtime"].get("enabled"):
                # Verification awaits an explicit lifecycle activation; gate stays closed.
                return False
            if restart:
                await self.backend.request("/lifecycle", {"id": target, "action": "restart"})
            process = await self._wait_ready(target, state, version)
        await self._reconcile_catalog(target, state, version, process, restore=True)
        return True

    async def recover(self, op, *, reason="Interrupted operation"):
        target = op["target"]
        deployments = await asyncio.to_thread(hd.list_deployments, self.connect)
        state = next((r for r in deployments if r["source_id"] == target), None)
        committed = state is not None and state["committed_operation"] == op["id"]
        if state is None or (state["operation_id"] != op["id"] and not committed):
            # Never replay preparation. Discard a complete unused candidate
            # only if the backend confirms no work is still in progress.
            if op["action"] != "uninstall":
                try:
                    if not (await self.backend.status())["busy"]:
                        await self._discard_version(target, op["id"])
                except Exception:
                    log.warning("Host preparation cleanup unavailable for %s", target)
            await self._record_outcome(op, False, reason + "; no uncommitted cutover to recover")
            return
        try:
            state = await self.admission.close_gate(target)
            await self.admission.drain_calls(target, timeout=self.drain_timeout)
            verified = await self._restore_authoritative_version(target, state)
            if not verified:
                outcome = "; verification incomplete; source gated"
            elif committed:
                outcome = "; committed deployment recovered and verified"
            else:
                outcome = "; previous deployment restored and verified"
            await self._record_outcome(op, committed, reason + outcome)
            if verified and not committed:
                await self._discard_version(target, op["id"])
        except Exception as exc:
            # The Registry gate stays closed. Other sources must keep working.
            await self._record_outcome(op, committed, reason + "; recovery failed; source gated: "
                               + type(exc).__name__ + ": " + str(exc)[:300])

    async def verify_authoritative_version(self, target):
        """Explicit activation/recovery path, without replay or new approval.

        Caller coordinates the trusted lifecycle intent and uses the same worker.
        The source remains blocked if readiness or reconciliation fails.
        """
        state = await self.admission.close_gate(target)
        await self.admission.drain_calls(target, timeout=self.drain_timeout)
        return await self._restore_authoritative_version(target, state)

    async def recover_interrupted_operation(self):
        op = await asyncio.to_thread(self.store.running_operation)
        if op is not None:
            await self.recover(op)

    async def _recover_worker_state(self):
        interrupted = await asyncio.to_thread(self.store.interrupted_lifecycle)
        if interrupted is not None and interrupted["action"] == "disable":
            await self.lifecycle.apply(interrupted, interrupted=True)
            interrupted = None
        if interrupted is None:
            await self.lifecycle.process_next(("disable",))
        await self.recover_interrupted_operation()
        if interrupted is not None:
            await self.lifecycle.apply(interrupted, interrupted=True)

    async def _reconcile_physical_start(self):
        # The managed container boots passive. Re-select only authoritative
        # versions before restoring activation; never start Docker from here.
        for state in await asyncio.to_thread(hd.list_deployments, self.connect):
            await self.admission.close_gate(state["source_id"])
        await self._recover_worker_state()
        while await self.lifecycle.process_next(("disable", "stop")):
            pass
        if await self._runtime_activation_requested():
            try:
                await self.lifecycle._enable()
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
                        await self.lifecycle.process_offline()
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
                if await self.lifecycle.process_next():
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
                    await self.admission.close_gate(state["source_id"])
            except Exception:
                log.exception("Could not close owned Host deployment gates")

