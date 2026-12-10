"""Retrieve upstream catalogs and reconcile the persistent public registry."""
from __future__ import annotations

import asyncio
import json
import re
import time
from contextlib import closing

from fastmcp import Client

from . import source_policy, rest_adapter, host_deployments
from .contracts import _json, _fingerprint, _compatible, _SYNC_FIELDS, public_contract, validate_contract
from .health_status import capture_rate_limit, failure_health
from .log_redaction import protect_url
from .registry_errors import RegistryError
from .source_policy import CATALOG_PREFIX
from .storage import _now, audit

UNSET = object()


def _available_name(db, candidate: str) -> str:
    """Choose a valid public name without overwriting another contract or alias."""
    base = re.sub(r"[^a-zA-Z0-9_]", "_", candidate)
    if not base or not base[0].isalpha():
        base = "tool_" + base
    if base.startswith(CATALOG_PREFIX):
        base = "tool_" + base
    base = base[:120]
    occupied = set()
    for row in db.execute("SELECT public_name,aliases FROM tools"):
        occupied.add(row["public_name"])
        occupied.update(json.loads(row["aliases"]))
    if base not in occupied:
        return base
    number = 2
    while f"{base}_{number}" in occupied:
        number += 1
    return f"{base}_{number}"


async def fetch_catalog(source, *, control, upstream_transport, response_hook=None):
    """Retrieve an authoritative complete catalog, without Registry writes."""
    tools_loaded = False
    upstream_instructions = UNSET
    if source.get("url"):
        protect_url(source["url"])
    if source["kind"] == "control":
        tools = [tool.to_mcp_tool().model_dump(by_alias=True, exclude_none=True)
                 for tool in await control.list_tools()]
    elif source["kind"] == "http-get":
        tools = rest_adapter.discover(source["url"], json.loads(source["http_get_tools"]))
    else:
        transport = upstream_transport(source, response_hook=response_hook)
        try:
            async with Client(transport, timeout=5, init_timeout=5) as client:
                # The SDK's automatic pagination may return a truncated
                # catalog at its page limit. Only a terminal page makes
                # this discovery authoritative.
                tools, cursor, seen_cursors = [], None, set()
                for _ in range(250):
                    page = (await client.list_tools_mcp(cursor=cursor)).model_dump(
                        by_alias=True, exclude_none=True)
                    tools.extend(page["tools"])
                    cursor = page.get("nextCursor")
                    if cursor is None:
                        tools_loaded = True
                        break
                    if cursor in seen_cursors:
                        raise RegistryError("Repeated upstream discovery cursor")
                    seen_cursors.add(cursor)
                if not tools_loaded:
                    raise RegistryError("Upstream discovery page limit reached")
                upstream_instructions = getattr(client, "instructions", UNSET)
                if upstream_instructions is UNSET:
                    init = getattr(client, "initialize_result", None)
                    if init is not None:
                        upstream_instructions = getattr(init, "instructions", None)
        except Exception:
            if not tools_loaded:
                raise
            # tools/list succeeded; an HTTP timeout on disconnect
            # must not invalidate the received catalog.
    return tools, upstream_instructions


async def refresh_source(source, *, control, upstream_transport, record_health, store_discovery):
    observed, hook = capture_rate_limit()
    try:
        tools, upstream_instructions = await fetch_catalog(
            source, control=control, upstream_transport=upstream_transport, response_hook=hook)
    except Exception as exc:
        status, error, retry_at = failure_health(exc, observed)
        await asyncio.to_thread(record_health, source, status, error, retry_at, actor="discovery")
        return
    await asyncio.to_thread(store_discovery, source, tools,
                            upstream_instructions=upstream_instructions)

def store_discovery(connect, source, tools, *, upstream_instructions=UNSET, deployment=None, restore=None, deadline=None):
    source_id = source["id"]
    seen = set()
    with closing(connect()) as db, db:
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Host reconciliation deadline exceeded")
            db.execute(f"PRAGMA busy_timeout={max(1, min(10000, int(remaining*1000)))}")
            db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        db.execute("BEGIN IMMEDIATE")
        current = db.execute("SELECT revision,enabled,trusted,url FROM sources WHERE id=?", (source_id,)).fetchone()
        if current is None:
            return False
        owned = host_deployments.find_owned_source(db, source_id)
        if deployment is not None and restore is not None:
            raise RegistryError("Conflicting deployment discovery modes")
        if restore is not None:
            if not host_deployments.matches_authoritative_restore(owned, restore) or current["trusted"] != 0:
                return False
        elif deployment is not None:
            # Only the trusted executor supplies the current candidate identity.
            # Operator enabled state is independent of deployment discovery.
            if not host_deployments.matches_pending_candidate(owned, deployment) or current["trusted"] != 0:
                return False
        elif (not current["enabled"]
              or (owned is None and host_deployments.reserved_endpoint(current["url"]))
              or ("revision" in source and current["revision"] != source["revision"])
              or (owned is not None and (owned["gate_closed"] or "revision" not in source))):
            # Ordinary discovery cannot publish a gated candidate, even if it
            # started before cutover. Owned ordinary observations require revision.
            return False
        for tool in tools:
            upstream_name = tool["name"]
            tool_id = f"{source_id}/{upstream_name}"
            seen.add(tool_id)
            observed = {
                "inputSchema": tool["inputSchema"],
                "outputSchema": tool.get("outputSchema"),
                "annotations": (source_policy.annotations(tool.get("annotations"))
                                if tool.get("annotations") is None or isinstance(tool.get("annotations"), dict)
                                else tool["annotations"]),
                "meta": tool.get("_meta"),
                "description": tool.get("description") or "",
                "title": tool.get("title"),
            }
            fingerprint = _fingerprint(observed)
            row = db.execute("SELECT * FROM tools WHERE id=?", (tool_id,)).fetchone()
            if row is None:
                public_name = _available_name(
                    db, source_policy.public_name(source_id, upstream_name))
                status = "review"
                db.execute("INSERT INTO tools(id,source_id,upstream_name,public_name,title,description,effects,"
                           "input_schema,output_schema,annotations,meta,observed,fingerprint,status,seen_at) "
                           "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           (tool_id, source_id, upstream_name, public_name,
                            observed["title"], observed["description"],
                            source_policy.effects(observed["annotations"]),
                            _json(observed["inputSchema"]), _json(observed["outputSchema"]),
                            _json(observed["annotations"]), _json(tool.get("_meta")),
                            _json(observed), fingerprint, status, _now()))
                audit(db, "discovery", "tool_new", tool_id, None,
                            {"status": status, "public_name": public_name})
            else:
                prior = public_contract(row)
                status = row["status"]
                if status == "active":
                    try:
                        # Validate before compatibility, including custom contracts.
                        validate_contract({**{key: observed.get(key) for _, key in _SYNC_FIELDS},
                                           "annotations": tool.get("annotations")})
                    except (ValueError, TypeError):
                        status = "review"
                    else:
                        trusted = bool(current["trusted"])
                        if not trusted and not _compatible(prior, observed):
                            status = "review"
                        elif row["follow_observed"]:
                            fields = _SYNC_FIELDS if trusted else _SYNC_FIELDS[:2]
                            updates = {field: _json(observed.get(key)) for field, key in fields
                                       if _json(prior[key]) != _json(observed.get(key))}
                            if updates:
                                if "annotations" in updates:
                                    effects = source_policy.sync_effects(
                                        row["effects"], prior["annotations"], observed["annotations"])
                                    if effects != row["effects"]:
                                        updates["effects"] = effects
                                db.execute("UPDATE tools SET " + ",".join(f"{field}=?" for field in updates)
                                           + " WHERE id=?", (*updates.values(), tool_id))
                                audit(db, "discovery", "tool_contract_sync", tool_id,
                                            {"fingerprint": row["fingerprint"]},
                                            {"fingerprint": fingerprint, "fields": list(updates)})
                db.execute("UPDATE tools SET observed=?,fingerprint=?,status=?,seen_at=?,present=1 WHERE id=?",
                           (_json(observed), fingerprint, status, _now(), tool_id))
                if not row["present"]:
                    audit(db, "discovery", "tool_presence", tool_id,
                                {"present": False}, {"present": True})
                if status != row["status"]:
                    audit(db, "discovery", "tool_status", tool_id,
                                {"status": row["status"]}, {"status": status})
        # Only a successfully received, current catalog establishes absence.
        # Preserve identity, approval, grants and operator configuration.
        disappeared = [row["id"] for row in db.execute(
            "SELECT id FROM tools WHERE source_id=? AND parent_id IS NULL AND present=1", (source_id,))
            if row["id"] not in seen]
        for tool_id in disappeared:
            db.execute("UPDATE tools SET present=0 WHERE id=?", (tool_id,))
            audit(db, "discovery", "tool_presence", tool_id,
                        {"present": True}, {"present": False})
        if upstream_instructions is not UNSET:
            db.execute("UPDATE sources SET upstream_instructions=? WHERE id=?",
                       (upstream_instructions if isinstance(upstream_instructions, str) else None, source_id))
        if source.get("kind") == "http-get":
            db.execute("UPDATE sources SET refresh_requested=0,"
                       "catalog_checked_at=?,catalog_revision=revision WHERE id=?",
                       (_now(), source_id))
        else:
            db.execute("UPDATE sources SET status='online',checked_at=?,error=NULL,"
                       "retry_after=NULL,refresh_requested=0,"
                       "catalog_checked_at=?,catalog_revision=revision WHERE id=?",
                       (_now(), _now(), source_id))
        if deployment is not None:
            host_deployments.commit_candidate_marker(db, source_id, deployment)
        elif restore is not None:
            host_deployments.commit_restore(db, source_id, restore)
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("Host reconciliation deadline exceeded")
    return True

