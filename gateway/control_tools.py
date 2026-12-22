"""Built-in Switchboard management MCP tools.

The Control MCP is a normal, opt-in Registry source: no special grants and no
privileged side channel. Every call is authorized by the same Registry dispatch
path as any upstream MCP. Secrets and unbounded log/audit payloads are excluded.
"""
from __future__ import annotations

import asyncio
from contextvars import ContextVar
from datetime import datetime, timezone

from fastmcp import Client
from mcp.types import ToolAnnotations
from .host_control_tools import register_host_tools

CONTROL_ACTOR: ContextVar[str] = ContextVar("switchboard_control_actor", default="control_mcp")


def register_control_tools(server, registry):
    def actor() -> str:
        return CONTROL_ACTOR.get()

    def bounded(value, limit=100):
        if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= limit:
            raise ValueError(f"Limit must be an integer between 1 and {limit}")
        return value

    def source_record(item):
        # Registry.sources already masks endpoint paths, and removes credentials.
        return {key: item[key] for key in (
            "id", "label", "kind", "enabled", "status", "checked_at", "error",
            "retry_after", "catalog_checked_at", "auth_type",
            "auth_configured", "url", "revision", "capability_description")}

    async def status() -> dict:
        """Read cached Gateway health, counts and pending contract reviews; not a live host check."""
        sources = await asyncio.to_thread(registry.sources)
        profiles = await asyncio.to_thread(registry.profiles)
        tools = await asyncio.to_thread(registry.tools)
        offline = [item["id"] for item in sources if item["enabled"] and item["status"] != "online"]
        reviews = [item["id"] for item in tools if item["status"] == "review"]
        return {
            "state": "degraded" if offline or reviews else "healthy",
            "evidence": "cached_registry",
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "sources": len(sources),
            "enabled_sources": sum(bool(item["enabled"]) for item in sources),
            "profiles": len(profiles),
            "enabled_profiles": sum(bool(item["enabled"]) for item in profiles),
            "tools": len(tools),
            "pending_contract_reviews": len(reviews),
            "sources_needing_attention": offline[:50],
            "review_examples": reviews[:20],
        }

    async def sources() -> dict:
        """List upstream MCPs and their cached discovery state (credentials masked)."""
        return {"sources": [source_record(item) for item in
                            await asyncio.to_thread(registry.sources)]}

    async def inspect_source(source_id: str, include_descriptions: bool = False,
                             offset: int = 0, limit: int = 200) -> dict:
        """Inspect an MCP and paginated tools; optionally include compact descriptions."""
        bounded(limit, 200)
        if type(offset) is not int or offset < 0:
            raise ValueError("Offset must be a nonnegative integer")
        sources_list = await asyncio.to_thread(registry.sources)
        source = next((item for item in sources_list if item["id"] == source_id), None)
        if source is None:
            raise ValueError("Unknown upstream")
        items = [item for item in await asyncio.to_thread(registry.tools)
                 if item["source_id"] == source_id]
        return {"source": source_record(source),
                "tools": [{"id": item["id"], "name": item["public_name"],
                           "status": item["status"], "grants": item["grants"],
                           **({"description": " ".join((item["description_override"]
                               if item["description_override"] is not None else item["description"]).split())[:1000]}
                              if include_descriptions else {})}
                          for item in items[offset:offset + limit]], "total_tools": len(items),
                "next_offset": offset + limit if offset + limit < len(items) else None}

    async def inspect_source_instructions(source_id: str) -> dict:
        """Read original and override instructions for any registered MCP (administrative access)."""
        source = next((item for item in await asyncio.to_thread(registry.sources)
                       if item["id"] == source_id), None)
        if source is None:
            raise ValueError("Unknown upstream")
        return {"source_id": source_id,
                "upstream_instructions": source["upstream_instructions"],
                "instructions_override": source["instructions_override"]}

    async def inspect_tool(tool_id: str) -> dict:
        """Explain a tool's public status and enabled profile grants, without secrets."""
        item = next((tool for tool in await asyncio.to_thread(registry.tools)
                     if tool["id"] == tool_id), None)
        if item is None:
            raise ValueError("Unknown tool")
        return {"id": item["id"], "public_name": item["public_name"],
                "source_id": item["source_id"], "contract_status": item["approval_status"],
                "status": item["status"], "present": item["present"],
                "source_enabled": bool(item["source_enabled"]),
                "source_status": item["source_status"], "grants": item["grants"],
                "description": (item["description_override"] if item["description_override"] is not None
                                else item["description"])[:1000],
                "pinned": item["pinned"],
                "effective_executable": bool(await asyncio.to_thread(
                     registry.executable_profiles, tool_id))}

    async def profiles() -> dict:
        """List named MCP endpoints; names don't enforce consumer behavior."""
        return {"profiles": await asyncio.to_thread(registry.profiles)}

    async def audit(limit: int = 50) -> dict:
        """Read bounded change history without potentially sensitive raw JSON snapshots."""
        events = await asyncio.to_thread(registry.audit, bounded(limit))
        return {"events": [{field: item[field] for field in
                           ("id", "at", "actor", "action", "target")} for item in events]}

    async def activity(hours: int = 24, source_id: str | None = None,
                       tool_id: str | None = None, profile: str | None = None,
                       status: str | None = None, task_id: str | None = None,
                       cursor: str | None = None, limit: int = 50) -> dict:
        """Read completed MCP call metadata, newest first, with totals for all matches.

        hours: 1, 24, 168 or 720; status: success, error or cancelled.
        source_id and tool_id use Registry IDs (e.g. knowledge/read for tool_id).
        task_id filters by the recorded 32-character lowercase hex task ID.
        limit: 1-200. Pass next_cursor as cursor with the same filters to continue.
        Totals reflect current matches, not a frozen snapshot across calls.
        Includes approximate JSON byte counts and safe error categories, never
        request/response content. Access covers all profiles; task IDs are tags.
        """
        data = await asyncio.to_thread(
            registry.activity, hours=hours, source_id=source_id, tool_id=tool_id,
            profile=profile, status=status, task_id=task_id, cursor=cursor,
            limit=limit, include_filters=False)
        return {key: data[key] for key in ("summary", "events", "limit", "next_cursor")}

    async def diagnose(source_id: str = "", live: bool = False) -> dict:
        """Inspect cached source diagnostics; optionally probe MCP tools/list without modifying Registry."""
        all_sources = await asyncio.to_thread(registry.sources)
        selected = [item for item in all_sources if not source_id or item["id"] == source_id]
        if source_id and not selected:
            raise ValueError("Unknown upstream")
        if live and len(selected) > 15:
            raise ValueError("Live diagnostics require source_id, or <=15 sources")
        async def check(item):
            summary = {"source_id": item["id"], "enabled": bool(item["enabled"]),
                       "cached_status": item["status"], "checked_at": item["checked_at"],
                       "cached_error": item["error"], "live_checked": False}
            if not live or not item["enabled"]:
                return summary
            summary["live_checked"] = True
            if item["kind"] == "control":
                tools = await registry.control.list_tools()
                summary.update(live_status="online", observed_tool_count=len(tools))
                return summary
            # Read the raw credential inside the server; never return it.
            config = await asyncio.to_thread(registry.enabled_source_config, item["id"])
            if config is None:
                summary["live_status"] = "disabled"
                return summary
            try:
                transport = registry._upstream_transport(config)
                async with Client(transport, timeout=5, init_timeout=5) as client:
                    tools = await client.list_tools()
                summary.update(live_status="online", observed_tool_count=len(tools))
            except Exception as exc:
                summary.update(live_status="offline", live_error=type(exc).__name__)
            return summary
        return {"evidence": "live_probe" if live else "cached_registry",
                "checked_at": datetime.now(timezone.utc).isoformat(),
                "host_diagnostics": "not_available_in_this_release",
                "results": await asyncio.gather(*(check(item) for item in selected))}

    async def configure_source(source_id: str, enabled: bool | None = None,
                               url: str | None = None, auth_type: str | None = None,
                               bearer_token: str | None = None,
                               label: str | None = None) -> dict:
        """Create/update an upstream. label changes only its display name, never tool IDs."""
        return await asyncio.to_thread(
            registry.set_source, source_id, enabled=enabled, url=url,
            auth_type=auth_type, bearer_token=bearer_token, label=label, actor=actor())

    async def set_source_presentation(source_id: str,
                                      capability_description: str | None = None,
                                      instructions_override: str | None = None,
                                      reset_capability_description: bool = False,
                                      reset_instructions_override: bool = False) -> dict:
        """Edit source capability or instructions. Omit to preserve; empty instructions disable; reset restores upstream/default."""
        if reset_capability_description and capability_description is not None:
            raise ValueError("Choose reset or a capability description")
        if reset_instructions_override and instructions_override is not None:
            raise ValueError("Choose reset or an instructions override")
        options = {}
        if reset_capability_description or capability_description is not None:
            options["capability_description"] = capability_description
        if reset_instructions_override or instructions_override is not None:
            options["instructions_override"] = instructions_override
        if not options:
            raise ValueError("Specify a presentation change")
        updated = await asyncio.to_thread(registry.set_source, source_id, **options, actor=actor())
        return {**source_record(updated),
                "instructions_override_configured": updated["instructions_override"] is not None}

    async def delete_source(source_id: str, expected_revision: int,
                            confirm: bool = False) -> dict:
        """Unregister an HTTP upstream and remove its tools/grants/variants.

        First inspect_source to obtain source.revision. Rejected for built-in
        sources. Requires confirm=true and unchanged expected_revision.
        Does not delete or stop external services.
        """
        return await asyncio.to_thread(
            registry.delete_source, source_id, expected_revision=expected_revision,
            confirm=confirm, actor=actor())

    async def test_connection(source_id: str) -> dict:
        """Run an on-demand MCP initialize handshake only (no tools/list).

        Update the cached upstream health; do not mutate contracts or grants.
        An HTTP 429 is reported as rate_limited with a Retry-After deadline.
        This is a real network request and may itself count toward a quota.
        """
        return await registry.test_connection(source_id)

    async def refresh_source(source_id: str = "") -> dict:
        """On-demand tools/list discovery; updates catalog and contracts."""
        if source_id:
            existing = {item["id"]: item for item in await asyncio.to_thread(registry.sources)}
            if source_id not in existing:
                raise ValueError("Unknown upstream")
            if not existing[source_id]["enabled"]:
                raise ValueError("Disabled upstream; enable it before refreshing")
        await registry.refresh({source_id} if source_id else None)
        items = await asyncio.to_thread(registry.sources)
        return {"refreshed": [source_record(item) for item in items
                              if not source_id or item["id"] == source_id]}

    async def set_tool_grant(tool_id: str, profile_id: str, enabled: bool) -> dict:
        """Turn one tool on/off for a named profile; never implicitly approve contracts."""
        return await asyncio.to_thread(registry.set_grant, tool_id, profile_id, enabled,
                                       actor=actor())

    async def bulk_preview(ids: list[str], operation: str, profiles: list[str],
                           adopt_observed: bool = False) -> dict:
        """Preview selected contract/grant changes without mutation; obtain an atomic snapshot."""
        return await asyncio.to_thread(registry.bulk_tools, ids, operation, profiles,
                                       adopt_observed=adopt_observed, actor=actor())

    async def bulk_apply(ids: list[str], operation: str, profiles: list[str],
                         snapshot: str, adopt_observed: bool = False) -> dict:
        """Apply exactly a previously previewed change set; stale snapshots fail closed."""
        return await asyncio.to_thread(registry.bulk_tools, ids, operation, profiles,
                                       expected_snapshot=snapshot, confirm=True,
                                       adopt_observed=adopt_observed, actor=actor())

    async def create_profile(profile_id: str, label: str) -> dict:
        """Add a named MCP endpoint. New profile tool access starts disabled."""
        return await asyncio.to_thread(registry.create_profile, profile_id, label, actor=actor())

    async def set_profile(profile_id: str, label: str | None = None,
                          enabled: bool | None = None) -> dict:
        """Rename or enable/disable a profile without changing its stable endpoint ID."""
        return await asyncio.to_thread(registry.set_profile, profile_id,
                                       label=label, enabled=enabled, actor=actor())

    async def delete_profile(profile_id: str) -> dict:
        """Delete a non-legacy profile and revoke all its stored tool grants."""
        return await asyncio.to_thread(registry.delete_profile, profile_id, actor=actor())

    read_only = [status, sources, inspect_source, inspect_source_instructions, inspect_tool, profiles, audit, activity, diagnose,
                 bulk_preview]
    changes = [configure_source, set_source_presentation, delete_source, test_connection, refresh_source, set_tool_grant, bulk_apply,
               create_profile, set_profile, delete_profile]
    destructive = {"configure_source", "set_source_presentation", "delete_source", "set_tool_grant", "bulk_apply",
                   "set_profile", "delete_profile"}
    for fn in read_only:
        server.tool(fn, annotations=ToolAnnotations(read_only_hint=True,
                                                    destructive_hint=False,
                                                    open_world_hint=False))
    for fn in changes:
        server.tool(fn, annotations=ToolAnnotations(read_only_hint=False,
                                                    destructive_hint=fn.__name__ in destructive,
                                                    open_world_hint=False))

    register_host_tools(server, registry)
