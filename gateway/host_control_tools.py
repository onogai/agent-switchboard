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
        """List trusted installation records and Registry deployment state."""
        return {"installations": await asyncio.to_thread(service.installed)}

    async def host_operations(limit: int = 20) -> dict:
        """List recent operation requests and outcomes; includes exact reviewed snapshots."""
        return {"operations": await asyncio.to_thread(service.operations, limit)}

    async def host_operation(operation_id: str) -> dict:
        """Inspect the immutable plan, digest, and current operation status."""
        return await asyncio.to_thread(service.operation, operation_id)

    async def host_request(action: str, target: str, recipe_id: str | None = None) -> dict:
        """Prepare an install/update/uninstall request for independent human approval.
        A returned pending request does not execute until a human authorizes it.
        """
        return await asyncio.to_thread(service.create_request, action, target, recipe_id)

    for fn in (host_recipes, host_installed, host_operations, host_operation):
        server.tool(fn, annotations=ToolAnnotations(read_only_hint=True,
                    destructive_hint=False, open_world_hint=False))
    for fn in (host_recipe_put, host_recipe_delete, host_request):
        server.tool(fn, annotations=ToolAnnotations(read_only_hint=False,
                    destructive_hint=fn is host_recipe_delete, open_world_hint=False))
