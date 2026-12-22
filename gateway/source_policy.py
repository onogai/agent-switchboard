"""Provider-neutral naming and conservative MCP annotation defaults."""
from __future__ import annotations

import json

CATALOG_PREFIX = "sb_catalog_"


def public_name(source: str, upstream_name: str) -> str:
    if upstream_name.startswith(f"{source}_"):
        return upstream_name
    return f"{source}_{upstream_name}"


def annotations(value: dict | None) -> dict:
    return value or {
        "readOnlyHint": False,
        "destructiveHint": True,
        "openWorldHint": True,
    }


def explicitly_read_only(public, observed):
    """Both contracts must explicitly permit the read-only classification."""
    return all(isinstance(hints, dict) and hints.get("readOnlyHint") is True
               and hints.get("destructiveHint") is not True
               for hints in (public, observed))


def row_read_only(row):
    public = json.loads(row["annotations"] or "null")
    observed = json.loads(row.get("parent_observed") or row["observed"])
    return explicitly_read_only(public, observed.get("annotations"))


def effective_annotations(public, observed):
    """Project safety hints without promoting a stored independent contract."""
    public = public if isinstance(public, dict) else {}
    observed = observed if isinstance(observed, dict) else {}
    result = dict(public)
    for field, favorable in (("readOnlyHint", True), ("idempotentHint", True),
                              ("destructiveHint", False), ("openWorldHint", False)):
        if public.get(field) is favorable and observed.get(field) is favorable:
            result[field] = favorable
        elif public.get(field) is not favorable and public.get(field) is not None or (
                observed.get(field) is not favorable and observed.get(field) is not None):
            result[field] = not favorable
        else:
            result.pop(field, None)
    if result.get("readOnlyHint") is True and not explicitly_read_only(public, observed):
        result["readOnlyHint"] = False
    return result or None


def effects(annotation: dict) -> str:
    if explicitly_read_only(annotation, annotation):
        return "Retrieves data without intended external state changes."
    return "State-changing or unverified effect; review upstream behavior before granting access."

def sync_effects(current, previous_annotations, new_annotations):
    """Refresh generated prose only; preserve operator-written text."""
    return effects(new_annotations) if current == effects(previous_annotations) else current
