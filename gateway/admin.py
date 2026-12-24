"""Gateway module handlers for the shared Infrastructure Admin shell."""

from __future__ import annotations

import asyncio
import sqlite3
from infrastructure_admin.http import body as _body, csrf as _csrf, response as _response

from .registry import RegistryConflict, RegistryError


async def _mutation(request, action):
    try:
        body = await _body(request)
        result = await asyncio.to_thread(action, body)
        return _response(result)
    except RegistryConflict as exc:
        return _response({"error": str(exc)}, 409)
    except (RegistryError, ValueError, sqlite3.IntegrityError) as exc:
        return _response({"error": str(exc)}, 400)


async def oauth_settings(request):
    return _response(await asyncio.to_thread(request.app.state.registry.oauth_settings))


async def set_oauth(request):
    return await _mutation(request, lambda data: request.app.state.registry.set_oauth(
        data, actor=request.session["session_id"]))


async def gateway_settings(request):
    return _response(await asyncio.to_thread(request.app.state.registry.gateway_settings))


async def set_gateway_settings(request):
    return await _mutation(request, lambda data: request.app.state.registry.set_gateway_settings(
        data, actor=request.session["session_id"]))


async def profiles(request):
    return _response({"profiles": await asyncio.to_thread(request.app.state.registry.profiles)})


async def profile_create(request):
    registry = request.app.state.registry
    return await _mutation(request, lambda data: registry.create_profile(
        data.get("id"), data.get("label"), actor=request.session["session_id"]))


async def profile_set(request):
    registry = request.app.state.registry
    return await _mutation(request, lambda data: registry.set_profile(
        request.path_params["profile_id"], label=data.get("label"),
        enabled=data.get("enabled"), public_oauth_enabled=data.get("public_oauth_enabled"),
        private_token_enabled=data.get("private_token_enabled"), actor=request.session["session_id"]))


async def profile_delete(request):
    registry = request.app.state.registry
    return await _mutation(request, lambda _: registry.delete_profile(
        request.path_params["profile_id"], actor=request.session["session_id"]))


async def sources(request):
    return _response({"sources": await asyncio.to_thread(request.app.state.registry.sources,
                                                         include_catalog_sizes=True)})


async def source_set(request):
    registry = request.app.state.registry
    return await _mutation(request, lambda data: registry.set_source(
        request.path_params["source_id"], enabled=data.get("enabled"),
        url=data.get("url"), auth_type=data.get("auth_type"),
        bearer_token=data.get("bearer_token"), label=data.get("label"),
        discovery_mode=data.get("discovery_mode"),
        **{key: data[key] for key in ("instructions_override", "capability_description", "kind", "http_get_tools", "trusted") if key in data},
        actor=request.session["session_id"]))


async def source_delete(request):
    registry = request.app.state.registry
    return await _mutation(request, lambda data: registry.delete_source(
        request.path_params["source_id"],
        expected_revision=data.get("expected_revision"),
        confirm=data.get("confirm", False),
        actor=request.session["session_id"]))


async def source_test(request):
    registry = request.app.state.registry
    try:
        # CSRF and Origin validation must run BEFORE any remote MCP request.
        await _body(request)
        return _response(await registry.test_connection(request.path_params["source_id"]))
    except (RegistryError, ValueError) as exc:
        return _response({"error": str(exc)}, 400)


async def source_refresh(request):
    registry = request.app.state.registry
    source_id = request.path_params["source_id"]
    try:
        # Same authenticated mutation contract as all other Manager POST routes.
        await _body(request)
        existing = next((s for s in await asyncio.to_thread(registry.sources) if s["id"] == source_id), None)
        if existing is None or not existing["enabled"]:
            raise RegistryError("Unknown or disabled upstream")
        # Synchronous refresh: do not enqueue a second HTTP call for Core.
        await registry.refresh({source_id})
        source = next(s for s in await asyncio.to_thread(registry.sources) if s["id"] == source_id)
        return _response(source)
    except (RegistryError, ValueError) as exc:
        return _response({"error": str(exc)}, 400)


async def tools(request):
    return _response({"tools": await asyncio.to_thread(request.app.state.registry.tools)})


async def tool_set(request):
    registry = request.app.state.registry
    return await _mutation(request, lambda data: registry.set_tool(
        request.path_params["tool_id"], data, actor=request.session["session_id"]))


async def tool_grant(request):
    registry = request.app.state.registry

    def change(data):
        if not isinstance(data.get("tool_id"), str) or not isinstance(data.get("profile_id"), str):
            raise RegistryError("Tool and profile IDs must be strings")
        return registry.set_grant(data["tool_id"], data["profile_id"], data.get("enabled"),
                                  actor=request.session["session_id"])

    return await _mutation(request, change)


async def tools_bulk_preview(request):
    registry = request.app.state.registry
    return await _mutation(request, lambda data: registry.bulk_tools(
        data.get("ids"), data.get("operation"), data.get("profiles", []),
        adopt_observed=data.get("adopt_observed", False),
        include_review_tool=data.get("include_review_tool", False),
        actor=request.session["session_id"]))


async def tools_bulk_apply(request):
    registry = request.app.state.registry
    return await _mutation(request, lambda data: registry.bulk_tools(
        data.get("ids"), data.get("operation"), data.get("profiles", []),
        expected_snapshot=data.get("snapshot"), confirm=data.get("confirm"),
        adopt_observed=data.get("adopt_observed", False),
        actor=request.session["session_id"]))


async def variant_create(request):
    registry = request.app.state.registry
    return await _mutation(request, lambda data: registry.create_variant(
        request.path_params["tool_id"], public_name=data.get("public_name", ""),
        description=data.get("description", ""), input_schema=data.get("input_schema"),
        fixed_args=data.get("fixed_args"), actor=request.session["session_id"]))


async def activity(request):
    q = request.query_params
    try:
        result = await asyncio.to_thread(
            request.app.state.registry.activity,
            hours=int(q.get("hours", "24")), source_id=q.get("source_id"),
            tool_id=q.get("tool_id"), profile=q.get("profile"), status=q.get("status"),
            offset=int(q.get("offset", "0")), task_id=q.get("task_id") or None)
        return _response(result)
    except ValueError:
        return _response({"error": "Invalid activity filters"}, 400)


async def source_activity(request):
    try:
        return _response(await asyncio.to_thread(
            request.app.state.registry.source_activity, request.query_params.get("day_start")))
    except ValueError:
        return _response({"error": "Invalid day start"}, 400)


async def audit(request):
    return _response({"events": await asyncio.to_thread(request.app.state.registry.audit)})


async def refresh(request):
    return await _mutation(request, lambda _: request.app.state.registry.request_refresh() or
                           {"requested": True})


