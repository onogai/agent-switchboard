"""Authorized execution, upstream transport and diagnostic health."""
from __future__ import annotations

import asyncio
import json
import logging
from contextlib import closing

from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.tools import ToolResult
from httpx2 import AsyncClient as HttpxAsyncClient

from . import rest_adapter
from .access import _EXECUTABLE_JOINS, _EXECUTABLE_FILTER
from .control_tools import CONTROL_ACTOR
from .contracts import validate_instance
from .health_status import capture_rate_limit, failure_health
from .log_redaction import protect_secret, protect_url
from .registry_errors import RegistryError, RegistryAccessDenied
from .source_policy import row_read_only
from .storage import _now, audit
from .upstream_auth import UpstreamCredentialError, decrypt_token


def record_health(connect, source: dict, status: str, error: str | None = None,
                   retry_after: str | None = None, actor: str = "health") -> dict:
    """Only update if the source is still enabled and still the same revision."""
    source_id = source["id"]
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        current = db.execute(
            "SELECT status,error,retry_after,revision FROM sources WHERE id=? AND enabled=1",
            (source_id,),
        ).fetchone()
        if current is None or (
                "revision" in source and current["revision"] != source["revision"]):
            return {"source_id": source_id, "stale": True}
        prior = (current["status"], current["error"], current["retry_after"])
        updated = (status, error, retry_after)
        db.execute(
            "UPDATE sources SET status=?,error=?,retry_after=?,checked_at=?,"
            "refresh_requested=CASE WHEN ?='discovery' THEN 0 ELSE refresh_requested END "
            "WHERE id=?",
            (status, error, retry_after, _now(), actor, source_id),
        )
        if prior != updated:
            audit(db, actor, "source_health", source_id,
                        {"status": prior[0], "error": prior[1], "retry_after": prior[2]},
                        {"status": status, "error": error, "retry_after": retry_after})
    return {"source_id": source_id, "status": status,
            "error": error, "retry_after": retry_after}

async def _record_call_health(record_health, source, status, error=None, retry_after=None):
    """Diagnostics must not change the result of an upstream operation."""
    try:
        await asyncio.to_thread(record_health, source, status, error,
                                retry_after, actor="tool_call")
    except Exception:
        logging.getLogger(__name__).warning("Tool-call health record could not be saved")

async def test_connection(source_id: str, *, enabled_source_config, upstream_transport, record_health) -> dict:
    """Operator-only MCP initialize; no tools/list or contract mutation."""
    source = await asyncio.to_thread(enabled_source_config, source_id)
    if source is None:
        raise RegistryError("Unknown or disabled upstream")
    if source["kind"] == "control":
        return await asyncio.to_thread(record_health, source, "online", actor="connection_test")
    if source["kind"] == "http-get":
        rest_adapter.validate_definition(source["url"], json.loads(source["http_get_tools"]))
        return {"source_id": source_id, "status": source["status"], "configuration_valid": True,
                "network_tested": False, "error": None, "retry_after": None}
    observed, hook = capture_rate_limit()
    initialized = False
    try:
        transport = upstream_transport(source, response_hook=hook)
        async with Client(transport, timeout=5, init_timeout=10):
            initialized = True
    except Exception as exc:
        if initialized:
            return await asyncio.to_thread(record_health, source, "online", actor="connection_test")
        status, error, retry_at = failure_health(exc, observed)
        return await asyncio.to_thread(record_health, source, status, error, retry_at, actor="connection_test")
    return await asyncio.to_thread(record_health, source, "online", actor="connection_test")

def _http_client_no_redirects(**kwargs):
    # Match MCP's longer read timeout while refusing all HTTP redirects.
    # Plain httpx clients default to a 5s timeout, too short for tool calls.
    from httpx2 import Timeout
    if kwargs.get("timeout") is None:
        kwargs["timeout"] = Timeout(30.0, read=300.0)
    return HttpxAsyncClient(**{**kwargs, "follow_redirects": False})

def upstream_transport(source, response_hook=None):
    protect_url(source["url"])
    if source["auth_type"] == "bearer":
        try:
            token = decrypt_token(source["auth_secret"])
        except UpstreamCredentialError as exc:
            raise RegistryError(str(exc)) from exc
    elif source["auth_type"] == "none":
        token = ""
    else:
        raise RegistryError("Unsupported upstream authentication type")
    if not token and response_hook is None:
        # Preserve existing anonymous MCP behavior for discovery.
        return StreamableHttpTransport(source["url"])
    if token:
        protect_secret(token)
    def client_factory(**kwargs):
        hooks = dict(kwargs.pop("event_hooks", {}) or {})
        if response_hook is not None:
            hooks["response"] = [*hooks.get("response", []), response_hook]
        kwargs["event_hooks"] = hooks
        if token:
            return _http_client_no_redirects(**kwargs)
        return HttpxAsyncClient(**kwargs)
    return StreamableHttpTransport(
        source["url"], **({"headers": {"Authorization": f"Bearer {token}"}} if token else {}),
        httpx_client_factory=client_factory if response_hook is not None else _http_client_no_redirects,
    )

def execution_row(connect, tool_id, profile):
    with closing(connect()) as db:
        return db.execute("SELECT t.*,s.kind,s.url,s.enabled,s.auth_type,s.auth_secret,s.http_get_tools,"
                         "s.status AS source_status,s.revision AS source_revision,"
                         "EXISTS(SELECT 1 FROM host_deployments hd WHERE hd.source_id=s.id) AS host_owned,"
                         "parent.observed AS parent_observed" + _EXECUTABLE_JOINS +
                         "WHERE " + _EXECUTABLE_FILTER + " AND g.profile=? AND t.id=?",
                         (profile, tool_id)).fetchone()

async def execute(tool_id, profile, arguments, *, read_only=False, lookup, control,
                  upstream_transport, record_health, admission):
    row = await asyncio.to_thread(lookup, tool_id, profile)
    if row is None:
        raise RegistryAccessDenied("Tool is unavailable for this access profile")
    if row["host_owned"]:
        async with admission.admit_call(row, tool_id, profile, lookup) as current:
            return await _execute_row(current, profile, arguments, read_only=read_only,
                                      control=control, upstream_transport=upstream_transport,
                                      record_health=record_health)
    return await _execute_row(row, profile, arguments, read_only=read_only,
                              control=control, upstream_transport=upstream_transport,
                              record_health=record_health)


async def _execute_row(row, profile, arguments, *, read_only, control,
                       upstream_transport, record_health):
    if read_only and not row_read_only(dict(row)):
        raise RegistryAccessDenied("Tool is no longer explicitly read-only")
    # Health is diagnostic, not an authorization gate: attempt the actual
    # upstream call even after a cached failure. Grants, review and enabled
    # validation above remain fail-closed.
    validate_instance(arguments, json.loads(row["input_schema"]))
    arguments = {**arguments, **json.loads(row["fixed_args"])}
    observed = row["parent_observed"] if row["parent_id"] else row["observed"]
    validate_instance(arguments, json.loads(observed)["inputSchema"])
    if row["kind"] == "control":
        token = CONTROL_ACTOR.set("control:" + profile)
        try:
            return await control.call_tool(row["upstream_name"], arguments)
        finally:
            CONTROL_ACTOR.reset(token)
    source = {"id": row["source_id"], "url": row["url"], "revision": row["source_revision"],
              "auth_type": row["auth_type"], "auth_secret": row["auth_secret"]}
    observed, hook = capture_rate_limit()
    responded = False
    try:
        if row["kind"] == "http-get":
            protect_url(source["url"])
            token = decrypt_token(source["auth_secret"]) if source["auth_type"] == "bearer" else None
            if token:
                protect_secret(token)
            result = await rest_adapter.invoke(
                source["url"], json.loads(row["http_get_tools"]),
                row["upstream_name"], arguments, token)
            responded = True
        else:
            transport = upstream_transport(source, response_hook=hook)
            async with Client(transport, timeout=60, init_timeout=5) as client:
                result = await client.call_tool(row["upstream_name"], arguments, raise_on_error=False)
                responded = True
    except Exception as exc:
        if not responded:
            status, error, retry_at = failure_health(exc, observed)
            await _record_call_health(record_health, source, status, error, retry_at)
            raise
        # Response was already obtained: a disconnect/cleanup timeout must
        # not reclassify the server as down or retry a state-changing tool.
    await _record_call_health(record_health, source, "online")
    # SQLite may contain the JSON literal "null" rather than SQL NULL.
    # Decode before checking: "null" is a truthy string but not a JSON Schema.
    output_schema = json.loads(row["output_schema"]) if row["output_schema"] is not None else None
    if output_schema is not None and result.structured_content is not None and not result.is_error:
        validate_instance(result.structured_content, output_schema)
    # The upstream result carries protocol metadata for its own server.
    # Reusing that raw MCP envelope inside our server can fail response
    # validation (and would expose upstream implementation details). The
    # gateway returns the content and error state under its own envelope.
    return ToolResult(content=result.content,
                      structured_content=result.structured_content,
                      is_error=result.is_error)

