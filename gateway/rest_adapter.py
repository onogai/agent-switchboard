"""Operator-declared HTTP GET tools; destinations never come from arguments."""
import asyncio
import json
import math
import re
from urllib.parse import urlsplit

import httpx
from fastmcp.tools import ToolResult
from jsonschema import Draft202012Validator, SchemaError
from mcp.types import TextContent

from .upstream_config import validate_url, ConfigError

MAX_RESPONSE = 2 * 1024 * 1024
TIMEOUT = 15
SCALARS = ("string", "number", "integer", "boolean")
NAME = re.compile(r"[a-zA-Z][a-zA-Z0-9_]{0,127}")
PARAM = re.compile(r"[a-zA-Z0-9_.-]{1,128}")
PATH = re.compile(r"/[a-zA-Z0-9_./~-]*")


class DefinitionError(ValueError):
    pass


class ResponseError(ValueError):
    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.status_code = status_code


def _scalar(value):
    return type(value) in (str, bool, int) or (type(value) is float and math.isfinite(value))


def _schema(value):
    if not isinstance(value, dict):
        raise DefinitionError("Schema must be an object")
    def check(node):
        if isinstance(node, dict):
            if any(k in node for k in ("$ref", "$dynamicRef", "$recursiveRef", "$schema", "$id")):
                raise DefinitionError("Schema references and dialect overrides are unsupported")
            for child in node.values():
                check(child)
        elif isinstance(node, list):
            for child in node:
                check(child)
    check(value)
    try:
        Draft202012Validator.check_schema(value)
    except SchemaError:
        raise DefinitionError("Invalid JSON Schema") from None


def validate_definition(url, tools):
    try:
        if not isinstance(url, str):
            raise ConfigError("URL required")
        validate_url(url)
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.path not in ("", "/") or parsed.query or "\\" in url:
            raise ConfigError("HTTPS origin required")
    except (ConfigError, ValueError):
        raise DefinitionError("HTTP GET base URL must be an HTTPS origin without path or query") from None
    if not isinstance(tools, list) or not 1 <= len(tools) <= 100:
        raise DefinitionError("Provide 1–100 tool declarations")
    names = set()
    for tool in tools:
        if not isinstance(tool, dict) or set(tool) - {"name", "description", "path", "input_schema", "fixed_query", "output_schema"}:
            raise DefinitionError("Invalid tool declaration fields")
        name, path = tool.get("name"), tool.get("path")
        if not isinstance(name, str) or not NAME.fullmatch(name) or name in names:
            raise DefinitionError("Tool names must be valid and unique")
        names.add(name)
        if not isinstance(tool.get("description"), str) or not tool["description"].strip():
            raise DefinitionError("Tool description is required")
        if (not isinstance(path, str) or not PATH.fullmatch(path) or "//" in path
                or any(segment in (".", "..") for segment in path.split("/"))):
            raise DefinitionError("Tool path must be a fixed absolute path on the configured origin")
        schema = tool.get("input_schema")
        _schema(schema)
        if (schema.get("type") != "object" or schema.get("additionalProperties") is not False
                or not isinstance(schema.get("properties"), dict)):
            raise DefinitionError("Input schema requires object properties and additionalProperties: false")
        for key, prop in schema["properties"].items():
            if not PARAM.fullmatch(key) or not isinstance(prop, dict) or prop.get("type") not in SCALARS:
                raise DefinitionError("Query parameters must have scalar types")
            if "default" in prop:
                raise DefinitionError("Schema defaults are unsupported; use fixed_query or explicit arguments")
        if set(schema.get("required", [])) - set(schema["properties"]):
            raise DefinitionError("Required parameters must be declared")
        fixed = tool.get("fixed_query", {})
        if (not isinstance(fixed, dict) or set(fixed) & set(schema["properties"])
                or any(not PARAM.fullmatch(k) or not _scalar(v) for k, v in fixed.items())):
            raise DefinitionError("Fixed query must contain non-overlapping scalar parameters")
        if "output_schema" in tool:
            _schema(tool["output_schema"])
            if tool["output_schema"].get("type") != "object":
                raise DefinitionError("Output schema must describe the returned object")
    return tools


def discover(url, tools):
    return [{
        "name": t["name"], "description": t["description"],
        "inputSchema": t["input_schema"],
        **({"outputSchema": t["output_schema"]} if "output_schema" in t else {}),
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": True},
    } for t in validate_definition(url, tools)]


async def invoke(url, tools, name, arguments, token=None):
    tool = next(t for t in validate_definition(url, tools) if t["name"] == name)
    Draft202012Validator(tool["input_schema"]).validate(arguments)
    if set(arguments) - set(tool["input_schema"]["properties"]) or any(not _scalar(v) for v in arguments.values()):
        raise DefinitionError("Only declared finite scalar query values are supported")
    params = {**tool.get("fixed_query", {}), **arguments}
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        async with asyncio.timeout(TIMEOUT):
            async with httpx.AsyncClient(follow_redirects=False, timeout=TIMEOUT, trust_env=False) as client:
                async with client.stream("GET", url.rstrip("/") + tool["path"], params=params, headers=headers) as response:
                    response.raise_for_status()
                    body = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=65536):
                        if len(body) + len(chunk) > MAX_RESPONSE:
                            raise ResponseError("HTTP GET response exceeds size limit")
                        body.extend(chunk)
        payload = json.loads(body)
        if isinstance(payload, list):
            payload = {"items": payload}
        if not isinstance(payload, dict):
            raise ResponseError("HTTP GET response must be a JSON object or array")
        content = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    except httpx.HTTPStatusError as exc:
        raise ResponseError(f"HTTP GET failed: HTTP {exc.response.status_code}", exc.response.status_code) from None
    except httpx.TimeoutException:
        raise TimeoutError("HTTP GET timed out") from None
    except httpx.RequestError:
        raise ResponseError("HTTP GET transport failed") from None
    except (ValueError, RecursionError) as exc:
        if isinstance(exc, ResponseError):
            raise
        raise ResponseError("Invalid HTTP GET JSON response") from None
    return ToolResult(content=[TextContent(type="text", text=content)], structured_content=payload)
