"""Public contract management, approval, grants and restricted variants."""
from __future__ import annotations

import hashlib
import json
import re
from contextlib import closing

from . import source_policy
from .access import _EFFECTIVE_PRESENT, _EXECUTABLE_JOINS, _EXECUTABLE_FILTER
from .contracts import _json, _compatible, _SYNC_FIELDS, _matches_observed, public_contract, validate_contract, validate_instance
from .registry_errors import RegistryError, RegistryConflict
from .source_policy import CATALOG_PREFIX
from .storage import _now, audit, validate_profiles

NAME = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]{0,127}$")


def catalog_is_current(enabled, revision, catalog_revision):
    return enabled and catalog_revision == revision


def validate_observed(observed):
    validate_contract({key: observed.get(key) for _, key in _SYNC_FIELDS})


def executable_profile_map(db):
    result = {}
    for row in db.execute("SELECT t.id,g.profile" + _EXECUTABLE_JOINS +
                          "WHERE " + _EXECUTABLE_FILTER + " ORDER BY t.id,g.profile"):
        result.setdefault(row[0], []).append(row[1])
    return result


def approval_safety(row, adopt_observed):
    actual = json.loads(row["parent_observed"] or row["observed"]).get("annotations")
    public = actual if adopt_observed and not row["parent_id"] else json.loads(row["annotations"] or "null")
    hints = source_policy.effective_annotations(public, actual) or {}
    if source_policy.explicitly_read_only(public, actual):
        return "read_only"
    if hints.get("destructiveHint") is True:
        return "destructive"
    if hints.get("readOnlyHint") is False:
        return "state_changing"
    return "unknown"


def tool_record(row, grants, executable_profiles):
    item = dict(row)
    item["source_enabled"] = bool(row["source_enabled"])
    item["present"] = bool(item.pop("effective_present"))
    item["approval_status"] = row["status"]
    if not item["present"]:
        item["status"] = "missing"
    item["pinned"] = bool(row["pinned"])
    for field in ("input_schema", "output_schema", "annotations", "meta", "aliases", "observed", "fixed_args"):
        item[field] = json.loads(item[field]) if item[field] is not None else None
    item["grants"] = grants
    item["executable_profiles"] = executable_profiles
    observed = json.loads(item.pop("parent_observed") or "null") or item["observed"]
    if item["effects"] == source_policy.effects(item["annotations"] or {}):
        item["effective_effects"] = source_policy.effects(
            source_policy.effective_annotations(item["annotations"], observed.get("annotations")) or {})
    return item

def tools(connect):
    with closing(connect()) as db, db:
        db.execute("BEGIN")
        executable = executable_profile_map(db)
        grants = {}
        for grant in db.execute("SELECT tool_id,profile FROM grants ORDER BY tool_id,profile"):
            grants.setdefault(grant[0], []).append(grant[1])
        rows = db.execute("SELECT t.*,s.enabled AS source_enabled,s.status AS source_status,"
                          + _EFFECTIVE_PRESENT + " AS effective_present,parent.observed AS parent_observed "
                          "FROM tools t JOIN sources s ON s.id=t.source_id "
                          "LEFT JOIN tools parent ON parent.id=t.parent_id ORDER BY t.public_name")
        return [tool_record(row, grants.get(row["id"], []), executable.get(row["id"], []))
                for row in rows]

def set_tool(connect, tool_id, changes: dict, *, actor="admin"):
    allowed = {"public_name", "title", "description", "input_schema", "output_schema",
               "annotations", "meta", "aliases", "grants", "review", "effects", "pinned", "description_override"}
    if set(changes) - allowed:
        raise RegistryError("Unknown tool setting")
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT t.*," + _EFFECTIVE_PRESENT + " AS effective_present "
                         "FROM tools t LEFT JOIN tools parent ON parent.id=t.parent_id "
                         "WHERE t.id=?", (tool_id,)).fetchone()
        if row is None:
            raise RegistryError("Unknown tool")
        before = {key: row[key] for key in ("public_name", "title", "description", "effects",
                                            "input_schema", "output_schema", "annotations",
                                            "meta", "aliases", "status", "pinned", "description_override")}
        before["pinned"] = bool(before["pinned"])
        for field in ("input_schema", "output_schema", "annotations", "meta", "aliases"):
            before[field] = json.loads(before[field]) if before[field] is not None else None
        before["grants"] = [item[0] for item in db.execute(
            "SELECT profile FROM grants WHERE tool_id=? ORDER BY profile", (tool_id,))]
        name = changes.get("public_name", row["public_name"])
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise RegistryError("Invalid public tool name")
        aliases = changes.get("aliases", json.loads(row["aliases"]))
        if not isinstance(aliases, list) or any(not isinstance(x, str) or not NAME.fullmatch(x) for x in aliases):
            raise RegistryError("Invalid aliases")
        if len(set([name, *aliases])) != len(aliases) + 1:
            raise RegistryError("Duplicate alias")
        for public_name in [name, *aliases]:
            if public_name.startswith(CATALOG_PREFIX) and public_name not in [row["public_name"], *json.loads(row["aliases"])]:
                raise RegistryError("Reserved catalog tool name")
            for other in db.execute("SELECT id,public_name,aliases FROM tools WHERE id!=?", (tool_id,)):
                if public_name == other["public_name"] or public_name in json.loads(other["aliases"]):
                    raise RegistryError("Public tool name already in use")
        validate_contract({key: changes[field]
                           for field, key in (*_SYNC_FIELDS, ("meta", "meta"))
                           if field in changes})
        for field in ("title", "description", "effects"):
            if field in changes and changes[field] is not None and not isinstance(changes[field], str):
                raise RegistryError(f"{field} must be a string")
        if "description" in changes and changes["description"] is None:
            raise RegistryError("description must be a string")
        if "pinned" in changes and type(changes["pinned"]) is not bool:
            raise RegistryError("pinned must be boolean")
        override = changes.get("description_override", row["description_override"])
        if override is not None and (not isinstance(override, str) or len(override) > 20000):
            raise RegistryError("Description override must be a string of at most 20000 characters or null")
        grants = changes.get("grants")
        if grants is not None:
            validate_profiles(db, grants)
        if changes.get("review") is True and not row["effective_present"]:
            raise RegistryError("A missing upstream tool cannot be approved")
        values = {
            "follow_observed": row["follow_observed"],
            "public_name": name, "title": changes.get("title", row["title"]),
            "pinned": changes.get("pinned", bool(row["pinned"])), "description_override": override,
            "description": changes.get("description", row["description"]),
            "effects": changes.get("effects", row["effects"]),
            "input_schema": _json(changes["input_schema"]) if "input_schema" in changes else row["input_schema"],
            "output_schema": _json(changes["output_schema"]) if "output_schema" in changes else row["output_schema"],
            "annotations": _json(changes["annotations"]) if "annotations" in changes else row["annotations"],
            "meta": _json(changes["meta"]) if "meta" in changes else row["meta"],
            "aliases": _json(aliases),
            "status": "active" if changes.get("review") is True else row["status"],
        }
        if "annotations" in changes and "effects" not in changes:
            values["effects"] = source_policy.sync_effects(
                row["effects"], before["annotations"], changes["annotations"])
        if any(field in changes and _json(json.loads(values[field] or "null")) != _json(before[field])
               for field, _ in _SYNC_FIELDS):
            values["follow_observed"] = int(row["follow_observed"] and not row["parent_id"] and
                _matches_observed(values, json.loads(row["observed"])))
        if changes.get("review") is True and not row["parent_id"]:
            source = db.execute(
                "SELECT revision,catalog_revision,enabled FROM sources WHERE id=?",
                (row["source_id"],),
            ).fetchone()
            if not catalog_is_current(source["enabled"], source["revision"], source["catalog_revision"]):
                raise RegistryError("Refresh tools after the last upstream change before approving")
            approved = public_contract(values)
            observed = json.loads(row["observed"])
            validate_observed(observed)
            if not _compatible(approved, observed):
                raise RegistryError("Public contract is incompatible with the observed upstream; update it before approving")
        db.execute("UPDATE tools SET public_name=:public_name,title=:title,description=:description,effects=:effects,"
                   "input_schema=:input_schema,output_schema=:output_schema,"
                   "annotations=:annotations,meta=:meta,aliases=:aliases,status=:status,"
                   "pinned=:pinned,description_override=:description_override,"
                   "follow_observed=:follow_observed WHERE id=:id",
                   {**values, "id": tool_id})
        if grants is not None:
            db.execute("DELETE FROM grants WHERE tool_id=?", (tool_id,))
            db.executemany("INSERT INTO grants(tool_id,profile) VALUES(?,?)",
                           [(tool_id, p) for p in sorted(set(grants))])
        after = {**values, "grants": grants if grants is not None else before["grants"]}
        for field in ("input_schema", "output_schema", "annotations", "meta", "aliases"):
            after[field] = json.loads(after[field]) if after[field] is not None else None
        audit(db, actor, "tool_set", tool_id, before, after)
    return next(item for item in tools(connect) if item["id"] == tool_id)


def set_grant(connect, tool_id, profile_id, enabled, *, actor="admin"):
    """Update exactly one profile/tool grant without read-modify-write races."""
    if type(enabled) is not bool:
        raise RegistryError("enabled must be boolean")
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        validate_profiles(db, [profile_id])
        tool = db.execute("SELECT id,status FROM tools WHERE id=?", (tool_id,)).fetchone()
        if tool is None:
            raise RegistryError("Unknown tool")
        previous = db.execute("SELECT 1 FROM grants WHERE tool_id=? AND profile=?",
                              (tool_id, profile_id)).fetchone() is not None
        if enabled:
            db.execute("INSERT OR IGNORE INTO grants(tool_id,profile) VALUES(?,?)",
                       (tool_id, profile_id))
        else:
            db.execute("DELETE FROM grants WHERE tool_id=? AND profile=?",
                       (tool_id, profile_id))
        if enabled != previous:
            audit(db, actor, "tool_grant", tool_id,
                        {"profile": profile_id, "enabled": previous},
                        {"profile": profile_id, "enabled": enabled})
        return {"tool_id": tool_id, "profile_id": profile_id,
                "enabled": enabled, "contract_status": tool["status"]}

def bulk_tools(connect, tool_ids, operation, profiles, *, expected_snapshot=None,
               confirm=False, adopt_observed=False, actor="admin", include_review_tool=False):
    """Preview or atomically apply a precisely selected set of tool mutations.

    The UI uses the same filtered IDs that it displays. The server never
    recalculates filters, never silently extends the selection, and refuses
    to act on a stale preview or a partially ineligible approval.
    """
    if (type(tool_ids) is not list or not 1 <= len(tool_ids) <= 2000 or
            any(not isinstance(i, str) or not i or len(i) > 256 for i in tool_ids)
            or len(set(tool_ids)) != len(tool_ids)):
        raise RegistryError("Select 1–2000 unique tool IDs")
    if not isinstance(operation, str) or operation not in {"approve", "assign", "revoke", "approve_assign"}:
        raise RegistryError("Unknown bulk operation")
    if (type(profiles) is not list or any(not isinstance(p, str) for p in profiles)
            or len(set(profiles)) != len(profiles)
            ):
        raise RegistryError("Invalid bulk profiles")
    if (operation in {"assign", "revoke", "approve_assign"}) != bool(profiles):
        raise RegistryError("Select profiles only for assign/revoke operations")
    if type(confirm) is not bool or type(adopt_observed) is not bool or type(include_review_tool) is not bool:
        raise RegistryError("Invalid bulk confirmation or upstream adoption")
    if adopt_observed and operation not in {"approve", "approve_assign"}:
        raise RegistryError("Adopting upstream contracts requires approval")
    if confirm and (not isinstance(expected_snapshot, str) or
                    not re.fullmatch(r"[0-9a-f]{64}", expected_snapshot)):
        raise RegistryError("Preview is required before bulk confirmation")

    ids = sorted(tool_ids)
    profile_set = set(profiles)
    approve = operation in {"approve", "approve_assign"}
    single_review = approve and len(ids) == 1
    if include_review_tool and (confirm or not single_review):
        raise RegistryError("Review details require a single approval preview")
    review_tool = None
    review_safety = None
    blocked = []
    changes = []
    states = []
    counts = {"requested": len(ids), "will_change": 0, "will_approve": 0,
              "will_assign": 0, "will_revoke": 0, "will_adopt": 0,
              "unchanged": 0, "blocked": 0}
    with closing(connect()) as db, db:
        validate_profiles(db, profiles)
        # Readers get a consistent snapshot; writers lock before validating.
        db.execute("BEGIN IMMEDIATE" if confirm else "BEGIN")
        for tool_id in ids:
            row = db.execute(
                "SELECT t.*,s.enabled AS source_enabled,s.status AS source_status,"
                "s.revision AS source_revision,s.catalog_revision AS catalog_revision,"
                + _EFFECTIVE_PRESENT + " AS effective_present,parent.observed AS parent_observed "
                "FROM tools t JOIN sources s ON s.id=t.source_id "
                "LEFT JOIN tools parent ON parent.id=t.parent_id WHERE t.id=?",
                (tool_id,),
            ).fetchone()
            if row is None:
                raise RegistryError(f"Unknown tool: {tool_id}")
            before_grants = sorted(r[0] for r in db.execute(
                "SELECT profile FROM grants WHERE tool_id=?", (tool_id,)))
            state = {key: row[key] for key in (
                "id", "source_id", "parent_id", "status", "source_enabled",
                "source_status", "source_revision", "catalog_revision",
                "input_schema", "output_schema",
                "annotations", "meta", "observed", "follow_observed", "effective_present",
            )}
            state["grants"] = before_grants
            if single_review:
                # Bind the displayed public metadata to the same snapshot
                # as the contract and grants. Preview/apply hash identical state.
                state.update({key: row[key] for key in ("public_name", "title", "description", "effects")})
                if row["parent_id"]:
                    state["parent_annotations"] = json.loads(row["parent_observed"] or "null").get("annotations")
            if include_review_tool:
                review_tool = tool_record(row, before_grants, executable_profile_map(db).get(tool_id, []))
                review_safety = approval_safety(row, adopt_observed)
            states.append(state)

            reason = None
            contract_fields = []
            observed_contract = None
            if approve and not row["effective_present"]:
                reason = "Tool is missing from upstream discovery"
            elif approve and (row["status"] != "active" or adopt_observed):
                if not catalog_is_current(row["source_enabled"], row["source_revision"], row["catalog_revision"]):
                    reason = "Refresh tools after the last upstream change before approving"
                elif row["parent_id"] and adopt_observed:
                    reason = "Restricted variants must be reviewed individually"
                elif not row["parent_id"]:
                    approved = public_contract(row)
                    observed_contract = json.loads(row["observed"])
                    if adopt_observed:
                        try:
                            validate_observed(observed_contract)
                        except (ValueError, KeyError, TypeError) as exc:
                            reason = f"Invalid observed upstream contract: {exc}"
                        if reason is None:
                            for public_key, upstream_key in (
                                ("inputSchema", "inputSchema"),
                                ("outputSchema", "outputSchema"),
                                ("annotations", "annotations"),
                            ):
                                if _json(approved[public_key]) != _json(observed_contract.get(upstream_key)):
                                    contract_fields.append(public_key)
                    else:
                        try:
                            validate_observed(observed_contract)
                            if not _compatible(approved, observed_contract):
                                reason = "Public contract differs from upstream; review individually"
                        except (ValueError, TypeError):
                            reason = "Invalid observed upstream contract"
            if reason:
                blocked.append({"id": tool_id, "reason": reason})
                continue

            after_status = "active" if approve and row["status"] == "review" else row["status"]
            after_grants = set(before_grants)
            if operation in {"assign", "approve_assign"}:
                after_grants.update(profile_set)
            elif operation == "revoke":
                after_grants.difference_update(profile_set)
            after_grants = sorted(after_grants)
            added = sorted(set(after_grants) - set(before_grants))
            removed = sorted(set(before_grants) - set(after_grants))
            status_changed = after_status != row["status"]
            resume_following = adopt_observed and not row["follow_observed"]
            if status_changed or added or removed or contract_fields or resume_following:
                change = {
                    "id": tool_id,
                    "before": {"status": row["status"], "grants": before_grants},
                    "after": {"status": after_status, "grants": after_grants},
                }
                if contract_fields or resume_following:
                    change["contract_fields"] = contract_fields
                    if resume_following:
                        change["follow_observed"] = True
                    # Schema values are read from the locked snapshot only on apply.
                    counts["will_adopt"] += 1
                changes.append(change)
                counts["will_approve"] += int(status_changed)
                counts["will_assign"] += len(added)
                counts["will_revoke"] += len(removed)
            else:
                counts["unchanged"] += 1

        counts["will_change"] = len(changes)
        counts["blocked"] = len(blocked)
        snapshot = hashlib.sha256(_json({
            "ids": ids, "operation": operation, "profiles": sorted(profile_set),
            "adopt_observed": adopt_observed, "state": states,
        }).encode("utf-8")).hexdigest()
        if confirm:
            if expected_snapshot != snapshot:
                raise RegistryConflict("Bulk preview is outdated. Refresh and confirm again.")
            if blocked:
                raise RegistryError(
                    f"Bulk approval blocked for {len(blocked)} tools; "
                    f"first: {blocked[0]['id']}: {blocked[0]['reason']}")
            for change in changes:
                tool_id = change["id"]
                if change.get("contract_fields") or change.get("follow_observed"):
                    current = db.execute("SELECT observed,annotations,effects FROM tools WHERE id=?", (tool_id,)).fetchone()
                    observed = json.loads(current["observed"])
                    effects = source_policy.sync_effects(
                        current["effects"], json.loads(current["annotations"] or "null"),
                        observed.get("annotations"))
                    db.execute(
                        "UPDATE tools SET input_schema=?,output_schema=?,annotations=?,effects=?,follow_observed=1 WHERE id=?",
                        (_json(observed["inputSchema"]), _json(observed.get("outputSchema")),
                         _json(observed.get("annotations")), effects, tool_id),
                    )
                if change["before"]["status"] != change["after"]["status"]:
                    db.execute("UPDATE tools SET status=? WHERE id=?",
                               (change["after"]["status"], tool_id))
                added = set(change["after"]["grants"]) - set(change["before"]["grants"])
                removed = set(change["before"]["grants"]) - set(change["after"]["grants"])
                db.executemany("INSERT OR IGNORE INTO grants(tool_id,profile) VALUES(?,?)",
                               [(tool_id, profile) for profile in sorted(added)])
                db.executemany("DELETE FROM grants WHERE tool_id=? AND profile=?",
                               [(tool_id, profile) for profile in sorted(removed)])
            if changes:
                audit(db, actor, "tools_bulk", "tools",
                            {"operation": operation, "profiles": sorted(profile_set),
                             "adopt_observed": adopt_observed,
                             "selected_ids": ids, "snapshot": snapshot},
                            {"changes": changes, "counts": counts})
    return {
        "operation": operation, "profiles": sorted(profile_set),
        "adopt_observed": adopt_observed,
        "snapshot": snapshot, "applied": confirm,
        "counts": counts, "blocked": blocked, "changes": changes,
        **({"review_tool": review_tool, "review_safety": review_safety} if include_review_tool else {}),
    }

def create_variant(connect, parent_id: str, *, public_name: str, description: str,
                   input_schema: dict, fixed_args: dict, actor="admin"):
    if not isinstance(public_name, str) or not NAME.fullmatch(public_name) or not isinstance(input_schema, dict) or input_schema.get("type") != "object":
        raise RegistryError("Invalid variant public contract")
    if public_name.startswith(CATALOG_PREFIX):
        raise RegistryError("Reserved catalog tool name")
    if not isinstance(description, str):
        raise RegistryError("Variant description must be a string")
    if not isinstance(fixed_args, dict):
        raise RegistryError("fixed_args must be an object")
    validate_contract({"inputSchema": input_schema})
    if set(fixed_args) & set(input_schema.get("properties", {})):
        raise RegistryError("A fixed parameter cannot also be public")
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        for existing in db.execute("SELECT public_name,aliases FROM tools"):
            if public_name == existing["public_name"] or public_name in json.loads(existing["aliases"]):
                raise RegistryError("Public tool name already in use")
        parent = db.execute("SELECT * FROM tools WHERE id=? AND parent_id IS NULL", (parent_id,)).fetchone()
        if parent is None:
            raise RegistryError("Unknown base tool")
        if not parent["present"]:
            raise RegistryError("Cannot create a variant under a missing upstream tool")
        observed = json.loads(parent["observed"])
        upstream_schema = observed["inputSchema"]
        if not set(fixed_args) <= set(upstream_schema.get("properties", {})):
            raise RegistryError("Fixed parameter is absent from the upstream schema")
        if not set(upstream_schema.get("required", [])) <= set(fixed_args) | set(input_schema.get("required", [])):
            raise RegistryError("Variant does not supply required upstream parameters")
        from jsonschema import ValidationError
        for key, value in fixed_args.items():
            try:
                validate_instance(value, upstream_schema["properties"][key])
            except ValidationError as exc:
                raise RegistryError(f"Invalid fixed parameter {key}: {exc.message}") from exc
        variant_id = parent_id + "@" + public_name
        db.execute("INSERT INTO tools(id,source_id,upstream_name,parent_id,fixed_args,"
                   "public_name,title,description,effects,input_schema,output_schema,annotations,"
                   "meta,observed,fingerprint,status,seen_at,follow_observed) "
                   "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)",
                   (variant_id, parent["source_id"], parent["upstream_name"], parent_id,
                    _json(fixed_args), public_name, public_name, description,
                    "Calls the upstream with fixed gateway parameters.",
                    _json(input_schema), parent["output_schema"], parent["annotations"],
                    parent["meta"], parent["observed"], parent["fingerprint"],
                    "active", _now()))
        audit(db, actor, "variant_create", variant_id, None,
                    {"parent_id": parent_id, "public_name": public_name,
                     "fixed_parameter_names": sorted(fixed_args)})
    return next(item for item in tools(connect) if item["id"] == variant_id)

