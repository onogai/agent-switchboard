"""Stored MCP contracts, compatibility and validation."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from mcp.types import ToolAnnotations
from .registry_errors import RegistryError


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _fingerprint(tool: dict) -> str:
    return hashlib.sha256(_json({
        "inputSchema": tool["inputSchema"],
        "outputSchema": tool.get("outputSchema"),
        "annotations": tool.get("annotations"),
        "meta": _contract_meta(tool.get("meta")),
    }).encode()).hexdigest()


_DOC_KEYS = {"title", "description", "examples", "$comment", "default"}


def _semantic(value):
    if isinstance(value, dict):
        return {key: _semantic(item) for key, item in value.items() if key not in _DOC_KEYS}
    if isinstance(value, list):
        return [_semantic(item) for item in value]
    return value


# Only these keywords contain schemas, rather than arbitrary JSON values or
# dictionaries keyed by user-defined property names.
_SCHEMA_MAP_KEYS = {"properties", "patternProperties", "dependentSchemas"}
_SCHEMA_LIST_KEYS = {"allOf", "anyOf", "oneOf", "prefixItems"}
_SCHEMA_SINGLE_KEYS = {
    "additionalProperties", "unevaluatedProperties", "propertyNames",
    "items", "additionalItems", "unevaluatedItems", "contains", "not",
    "if", "then", "else", "contentSchema",
}
_SCHEMA_DOC_KEYS = _DOC_KEYS - {"default"}


def _schema_semantic(schema):
    """Ignore schema documentation, never property names or literal values.

    Normalize simple local definitions for equivalent inline/ref schemas.
    Unsupported references or scopes fall back to the original schema rather
    than silently losing constraints.
    """
    if not isinstance(schema, dict):
        return schema
    definitions = schema.get("$defs", {})

    def expand(value, seen=frozenset(), *, root=False):
        if not isinstance(value, dict):
            return value
        if not root and any(key in value for key in ("$defs", "$id", "$schema")):
            raise ValueError("Nested schema scope")
        if any(key in value for key in ("$dynamicRef", "$recursiveRef", "$anchor",
                                        "$dynamicAnchor", "$recursiveAnchor")):
            raise ValueError("Unsupported reference")
        if "$ref" in value:
            ref = value["$ref"]
            # Ref siblings are independent constraints in modern JSON Schema;
            # merging dictionaries would overwrite some of those constraints.
            if (not isinstance(ref, str) or not ref.startswith("#/$defs/")
                    or set(value) - _SCHEMA_DOC_KEYS - {"$ref"}):
                raise ValueError("Unsupported reference")
            pointer = ref.removeprefix("#/$defs/")
            if "/" in pointer or "%" in pointer or re.search(r"~(?![01])", pointer):
                raise ValueError("Unsupported JSON pointer")
            key = pointer.replace("~1", "/").replace("~0", "~")
            if key not in definitions or key in seen:
                raise ValueError("Unresolved or recursive reference")
            return expand(definitions[key], seen | {key})
        result = {}
        for key, item in value.items():
            if key in _SCHEMA_DOC_KEYS or (root and key == "$defs"):
                continue
            if key in _SCHEMA_MAP_KEYS and isinstance(item, dict):
                result[key] = {name: expand(spec, seen) for name, spec in item.items()}
            elif key in _SCHEMA_LIST_KEYS and isinstance(item, list):
                result[key] = [expand(spec, seen) for spec in item]
            elif key in _SCHEMA_SINGLE_KEYS:
                result[key] = ([expand(spec, seen) for spec in item]
                               if key == "items" and isinstance(item, list)
                               else expand(item, seen))
            elif key == "dependencies" and isinstance(item, dict):
                result[key] = {name: expand(spec, seen) if isinstance(spec, dict) else spec
                               for name, spec in item.items()}
            else:
                # enum/const/default and unknown keywords are opaque JSON.
                result[key] = item
        return result

    try:
        return expand(schema, root=True)
    except (ValueError, TypeError, RecursionError):
        return schema


def _contract_meta(value):
    """Drop FastMCP's private provider tags from public-contract comparison."""
    if not isinstance(value, dict):
        return value
    relevant = {key: _semantic(item) for key, item in value.items() if key != "fastmcp"}
    return relevant or None


def _compatible(public: dict, observed: dict) -> bool:
    """Conservative check for additive optional input fields and equal effects."""
    old = _schema_semantic(public["inputSchema"])
    new = _schema_semantic(observed["inputSchema"])
    if (not isinstance(old, dict) or not isinstance(new, dict) or
            old.get("type") != "object" or new.get("type") != "object"):
        return _json(old) == _json(new)
    if not set(new.get("required", [])) <= set(old.get("required", [])):
        return False
    old_props = old.get("properties", {})
    new_props = new.get("properties", {})
    if any(name not in new_props or _json(new_props[name]) != _json(spec)
           for name, spec in old_props.items()):
        return False
    for key in set(old) | set(new):
        if key not in {"properties", "required"} and _json(new.get(key)) != _json(old.get(key)):
            return False
    if _json(_schema_semantic(public.get("outputSchema"))) != _json(_schema_semantic(observed.get("outputSchema"))):
        return False
    before = public.get("annotations") or {}
    after = observed.get("annotations") or {}
    for field in ("readOnlyHint", "idempotentHint"):
        if before.get(field) is True and after.get(field) is not True:
            return False
    for field in ("destructiveHint", "openWorldHint"):
        if before.get(field) is False and after.get(field) is not False:
            return False
    return True


_SYNC_FIELDS = (("input_schema", "inputSchema"), ("output_schema", "outputSchema"),
                ("annotations", "annotations"))


def _matches_observed(row, observed=None):
    if observed is None:
        observed = json.loads(row["observed"])
    return all(_json(json.loads(row[field]) if row[field] is not None else None) == _json(observed.get(key))
               for field, key in _SYNC_FIELDS)


def public_contract(row):
    """Decode the stored public contract, rather than the observed descriptor."""
    return {key: json.loads(row[field]) if row[field] is not None else None
            for field, key in (*_SYNC_FIELDS, ("meta", "meta"))}


def validate_instance(instance, schema):
    """Validate locally; an upstream schema cannot initiate network retrieval."""
    from jsonschema import validate
    from referencing import Registry
    from referencing.exceptions import Unresolvable

    try:
        validate(instance, schema, registry=Registry())
    except Unresolvable:
        raise RegistryError("Unresolvable JSON Schema reference") from None


def validate_contract(contract):
    """Validate supplied contract fields; omitted fields remain unchanged."""
    from jsonschema import Draft202012Validator, SchemaError

    if "inputSchema" in contract:
        incoming = contract["inputSchema"]
        if not isinstance(incoming, dict) or incoming.get("type") != "object":
            raise RegistryError("Input schema must describe an object")
    for key in ("outputSchema", "annotations", "meta"):
        if contract.get(key) is not None and not isinstance(contract[key], dict):
            raise RegistryError(f"{key} must be an object or null")
    try:
        for key in ("inputSchema", "outputSchema"):
            if contract.get(key) is not None:
                Draft202012Validator.check_schema(contract[key])
    except SchemaError as exc:
        raise RegistryError(f"Invalid JSON schema: {exc.message}") from exc
    if contract.get("annotations") is not None:
        ToolAnnotations.model_validate(contract["annotations"], strict=True)
