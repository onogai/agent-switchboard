"""Trusted Host management producers. No process execution or remote approval.

Manager, control MCP and the local CLI share this service. Only the Gateway
worker executes approved operations. Human decision entry points must
authenticate independently before calling decide_human().
"""
from pathlib import PurePosixPath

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
            "preserve": ["persistent data", "source identity", "contracts", "grants",
                         "activation intent"]}


class HostManagement:
    def __init__(self, registry):
        self.registry = registry
        self.store = OperationStore.for_registry(registry)

    def put_recipe(self, recipe_id, recipe):
        recipes.validate_installation_id(recipe_id)
        if not isinstance(recipe, dict):
            raise OperationError("Recipe must be a JSON object")
        recipe = dict(recipe)
        # Recipe identity is independent from the target installation identity.
        recipe["id"] = recipe_id
        render_reserved_plan(recipe, recipe_id, "0"*32, 8100)
        self.store.put_recipe(recipe_id, recipe)
        return recipe

    def delete_recipe(self, recipe_id):
        self.store.delete_recipe(recipe_id)
        return {"deleted": recipe_id}

    def list_recipes(self):
        return self.store.recipes()

    def create_request(self, action, target, recipe_id=None):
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
        return self.store.decide_request(operation_id, digest, approve=approve, actor=actor,
                                         require_plan=True)

    def operation(self, operation_id):
        return self.store.get_operation(operation_id)

    def operations(self, limit=100):
        return self.store.list_operations(limit)

    def installed(self):
        deployments = {r["source_id"]: r for r in hd.list_deployments(self.registry._connect)}
        return [{"installation": r, "deployment": deployments.get(r["id"])}
                for r in self.store.list_installations() if r["installed"] or
                (r["id"] in deployments and deployments[r["id"]]["committed_operation"] is not None)]
