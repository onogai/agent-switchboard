"""Presentation of approved Registry contracts as direct tools and catalog wrappers."""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any, TYPE_CHECKING

from fastmcp.server.providers import Provider
from fastmcp.tools import Tool, ToolResult
from mcp.types import TextContent, ToolAnnotations
from pydantic import PrivateAttr

from .activity import TASK_FIELD
from .contracts import _json, validate_instance
from .source_policy import CATALOG_PREFIX, effective_annotations, row_read_only
from .registry_errors import RegistryAccessDenied

if TYPE_CHECKING:
    from .registry import Registry




def _task_field_collision(schema):
    """Conservatively preserve upstream ownership of an explicitly named field."""
    if not isinstance(schema, dict):
        return False
    properties, required = schema.get("properties"), schema.get("required")
    if ((isinstance(properties, dict) and TASK_FIELD in properties)
            or (isinstance(required, list) and TASK_FIELD in required)):
        return True
    return any(_task_field_collision(value) for value in schema.values() if isinstance(value, dict)) or any(
        _task_field_collision(item) for value in schema.values() if isinstance(value, list) for item in value)

class GatewayTool(Tool):
    _registry: Any = PrivateAttr()
    _tool_id: str = PrivateAttr()
    _profile: str = PrivateAttr()
    _task_field: bool = PrivateAttr(default=False)

    async def run(self, arguments: dict[str, Any]) -> ToolResult:
        if self._task_field and TASK_FIELD in arguments:
            arguments = dict(arguments)
            task_id = arguments.pop(TASK_FIELD)
            return await self._registry.call(self._tool_id, self._profile, arguments, task_id=task_id)
        return await self._registry.call(self._tool_id, self._profile, arguments)


def _effective_instructions(row):
    override = row["instructions_override"]
    return (override if override is not None else row["upstream_instructions"]) or ""


def _instructions_tool_name(row):
    return row["instructions_tool_name"]


def _presentation_rows(registry, profile, sources=None, name=None):
    rows = registry.authorized_rows(profile, sources, name)
    names = {}
    if any(_effective_instructions(row).strip() for row in rows):
        occupied = registry.occupied_catalog_names()
        for row in rows:
            source_id = row["source_id"]
            if source_id not in names:
                base = f"{CATALOG_PREFIX}{source_id}_instructions"
                candidate, suffix = base, 2
                while candidate in occupied:
                    candidate = f"{base}_{suffix}"
                    suffix += 1
                names[source_id] = candidate
    for row in rows:
        row["instructions_tool_name"] = names.get(row["source_id"])
    return rows


class CatalogTool(Tool):
    """Source-scoped presentation wrapper; Registry still authorizes execution."""
    _registry: Any = PrivateAttr()
    _profile: str = PrivateAttr()
    _source_id: str = PrivateAttr()
    _operation: str = PrivateAttr()

    async def run(self, arguments: dict[str, Any]) -> ToolResult:
        validate_instance(arguments, self.parameters)
        rows = await asyncio.to_thread(_presentation_rows, self._registry, self._profile, {self._source_id})
        if not rows:
            raise RegistryAccessDenied("Catalog is unavailable for this access profile")
        source = rows[0]
        if self._operation == "instructions":
            guidance = _effective_instructions(source)
            if not guidance.strip() or self.name != _instructions_tool_name(source):
                raise RegistryAccessDenied("Source instructions are unavailable")
            payload = {"instructions": guidance}
        else:
            if source["discovery_mode"] != "catalog":
                raise RegistryAccessDenied("Catalog mode is no longer enabled")
            name = arguments.get("name")
            if self._operation in {"call", "read"}:
                row = next((r for r in rows if name == r["public_name"]
                            or name in json.loads(r["aliases"])), None)
                if row is None:
                    raise RegistryAccessDenied("Tool is unavailable for this access profile")
                if self._operation == "read" and not row_read_only(row):
                    raise RegistryAccessDenied("Tool is not explicitly read-only; use the call wrapper")
                target = _tool(self._registry, row, self._profile)
                params = dict(arguments.get("arguments", {}))
                task_id = arguments.get(TASK_FIELD)
                if target._task_field:
                    nested_task_id = params.pop(TASK_FIELD, None)
                    if task_id is None:
                        task_id = nested_task_id
                return await self._registry.call(row["id"], self._profile, params, task_id=task_id,
                                                 read_only=self._operation == "read")
            if name is not None:
                row = next((r for r in rows if name == r["public_name"]
                            or name in json.loads(r["aliases"])), None)
                if row is None:
                    raise RegistryAccessDenied("Tool is unavailable for this access profile")
                target = _tool(self._registry, row, self._profile)
                payload = {"tool": target.to_mcp_tool().model_dump(by_alias=True, exclude_none=True),
                           "execute_via": f"{CATALOG_PREFIX}{self._source_id}_" +
                           ("read" if row_read_only(row) else "call"),
                           "pinned": bool(row["pinned"])}
            else:
                from .catalog_search import rank_tools
                offset = arguments.get("offset", 0)
                limit = arguments.get("limit", 8)
                matches = rank_tools(rows, arguments.get("query", ""), offset + limit + 1)
                hits = matches[offset:offset + limit]
                payload = {"tools": [{
                    "name": r["public_name"],
                    "description": " ".join((r["description_override"] if r["description_override"] is not None
                                               else r["description"]).split())[:240],
                    "pinned": bool(r["pinned"]),
                    "execute_via": f"{CATALOG_PREFIX}{self._source_id}_" + ("read" if row_read_only(r) else "call"),
                } for r in hits], "next_offset": offset + limit if len(matches) > offset + limit else None}
        if self._operation == "search" and _effective_instructions(source).strip():
            payload["instructions_tool"] = _instructions_tool_name(source)
        return ToolResult(content=[TextContent(type="text", text=_json(payload))],
                          structured_content=payload)


class RegistryProvider(Provider):
    def __init__(self, registry: Registry, profile: str, sources: set[str] | None = None):
        super().__init__()
        self.registry = registry
        self.profile = profile
        self.sources = sources

    def _request_profile(self):
        return self.profile

    async def _list_tools(self):
        from .tool_mode import direct_tool_mode
        profile = self._request_profile()
        if profile is None:
            return []
        return await asyncio.to_thread(self.registry.public_tools, profile, self.sources,
                                       direct=direct_tool_mode.get())

    async def _get_tool(self, name, version=None):
        from .tool_mode import direct_tool_mode
        profile = self._request_profile()
        if profile is None:
            return None
        return await asyncio.to_thread(self.registry.public_tool, name, profile, self.sources,
                                       direct=direct_tool_mode.get())


def _tool(registry, row, profile, name=None, *, advertised=False):
    parameters = json.loads(row["input_schema"])
    observed = json.loads(row.get("parent_observed") or row["observed"])
    task_field = (parameters.get("type") == "object"
                  and not _task_field_collision(parameters)
                  and not _task_field_collision(observed["inputSchema"])
                  and TASK_FIELD not in json.loads(row["fixed_args"]))
    if task_field:
        parameters.setdefault("properties", {})[TASK_FIELD] = {
            "type": "string", "pattern": "^[a-f0-9]{32}$",
            "description": "Optional Switchboard Activity correlation: pass the current claimed task_id for calls made while executing a Task Queue task. Omit outside a task. Never pass a lease token.",
        }
    description = row["description_override"] if row["description_override"] is not None else row["description"]
    if advertised and _effective_instructions(row).strip():
        description += f"\nRead {_instructions_tool_name(row)} first."
    annotations = effective_annotations(json.loads(row["annotations"] or "null"),
                                        observed.get("annotations"))
    tool = GatewayTool(
        name=name or row["public_name"], title=row["title"],
        description=description,
        parameters=parameters,
        output_schema=json.loads(row["output_schema"]) if row["output_schema"] else None,
        annotations=ToolAnnotations.model_validate(annotations) if annotations is not None else None,
        meta=json.loads(row["meta"]) if row["meta"] else None,
    )
    tool._registry = registry
    tool._tool_id = row["id"]
    tool._profile = profile
    tool._task_field = task_field
    return tool

def _group_catalog_rows(rows):
    groups = {}
    for row in rows:
        groups.setdefault(row["source_id"], []).append(row)
    return groups

def _catalog_wrapper(registry, row, profile, operation):
    source_id = row["source_id"]
    name = (_instructions_tool_name(row) if operation == "instructions"
            else f"{CATALOG_PREFIX}{source_id}_{operation}")
    label = row["source_label"] or source_id
    guidance = _effective_instructions(row)
    if operation == "search":
        description = (f"Find {label} tools by task keywords. Returns compact matches. "
                       "Pass name instead of query to retrieve one exact tool schema before calling it. "
                       "Use the read wrapper for explicitly read-only tools and call for other tools.")
        if row["capability_description"]:
            description = row["capability_description"] + " " + description
        if guidance.strip():
            description += f" Before first use, read {_instructions_tool_name(row)} if not already read."
        properties = {"query": {"type": "string", "maxLength": 1000},
                      "name": {"type": "string", "description": "Exact public tool name for schema lookup"},
                      "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 8},
                      "offset": {"type": "integer", "minimum": 0, "maximum": 10000, "default": 0}}
        required = []
    elif operation in {"read", "call"}:
        description = (f"Execute a {label} tool by exact public name using its discovered input schema. "
                       "Search or retrieve the schema first. " +
                       ("Only explicitly read-only tools are allowed." if operation == "read" else
                        "Effects depend on the selected tool; prefer the read wrapper for read-only tools."))
        properties = {"name": {"type": "string"}, "arguments": {"type": "object"},
                      TASK_FIELD: {"type": "string", "pattern": "^[a-f0-9]{32}$",
                                   "description": "Optional current Task Queue task ID, not the lease token."}}
        required = ["name"]
    else:
        description = (f"Get {label} usage instructions and source-specific constraints before first use "
                       "(including pinned or direct tools), unless already read in this context.")
        properties, required = {}, []
    tool = CatalogTool(name=name, description=description,
                       parameters={"type": "object", "properties": properties,
                                   "required": required, "additionalProperties": False},
                       annotations=ToolAnnotations(readOnlyHint=operation != "call",
                                                   destructiveHint=operation == "call",
                                                   openWorldHint=operation in {"read", "call"}))
    tool._registry, tool._profile = registry, profile
    tool._source_id, tool._operation = source_id, operation
    return tool

def _source_tools(registry, rows, profile):
    result = []
    source = rows[0]
    catalog = source["discovery_mode"] == "catalog"
    if catalog:
        result.extend(_catalog_wrapper(registry, source, profile, op) for op in ("search", "call"))
        if any(row_read_only(row) for row in rows):
            result.append(_catalog_wrapper(registry, source, profile, "read"))
    if _effective_instructions(source).strip():
        result.append(_catalog_wrapper(registry, source, profile, "instructions"))
    for row in rows:
        if catalog and not row["pinned"]:
            continue
        result.append(_tool(registry, row, profile, advertised=True))
        result.extend(_tool(registry, row, profile, alias, advertised=True) for alias in json.loads(row["aliases"]))
    return result

def catalog_sizes(registry, profile):
    """Measure the same advertised tools used by the normal presentation."""
    sizes = {}
    for source_id, group in _group_catalog_rows(_presentation_rows(registry, profile)).items():
        tools = _source_tools(registry, group, profile)
        sizes[source_id] = {
            "tools": len(tools),
            "bytes": sum(len(_json(tool.to_mcp_tool().model_dump(
                by_alias=True, exclude_none=True)).encode("utf-8")) for tool in tools),
        }
    return sizes


def public_tools(registry, profile, sources=None, *, direct=False):
    if direct:
        rows = registry.authorized_rows(profile, sources)
        # Canonical published contracts, exactly as returned by catalog
        # schema lookup, without aliases or references to absent wrappers.
        return [_tool(registry, row, profile) for row in rows]
    rows = _presentation_rows(registry, profile, sources)
    return [tool for group in _group_catalog_rows(rows).values()
            for tool in _source_tools(registry, group, profile)]

def public_tool(registry, name, profile, sources=None, *, direct=False):
    if direct:
        # Do not resolve synthetic wrappers or aliases. Historical real
        # tools whose canonical names use the catalog prefix still work.
        rows = registry.authorized_rows(profile, sources, name)
        row = next((row for row in rows if row["public_name"] == name), None)
        return _tool(registry, row, profile) if row is not None else None
    if name.startswith(CATALOG_PREFIX):
        # Resolve only the candidate source; preserve legacy source restrictions.
        candidate = re.fullmatch(r"sb_catalog_([a-z][a-z0-9]{0,31})_(search|read|call|instructions(?:_[0-9]+)?)", name)
        if candidate:
            source_id, _ = candidate.groups()
            allowed = (sources is None or source_id in sources or
                       (sources == {"__core__"} and source_id not in {"ha", "telegram"}))
            if allowed:
                group = _presentation_rows(registry, profile, {source_id})
                if group:
                    wrapper = next((t for t in _source_tools(registry, group, profile) if t.name == name), None)
                    if wrapper is not None:
                        return wrapper
        # Preserve any historical direct tool already using the reserved prefix.
    rows = _presentation_rows(registry, profile, sources, name)
    if not rows or (rows[0]["discovery_mode"] == "catalog" and not rows[0]["pinned"]):
        return None
    return _tool(registry, rows[0], profile, name, advertised=True)

