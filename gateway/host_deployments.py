"""Registry-owned deployment identity, gate and authoritative commit marker.

Internal trusted executor API. Registry may explicitly remove an empty
reservation after checking the Host journal. Actual process admission/drain
and verified recovery are the responsibility of the Gateway operation executor.
"""
import ipaddress
import re
import socket
from contextlib import closing
from urllib.parse import unquote, urlsplit

from .registry_errors import RegistryError, RegistryConflict

SCHEMA = """
CREATE TABLE host_deployments (
    source_id TEXT PRIMARY KEY REFERENCES sources(id),
    port INTEGER NOT NULL UNIQUE CHECK(port BETWEEN 8100 AND 8999),
    http_path TEXT NOT NULL,
    gate_closed INTEGER NOT NULL DEFAULT 1 CHECK(gate_closed IN (0,1)),
    generation INTEGER NOT NULL DEFAULT 0,
    operation_id TEXT,
    candidate_version TEXT,
    committed_generation INTEGER,
    committed_version TEXT,
    committed_operation TEXT,
    saved_enabled INTEGER CHECK(saved_enabled IN (0,1))
)
"""

# The Installer reserves these names and the address for the managed Host.
# Do not resolve external DNS or turn this into a general SSRF policy.
def reserved_endpoint(url):
    if not url:
        return False
    try:
        host = unquote(urlsplit(url).hostname or "").lower().rstrip(".")
        # Docker DNS also resolves aliases qualified with the connected network.
        if host.removesuffix(".switchboard-mcp-host") in {
                "mcp-host", "mcp_host", "agent-switchboard-mcp_host-1"}:
            return True
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            # Linux also accepts shortened, integer and hexadecimal IPv4.
            address = ipaddress.IPv4Address(socket.inet_aton(host))
        return str(getattr(address, "ipv4_mapped", None) or address) == "10.253.240.2"
    except (ValueError, OSError):
        return False


def require_ordinary_endpoint(url):
    if reserved_endpoint(url):
        raise RegistryConflict("MCP Host endpoint namespace is reserved")


# Query in a transaction with the source mutation. The FK is intentionally
# not cascading: source and deployment are deleted in the same transaction.
def find_owned_source(db, source_id):
    return db.execute("SELECT * FROM host_deployments WHERE source_id=?", (source_id,)).fetchone()


def is_empty_reservation(row):
    """No committed process, unfinished cutover or admitted calls.

    This is necessary but not sufficient for deletion: the journal also owns
    pending approvals and prepared candidates before cutover.
    """
    return (row["gate_closed"] == 1 and row["committed_version"] is None
            and row["candidate_version"] is None
            and row["operation_id"] == row["committed_operation"])


def next_source_revision(db, source_id):
    """Fence stale discovery/dispatch when a deleted source ID is reused."""
    row = db.execute("SELECT before_json FROM audit WHERE action='source_delete' AND target=? "
                     "ORDER BY id DESC LIMIT 1", (source_id,)).fetchone()
    if row is None:
        return 0
    import json
    return json.loads(row["before_json"])["revision"] + 1


def reserve_source(connect, source_id, http_path):
    if (not isinstance(source_id, str) or not re.fullmatch(r"[a-z][a-z0-9]{0,31}", source_id)
            or source_id in ("local", "switchboard")
            or not isinstance(http_path, str) or not re.fullmatch(r"/[A-Za-z0-9_/-]+", http_path)
            or "//" in http_path):
        raise RegistryError("Invalid owned Host endpoint")
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = find_owned_source(db, source_id)
        if row is not None:
            if row["http_path"] != http_path:
                raise RegistryConflict("Owned Host endpoint path cannot change")
            return dict(row)
        if db.execute("SELECT 1 FROM sources WHERE id=?", (source_id,)).fetchone():
            raise RegistryConflict("Host identity conflicts with an existing source")
        if db.execute("SELECT 1 FROM sources s WHERE host_endpoint_reserved(s.url) "
                      "AND NOT EXISTS (SELECT 1 FROM host_deployments hd WHERE hd.source_id=s.id)").fetchone():
            raise RegistryConflict("Remove or rebind ordinary sources using the MCP Host endpoint namespace")
        used = {r[0] for r in db.execute("SELECT port FROM host_deployments")}
        port = next((p for p in range(8100, 9000) if p not in used), None)
        if port is None:
            raise RegistryError("No free Host port")
        endpoint = f"http://mcp-host:{port}{http_path}"
        db.execute("INSERT INTO sources(id,kind,url,auth_type,trusted,revision) VALUES(?,'http',?,'none',0,?)",
                   (source_id, endpoint, next_source_revision(db, source_id)))
        db.execute("INSERT INTO host_deployments(source_id,port,http_path) VALUES(?,?,?)",
                   (source_id, port, http_path))
        return dict(find_owned_source(db, source_id))


def get_deployment(connect, source_id):
    with closing(connect()) as db:
        row = find_owned_source(db, source_id)
        if row is None:
            raise RegistryError("Unknown owned Host source")
        return dict(row)


def begin_cutover(connect, source_id, operation_id, candidate_version):
    """Persist cutover intent and fence old ordinary discovery before swap."""
    if any(not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{32}", value)
           for value in (operation_id, candidate_version)):
        raise RegistryError("Invalid Host deployment identity")
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = find_owned_source(db, source_id)
        if row is None:
            raise RegistryError("Unknown owned Host source")
        if row["operation_id"] == operation_id:
            if row["candidate_version"] != candidate_version:
                raise RegistryConflict("Operation candidate changed")
            return dict(row)
        if row["operation_id"] is not None and row["operation_id"] != row["committed_operation"]:
            raise RegistryConflict("Previous Host deployment requires recovery")
        db.execute("UPDATE host_deployments SET gate_closed=1,generation=generation+1,"
                   "operation_id=?,candidate_version=? WHERE source_id=?",
                   (operation_id, candidate_version, source_id))
        db.execute("UPDATE sources SET revision=revision+1,refresh_requested=0 WHERE id=?", (source_id,))
        return dict(find_owned_source(db, source_id))


def matches_pending_candidate(row, deployment):
    return (row is not None and row["gate_closed"] == 1
            and row["generation"] == deployment["generation"]
            and row["operation_id"] == deployment["operation_id"]
            and row["candidate_version"] == deployment["version"]
            and row["committed_generation"] != row["generation"])


def commit_candidate_marker(db, source_id, deployment):
    """Called ONLY inside store_discovery's authoritative SQLite transaction."""
    row = find_owned_source(db, source_id)
    if row["saved_enabled"] is not None:
        db.execute("UPDATE sources SET enabled=? WHERE id=?", (row["saved_enabled"], source_id))
    db.execute("UPDATE host_deployments SET committed_generation=generation,"
               "committed_version=candidate_version,committed_operation=operation_id,saved_enabled=NULL "
               "WHERE source_id=?", (source_id,))


def open_committed_gate(connect, source_id, deployment):
    """Executor calls after independently verifying runtime and lifecycle intent."""
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = find_owned_source(db, source_id)
        if (row is None or row["generation"] != deployment["generation"]
                or row["committed_generation"] != deployment["generation"]
                or row["committed_operation"] != deployment["operation_id"]
                or row["committed_version"] != deployment["version"]):
            raise RegistryConflict("Host deployment has not been committed")
        db.execute("UPDATE host_deployments SET gate_closed=0 WHERE source_id=?", (source_id,))
        return dict(find_owned_source(db, source_id))


def owned_source_config(connect, source_id):
    """Narrow trusted discovery config, independent of operator enabled state."""
    with closing(connect()) as db:
        row = db.execute("SELECT s.* FROM sources s JOIN host_deployments hd ON hd.source_id=s.id "
                         "WHERE s.id=? AND s.kind='http' AND s.auth_type='none' AND s.trusted=0",
                         (source_id,)).fetchone()
        if row is None:
            raise RegistryError("Unknown or invalid owned Host source")
        return dict(row)


def matches_authoritative_restore(row, restore):
    return (row is not None and row["gate_closed"] == 1
            and row["generation"] == restore["generation"]
            and row["operation_id"] == restore["operation_id"]
            and row["committed_version"] is not None
            and row["committed_version"] == restore["version"])


def commit_restore(db, source_id, restore):
    """Complete verified rollback/recovery without rewriting the commit marker."""
    db.execute("UPDATE host_deployments SET operation_id=committed_operation,"
               "candidate_version=committed_version,gate_closed=0 WHERE source_id=?", (source_id,))


def abandon_uncommitted_install(connect, source_id, generation, operation_id):
    """Failed initial install, verified no process remains. Identity is retained."""
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = find_owned_source(db, source_id)
        if (row is None or row["generation"] != generation or row["operation_id"] != operation_id
                or row["committed_version"] is not None or not row["gate_closed"]):
            raise RegistryConflict("Host deployment changed during empty recovery")
        db.execute("UPDATE host_deployments SET operation_id=committed_operation,"
                   "candidate_version=NULL WHERE source_id=?", (source_id,))


def commit_uninstall(connect, source_id, deployment):
    """Legacy retirement marker (retained for compatibility tests only)."""
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = find_owned_source(db, source_id)
        if not matches_pending_candidate(row, deployment):
            raise RegistryConflict("Stale Host removal")
        enabled = db.execute("SELECT enabled FROM sources WHERE id=?", (source_id,)).fetchone()[0]
        db.execute("UPDATE sources SET enabled=0,refresh_requested=0,revision=revision+1 WHERE id=?", (source_id,))
        db.execute("UPDATE host_deployments SET committed_generation=generation,"
                   "committed_version=NULL,committed_operation=operation_id,candidate_version=NULL,"
                   "saved_enabled=? WHERE source_id=?", (enabled, source_id))


def list_deployments(connect):
    with closing(connect()) as db:
        return [dict(row) for row in db.execute("SELECT * FROM host_deployments ORDER BY source_id")]


def close_gate(connect, source_id):
    """Fence ordinary discovery and admissions before lifecycle/recovery work."""
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = find_owned_source(db, source_id)
        if row is None:
            raise RegistryError("Unknown owned Host source")
        if not row["gate_closed"]:
            db.execute("UPDATE host_deployments SET gate_closed=1 WHERE source_id=?", (source_id,))
            db.execute("UPDATE sources SET revision=revision+1,refresh_requested=0 WHERE id=?", (source_id,))
        return dict(find_owned_source(db, source_id))


def fence_physical_transition(connect):
    """Invalidate every in-flight publication, including already closed gates.

    Installer cannot take Gateway's process-local admission locks. The same
    SQLite writer boundary as catalog/marker publication gives it a durable
    ordering: either publication precedes this fence, or its generation is
    stale. Committed marker and operator policy are never rewritten.
    """
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("UPDATE host_deployments SET gate_closed=1,generation=generation+1")
        db.execute("UPDATE sources SET revision=revision+1,refresh_requested=0 "
                   "WHERE id IN (SELECT source_id FROM host_deployments)")
