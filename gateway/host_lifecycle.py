"""Lifecycle requests executed only by the existing Gateway worker.

No second executor, provider polling loop, Docker access or approval path.
Global disable may be handled cooperatively while dependency preparation is
in progress; all other transitions use the same serialized worker.
"""
import asyncio

from . import host_deployments as hd
from .host_backend import HostError


class HostLifecycle:
    def __init__(self, executor):
        self.executor = executor
        self.store = executor.store
        self.backend = executor.backend
        self.admission = executor.admission

    async def _deployments(self):
        return await asyncio.to_thread(hd.list_deployments, self.executor.connect)

    async def _close_and_drain(self, targets):
        for target in targets:
            await self.admission.close_gate(target)
        results = await asyncio.gather(*(self.admission.drain_calls(
            target, timeout=self.executor.drain_timeout) for target in targets), return_exceptions=True)
        return [target for target, result in zip(targets, results) if isinstance(result, BaseException)]

    async def _wait_runtime(self, phase):
        async with asyncio.timeout(self.executor.readiness):
            while True:
                status = await self.backend.status()
                if status["runtime"].get("phase") == phase and not status["busy"]:
                    return
                await asyncio.sleep(.2)

    async def _disable(self):
        targets = [row["source_id"] for row in await self._deployments()
                   if not hd.is_empty_reservation(row)]
        failures = await self._close_and_drain(targets)
        await asyncio.to_thread(self.store.set_runtime_intent, False)
        await self.backend.request("/runtime", {"enabled": False})
        await self._wait_runtime("passive")
        if failures:
            raise HostError("Runtime stopped but calls did not drain: " + ", ".join(failures))
        return "Runtime passive; individual activation intent retained"

    async def enable(self, activate):
        executor = self.executor
        states = await self._deployments()
        status = await self.backend.status()
        already_active = (await asyncio.to_thread(self.store.runtime_activation_requested)
                          and status["runtime"].get("phase") == "active")
        failures = []
        if not already_active:
            # First select only authoritative versions while passive. Do not
            # cancel approved operations merely to reconcile an enable request.
            targets = [row["source_id"] for row in states
                       if not hd.is_empty_reservation(row)]
            if await self._close_and_drain(targets):
                raise HostError("Cannot enable before hosted calls have drained")
            if status["runtime"].get("phase") != "passive" or status["busy"]:
                await self.backend.request("/runtime", {"enabled": False})
                await self._wait_runtime("passive")
            for state in states:
                if state["committed_version"] is None and state["operation_id"] is None:
                    continue
                target = state["source_id"]
                try:
                    await executor.restore_authoritative_version(target, state)
                except Exception:
                    # Isolate a failed selection (e.g. known migration) before
                    # global enable can launch any process.
                    _, row = await executor.runtime_installation(target)
                    if row is not None and row.get("installed") and row.get("enabled"):
                        await self.backend.request("/lifecycle", {"id": target, "action": "stop"})
                        _, row = await executor.runtime_installation(target)
                        if row is None or row.get("enabled") is not False:
                            raise HostError("Cannot safely isolate " + target)
                    failures.append(target)
            if await asyncio.to_thread(self.store.disable_pending):
                raise HostError("Enable superseded by queued disable")
            await asyncio.to_thread(self.store.set_runtime_intent, True)
            await self.backend.request("/runtime", {"enabled": True})
            await self._wait_runtime("active")
        # Verify each eligible installation independently. One failed probe
        # leaves that source gated, not other hosted or native MCPs.
        for installation in await asyncio.to_thread(self.store.list_installations):
            if not (installation["installed"] or installation["deferred_operation"]) or not installation["enabled"]:
                continue
            target = installation["id"]
            if target in failures:
                continue
            if await asyncio.to_thread(self.store.disable_pending):
                raise HostError("Enable superseded by queued disable")
            state = await asyncio.to_thread(hd.get_deployment, executor.connect, target)
            if already_active and not state["gate_closed"]:
                continue
            try:
                if not await activate(target):
                    failures.append(target)
            except Exception:
                failures.append(target)
        if failures:
            raise HostError("Runtime active; sources remain gated: " + ", ".join(failures))
        return "Runtime active; eligible installations verified"

    async def _stop(self, target):
        failures = await self._close_and_drain([target])
        await asyncio.to_thread(self.store.set_installation_enabled, target, False)
        installation = await asyncio.to_thread(self.store.lifecycle_target, target)
        if not installation["installed"] and installation["deferred_operation"]:
            if failures:
                raise HostError("Deferred candidate disabled but calls did not drain")
            return "Deferred candidate activation disabled; no committed process"
        await self.backend.request("/lifecycle", {"id": target, "action": "stop"})
        async with asyncio.timeout(self.executor.readiness):
            while True:
                _, row = await self.executor.runtime_installation(target)
                if (row is not None and row.get("enabled") is False
                        and row.get("process", {}).get("status") in ("stopped", "exited", "failed")):
                    break
                await asyncio.sleep(.2)
        if failures:
            raise HostError("Installation stopped but calls did not drain")
        return "Installation stopped; data and contracts retained"

    async def apply(self, request, activate, *, interrupted=False):
        action, target = request["action"], request["target"]
        if action == "disable":
            return await self._disable()
        if action == "enable":
            return await self.enable(activate)
        if action == "stop":
            return await self._stop(target)
        installation = await asyncio.to_thread(self.store.lifecycle_target, target)
        if not (installation["installed"] or (action == "start" and installation["deferred_operation"])):
            raise HostError("Installation was removed before lifecycle execution")
        if action == "restart" and (not installation["enabled"]
                                    or not await asyncio.to_thread(self.store.runtime_activation_requested)):
            raise HostError("Restart requires active installation intent")
        if action == "start":
            await asyncio.to_thread(self.store.set_installation_enabled, target, True)
        verified = await activate(target, restart=action == "restart" and not interrupted)
        if interrupted and action == "restart":
            raise HostError("Restart interrupted; authoritative version reconciled without repeating restart")
        return "Installation verified" if verified else "Activation intent saved; verification awaits runtime activation"

    async def apply_offline(self, request):
        """Persist logical intent while a trusted local stop is confirmed."""
        action, target = request["action"], request["target"]
        if action in ("enable", "disable"):
            await asyncio.to_thread(self.store.set_runtime_intent, action == "enable")
        elif action in ("start", "stop"):
            installation = await asyncio.to_thread(self.store.lifecycle_target, target)
            if not (installation["installed"] or installation["deferred_operation"]):
                raise HostError("No committed installation or eligible deferred candidate")
            await asyncio.to_thread(self.store.set_installation_enabled, target, action == "start")
        else:
            raise HostError("Cannot restart a physically stopped installation")
        return "Activation intent saved; container remains stopped"
