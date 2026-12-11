"""Trusted Host management producers. No process execution or remote approval.

Manager, control MCP and the local CLI share this service. Only the Gateway
worker executes approved operations. Human decision entry points must
authenticate independently before calling decide_human().
"""
import asyncio
from pathlib import PurePosixPath

from .host_backend import HostBackend, HostError
from .host_physical import physical_execution_permitted, read_physical_state

from . import host_deployments as hd, host_recipe_plan as recipes
from .host_operations import OperationStore, OperationError


def render_reserved_plan(recipe, target, version, port):
    # Fixed paths inside the versioned Host image, not Core filesystem paths.
    try:
        return recipes.render_installation_plan(
            recipe, app_dir=PurePosixPath("/data/apps") / (target + "-" + version),
            state_dir=PurePosixPath("/data/state") / target, port=port)
    except (TypeError, KeyError) as exc:
        raise OperationError("Invalid recipe field or environment substitution") from exc


def render_uninstall_plan(registry, store, target):
    state = hd.get_deployment(registry._connect, target)
    if state["committed_version"] is None:
        raise OperationError("No committed installation to uninstall")
    installed = store.get_operation(state["committed_operation"])["snapshot"]
    return {"action": "uninstall", "target": target,
            "version": state["committed_version"],
            "endpoint": hd.owned_source_config(registry._connect, target)["url"],
            "installed_recipe": installed["recipe"],
            "remove": ["installation", "Gateway registration", "tools", "grants", "port reservation"],
            "preserve": ["persistent data", "saved recipe", "operation history"]}


class HostManagement:
    def __init__(self, registry):
        self.registry = registry
        self.store = OperationStore.for_registry(registry)

    def put_recipe(self, recipe_id, recipe, *, create_only=False):
        recipes.validate_installation_id(recipe_id)
        if not isinstance(recipe, dict):
            raise OperationError("Recipe must be a JSON object")
        recipe = dict(recipe)
        # Recipe identity is independent from the target installation identity.
        recipe["id"] = recipe_id
        render_reserved_plan(recipe, recipe_id, "0"*32, 8100)
        self.store.put_recipe(recipe_id, recipe, create_only=create_only)
        return recipe

    def delete_recipe(self, recipe_id):
        self.store.delete_recipe(recipe_id)
        return {"deleted": recipe_id}

    def list_recipes(self):
        return self.store.recipes()

    def create_request(self, action, target, recipe_id=None):
        if action != "uninstall" and not physical_execution_permitted(self.registry):
            raise OperationError("No permitted physical Host start recorded; use local host start")
        return self.store.create_request(action, target, recipe_id,
                                         plan_builder=self._build_plan)

    def _build_plan(self, action, target, operation_id, recipe):
        if action == "uninstall":
            return render_uninstall_plan(self.registry, self.store, target)
        render_reserved_plan(recipe, target, operation_id, 8100)
        # Reserve the exact port and immutable app path before human review.
        # A rejected request leaves an inert, gated identity reservation.
        state = hd.reserve_source(self.registry._connect, target, recipe.get("http_path", "/mcp"))
        return render_reserved_plan(recipe, target, operation_id, state["port"])

    def decide_human(self, operation_id, digest, *, approve, actor):
        if approve is True and not physical_execution_permitted(self.registry):
            raise OperationError("No permitted physical Host start recorded; use local host start")
        return self.store.decide_request(operation_id, digest, approve=approve, actor=actor,
                                         require_plan=True)

    @staticmethod
    def _operation_view(op, state):
        # The journal's succeeded means authoritative commit, not live service
        # readiness. Current gate belongs to Registry, not the historical row.
        current = state is not None and state["committed_operation"] == op["id"]
        committed = current or op["status"] == "succeeded"
        gate = ("closed" if state["gate_closed"] else "open") if current else None
        return {**op, "deployment_committed": committed, "current_deployment": current,
                "current_deployment_gate": gate}

    def operation(self, operation_id):
        op = self.store.get_operation(operation_id, decision_state=True)
        states = {row["source_id"]: row for row in hd.list_deployments(self.registry._connect)}
        return self._operation_view(op, states.get(op["target"]))

    def operations(self, limit=100):
        operations = self.store.list_operations(limit, decision_state=True)
        states = {row["source_id"]: row for row in hd.list_deployments(self.registry._connect)}
        return [self._operation_view(op, states.get(op["target"])) for op in operations]

    def installed(self):
        deployments = {r["source_id"]: r for r in hd.list_deployments(self.registry._connect)}
        result = []
        for record in self.store.list_installations():
            state = deployments.get(record["id"])
            if state is None or not (state["committed_version"] or record["deferred_operation"]):
                continue
            source = hd.owned_source_config(self.registry._connect, record["id"]) if state else {}
            snapshot = None
            if state and state["committed_version"] is not None:
                snapshot = self.store.get_operation(state["committed_operation"])["snapshot"]
            elif record["deferred_operation"]:
                snapshot = self.store.get_operation(record["deferred_operation"])["snapshot"]
            recipe = snapshot["recipe"] if snapshot else None
            result.append({"installation": record, "deployment": state,
                           "recipe": recipe, "recipe_id": snapshot.get("recipe_id") if snapshot else None,
                           "commit": recipe["commit"] if recipe else None,
                           "endpoint": source.get("url"),
                           "source_enabled": bool(source["enabled"]) if "enabled" in source else None,
                           "source_status": source.get("status"),
                           "source_error": source.get("error"),
                           "last_discovery": source.get("catalog_checked_at")})
        return result

    def inspect_installation(self, target):
        recipes.validate_installation_id(target)
        row = next((r for r in self.installed() if r["installation"]["id"] == target), None)
        if row is None:
            raise OperationError("Unknown Host installation")
        return row

    def request_lifecycle(self, action, target=None):
        return self.store.queue_lifecycle(action, target)

    async def runtime_status(self):
        # The journal owns intent. A failed HTTP request does not prove that the
        # container is stopped. Physical intent/observation comes from Installer.
        desired, requests = await asyncio.gather(
            asyncio.to_thread(self.store.runtime_activation_requested),
            asyncio.to_thread(self.store.lifecycle_requests))
        observed = {"phase": "unavailable", "reachable": False, "processes": []}
        try:
            async with asyncio.timeout(3):
                status = await HostBackend().status()
            phase = status["runtime"].get("phase")
            if phase not in ("active", "passive", "activating", "disabling"):
                raise HostError("Invalid runtime phase")
            processes = []
            for row in status["installations"]:
                process = row.get("process")
                if not isinstance(row.get("id"), str) or not isinstance(process, dict):
                    continue
                process_status = process.get("status")
                if process_status not in ("running", "stopped", "exited", "failed", "transitioning", "unknown"):
                    process_status = "unknown"
                processes.append({"id": row["id"], "status": process_status,
                                  "pid": process.get("pid") if type(process.get("pid")) is int else None})
            observed = {"phase": phase, "reachable": True, "busy": status["busy"], "processes": processes}
        except Exception:
            pass  # Unreachable is unknown, never confirmed passive.
        physical = await asyncio.to_thread(read_physical_state, self.registry)
        return {"activation_requested": desired, "observed": observed, "requests": requests,
                "physical": physical, "physical_execution_permitted": physical is None or physical["observed"] == "running"}

    async def logs(self, target):
        await asyncio.to_thread(self.inspect_installation, target)
        result = await HostBackend().request("/logs/" + target)
        if not isinstance(result.get("logs"), str):
            raise HostError("Invalid Host log response")
        return {"logs": result["logs"][-65536:]}
