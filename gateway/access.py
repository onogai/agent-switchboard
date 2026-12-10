"""Shared SQL authorization and effective presence predicates."""

# Keep listing, lookup, diagnostics and dispatch on the same fail-closed
# authorization predicate. Source IDs are arbitrary add-on instance names.
_EXECUTABLE_JOINS = (
    " FROM tools t JOIN sources s ON s.id=t.source_id "
    "LEFT JOIN tools parent ON parent.id=t.parent_id "
    "JOIN grants g ON g.tool_id=t.id "
    "JOIN profiles p ON p.id=g.profile "
)
# A variant has no independent upstream presence; its base is authoritative.
_EFFECTIVE_PRESENT = "CASE WHEN t.parent_id IS NULL THEN t.present ELSE COALESCE(parent.present,0) END"
_APPROVAL_FILTER = (
    "s.kind IN ('http','http-get','control') AND s.enabled=1 AND p.enabled=1 "
    "AND t.status='active' AND (t.parent_id IS NULL OR parent.status='active')"
)
_PRESENT_FILTER = _APPROVAL_FILTER + " AND (" + _EFFECTIVE_PRESENT + ")=1"
# Ordinary registrations in the reserved namespace are never executable,
# including retained aliases created by an earlier Core version.
_HOST_SOURCE_FILTER = (
    " AND NOT EXISTS (SELECT 1 FROM host_deployments hd WHERE hd.source_id=s.id AND hd.gate_closed=1)"
    " AND (NOT host_endpoint_reserved(s.url) OR EXISTS "
    "(SELECT 1 FROM host_deployments hd WHERE hd.source_id=s.id))"
)
_EXECUTABLE_FILTER = _PRESENT_FILTER + _HOST_SOURCE_FILTER
