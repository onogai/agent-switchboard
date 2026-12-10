"""Ordinary opt-in Control MCP tools for trusted Host request production.

There is deliberately no human approval tool. Every tool is registered
through the existing Registry contract-review/grant machinery.
"""
import asyncio
from mcp.types import ToolAnnotations
from .host_management import HostManagement


def register_host_tools(server, registry):
    service = HostManagement(registry)

    async def host_recipes() -> dict:
        """List saved MCP Host recipes (credential-free public code only)."""
        return {"recipes": await asyncio.to_thread(service.list_recipes)}

    async def host_recipe_put(recipe_id: str, recipe: dict) -> dict:
        """Create or replace a validated recipe; does not execute or approve code."""
        return await asyncio.to_thread(service.put_recipe, recipe_id, recipe)

    async def host_recipe_delete(recipe_id: str) -> dict:
        """Delete a recipe without modifying installations or existing requests."""
        return await asyncio.to_thread(service.delete_recipe, recipe_id)

    async def host_installed() -> dict:
        """List committed installations, deferred candidates and separate Registry policy/gate state."""
        return {"installations": await asyncio.to_thread(service.installed)}

    async def host_operations(limit: int = 20) -> dict:
        """List recent operation requests and outcomes; includes exact reviewed snapshots."""
        return {"operations": await asyncio.to_thread(service.operations, limit)}

    async def host_operation(operation_id: str) -> dict:
        """Inspect the immutable plan and digest, commit outcome, and current Registry deployment gate (not live MCP readiness)."""
        return await asyncio.to_thread(service.operation, operation_id)

    async def host_request(action: str, target: str, recipe_id: str | None = None) -> dict:
        """Prepare an install/update/uninstall request for independent human approval.
        A returned pending request does not execute until a human authorizes it.
        """
        return await asyncio.to_thread(service.create_request, action, target, recipe_id)

    async def host_runtime_status() -> dict:
        """Read logical activation intent, last physical observation and current backend reachability/process status separately."""
        return await service.runtime_status()

    async def host_inspect_installation(target: str) -> dict:
        """Inspect committed version, deferred candidate, Git commit, source policy, deployment gate and last catalog discovery."""
        return await asyncio.to_thread(service.inspect_installation, target)

    async def host_logs(target: str) -> dict:
        """Read bounded plain-text logs of an owned MCP Host installation."""
        return await service.logs(target)

    async def host_lifecycle(action: str, target: str | None = None) -> dict:
        """Queue enable/disable (global) or start/stop/restart (targeted) runtime action.
        Never starts or stops the Docker container. Returns a durable request, not completion.
        """
        return await asyncio.to_thread(service.request_lifecycle, action, target)

    for fn in (host_recipes, host_installed, host_operations, host_operation,
               host_runtime_status, host_inspect_installation, host_logs):
        server.tool(fn, annotations=ToolAnnotations(read_only_hint=True,
                    destructive_hint=False, open_world_hint=False))
    for fn in (host_recipe_put, host_recipe_delete, host_request, host_lifecycle):
        server.tool(fn, annotations=ToolAnnotations(read_only_hint=False,
                    destructive_hint=fn in (host_recipe_delete, host_lifecycle), open_world_hint=False))
