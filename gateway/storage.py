"""Registry SQLite lifecycle and retained-state upgrades."""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import sqlite3
import stat
from datetime import datetime, timezone
from contextlib import closing
from pathlib import Path

from .access import _EXECUTABLE_JOINS, _APPROVAL_FILTER, _PRESENT_FILTER, _EXECUTABLE_FILTER
from .host_deployments import SCHEMA as HOST_DEPLOYMENTS_SCHEMA, reserved_endpoint
from .registry_errors import RegistryError, RegistryAccessDenied
from .upstream_auth import UpstreamCredentialError, decrypt_token, encrypt_token
from .secret_store import load_oauth
from .contracts import _json

PROFILES = ("unattended", "interactive")
GATEWAY_SETTINGS_SCHEMA = """CREATE TABLE gateway_settings (
    id INTEGER PRIMARY KEY CHECK(id=1),
    protocol_debug_enabled INTEGER NOT NULL CHECK(protocol_debug_enabled IN (0,1))
)"""


def create_database(path):
    path = Path(path)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
    except OSError:
        raise RegistryError("Cannot create new Gateway registry; inspect existing state") from None


def profile_token_digest(token):
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        raise RegistryAccessDenied("Invalid private MCP credential")
    return hashlib.sha256(token.encode("ascii")).hexdigest()

def stored_profile_token(row):
    try:
        token = decrypt_token(row["private_token_ciphertext"])
        digest = profile_token_digest(token)
        if not isinstance(row["private_token_digest"], str) or not secrets.compare_digest(
                digest, row["private_token_digest"]):
            raise RegistryAccessDenied("Private MCP credential unavailable")
        return token
    except (UpstreamCredentialError, RegistryAccessDenied):
        raise RegistryAccessDenied("Private MCP credential unavailable") from None


class RegistryStorage:
    def __init__(self, path, activity_log):
        self.path = path
        self.activity_log = activity_log

    def require_database(self):
        try:
            info = self.path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) != 0o600):
                raise RegistryError("Gateway registry must be an owner-private regular file (0600)")
        except OSError:
            raise RegistryError("Gateway registry is missing or inaccessible") from None

    def connect(self):
        self.require_database()
        connection = sqlite3.connect(self.path.absolute().as_uri() + "?mode=rw", uri=True, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.create_function("host_endpoint_reserved", 1, reserved_endpoint, deterministic=True)
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=10000")
        return connection

    def initialize(self, private_unattended: bool):
        with closing(self.connect()) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE sources (
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL, url TEXT,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'pending', checked_at TEXT, error TEXT,
                    auth_type TEXT NOT NULL DEFAULT 'none', auth_secret TEXT,
                    revision INTEGER NOT NULL DEFAULT 0, label TEXT,
                    refresh_requested INTEGER NOT NULL DEFAULT 0, retry_after TEXT,
                    catalog_revision INTEGER,
                    discovery_mode TEXT NOT NULL DEFAULT 'direct',
                    instructions_override TEXT, upstream_instructions TEXT,
                    capability_description TEXT, http_get_tools TEXT, catalog_checked_at TEXT,
                    trusted INTEGER CHECK(trusted IN (0,1))
                );
                CREATE TABLE tools (
                    id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(id),
                    upstream_name TEXT NOT NULL, parent_id TEXT REFERENCES tools(id),
                    fixed_args TEXT NOT NULL DEFAULT '{}', public_name TEXT NOT NULL UNIQUE,
                    title TEXT, description TEXT NOT NULL DEFAULT '', effects TEXT NOT NULL DEFAULT '',
                    input_schema TEXT NOT NULL, output_schema TEXT,
                    annotations TEXT, meta TEXT, aliases TEXT NOT NULL DEFAULT '[]',
                    observed TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    status TEXT NOT NULL, seen_at TEXT,
                    pinned INTEGER NOT NULL DEFAULT 0, description_override TEXT,
                    follow_observed INTEGER NOT NULL DEFAULT 1,
                    present INTEGER NOT NULL DEFAULT 1 CHECK(present IN (0,1))
                );
                CREATE TABLE profiles (
                    id TEXT PRIMARY KEY, label TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    public_oauth_enabled INTEGER NOT NULL DEFAULT 1,
                    private_token_enabled INTEGER NOT NULL DEFAULT 0,
                    private_token_ciphertext TEXT, private_token_digest TEXT
                );
                CREATE UNIQUE INDEX profiles_private_token_digest
                    ON profiles(private_token_digest);
                CREATE TABLE grants (
                    tool_id TEXT NOT NULL REFERENCES tools(id) ON DELETE CASCADE,
                    profile TEXT NOT NULL, PRIMARY KEY(tool_id, profile)
                );
                CREATE TABLE audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL,
                    actor TEXT NOT NULL, action TEXT NOT NULL, target TEXT NOT NULL,
                    before_json TEXT, after_json TEXT
                );
                CREATE TABLE oauth_config (
                    id INTEGER PRIMARY KEY CHECK(id=1), public_origin TEXT NOT NULL,
                    client_id TEXT NOT NULL, allowed_email TEXT NOT NULL,
                    client_secret TEXT NOT NULL, signing_key TEXT NOT NULL
                );
                CREATE TABLE ingress_policy (
                    id INTEGER PRIMARY KEY CHECK(id=1), policy TEXT NOT NULL
                );
                CREATE TABLE addon_ui (
                    instance TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    url TEXT NOT NULL,
                    auth_secret TEXT
                );
                CREATE TABLE addon_sources (
                    source_id TEXT PRIMARY KEY REFERENCES sources(id) ON DELETE CASCADE,
                    instance TEXT NOT NULL UNIQUE,
                    addon_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    mcp_url TEXT NOT NULL,
                    icon TEXT
                );
            """)
            db.execute(HOST_DEPLOYMENTS_SCHEMA)
            db.execute(GATEWAY_SETTINGS_SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO profiles(id,label,enabled) "
                       "VALUES('interactive','Interactive',1)")
            if private_unattended:
                token = secrets.token_urlsafe(32)
                try:
                    ciphertext = encrypt_token(token)
                except UpstreamCredentialError:
                    raise RegistryError("Cannot initialize private MCP credential") from None
                db.execute("INSERT INTO profiles(id,label,enabled,public_oauth_enabled,"
                           "private_token_enabled,private_token_ciphertext,private_token_digest) "
                           "VALUES('unattended','Unattended',1,0,1,?,?)",
                           (ciphertext, profile_token_digest(token)))
            else:
                db.execute("INSERT INTO profiles(id,label,enabled) VALUES('unattended','Unattended',1)")

            db.execute("INSERT INTO sources(id,kind,auth_type) "
                       "VALUES('switchboard','control','none')")

    @staticmethod
    def _schema_state(db):
        """Recognize supported retained Registry schema boundaries."""
        tools = {row["name"] for row in db.execute("PRAGMA table_info(tools)")}
        sources = {row["name"] for row in db.execute("PRAGMA table_info(sources)")}
        calls = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tool_calls'").fetchone()
        old_tools = set("id source_id upstream_name parent_id fixed_args public_name title description effects input_schema output_schema annotations meta aliases observed fingerprint status seen_at pinned description_override follow_observed".split())
        old_sources = set("id kind url enabled status checked_at error auth_type auth_secret revision label refresh_requested retry_after catalog_revision discovery_mode instructions_override upstream_instructions capability_description http_get_tools catalog_checked_at".split())
        if calls and tools == old_tools and sources == old_sources:
            return "legacy"
        if not calls and tools == old_tools | {"present"} and sources == old_sources | {"trusted"}:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='host_deployments'").fetchone():
                return "pre-host"
            return ("current" if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                            "AND name='gateway_settings'").fetchone() else "pre-settings")
        raise RegistryError("Unsupported Gateway registry schema; inspect retained state")

    def _validate_db(self, db, *, legacy=False, pre_host=False):
        if [tuple(row) for row in db.execute("PRAGMA quick_check")] != [("ok",)]:
            raise RegistryError("Gateway registry integrity check failed")
        # Compile the critical dispatch query against the retained schema,
        # including empty catalogs. Do not maintain a second full schema.
        db.execute("SELECT t.id,t.public_name,t.input_schema,t.output_schema,t.fixed_args,"
                   "t.upstream_name,t.observed,s.id,s.url,s.auth_type,s.auth_secret,p.id"
                   + _EXECUTABLE_JOINS + " WHERE " + (_APPROVAL_FILTER if legacy else _PRESENT_FILTER if pre_host else _EXECUTABLE_FILTER) + " LIMIT 0")
        db.execute("SELECT id,refresh_requested,catalog_revision,revision" + ("" if legacy else ",trusted") + " FROM sources LIMIT 0")
        db.execute("SELECT id,label,enabled,public_oauth_enabled,private_token_enabled,"
                   "private_token_ciphertext,private_token_digest FROM profiles LIMIT 0")
        db.execute("SELECT instance,title,url,auth_secret FROM addon_ui LIMIT 0")
        db.execute("SELECT source_id,instance,addon_id,name,mcp_url,icon FROM addon_sources LIMIT 0")
        db.execute("SELECT id,at,actor,action,target,before_json,after_json FROM audit LIMIT 0")
        db.execute("SELECT id,policy FROM ingress_policy LIMIT 0")
        if legacy:
            self.activity_log.validate_schema(db)
        elif not pre_host:
            db.execute("SELECT source_id,port,http_path,gate_closed,generation,operation_id,candidate_version,"
                       "committed_generation,committed_version,committed_operation,saved_enabled FROM host_deployments LIMIT 0")
        if self._schema_state(db) == "current":
            db.execute("SELECT id,protocol_debug_enabled FROM gateway_settings LIMIT 0")
        system = db.execute("SELECT kind,auth_type,auth_secret FROM sources "
                            "WHERE id='switchboard'").fetchone()
        if system is None or tuple(system) != ("control", "none", None):
            raise RegistryError("Gateway registry control source is missing or invalid")
        profiles = list(db.execute("SELECT * FROM profiles"))
        if not set(PROFILES) <= {row["id"] for row in profiles}:
            raise RegistryError("Gateway registry required profile is missing")
        for row in profiles:
            if any(row[field] not in (0, 1) for field in
                   ("enabled", "public_oauth_enabled", "private_token_enabled")):
                raise RegistryError("Gateway registry profile flags are invalid")
            if (row["private_token_enabled"] or row["private_token_ciphertext"] is not None
                    or row["private_token_digest"] is not None):
                stored_profile_token(row)
        for row in db.execute("SELECT auth_type,auth_secret FROM sources"):
            if row["auth_type"] not in ("none", "bearer") or (
                    (row["auth_type"] == "bearer") != (row["auth_secret"] is not None)):
                raise RegistryError("Gateway registry upstream credential state is invalid")
            if row["auth_secret"] is not None:
                decrypt_token(row["auth_secret"])
        for row in db.execute("SELECT auth_secret FROM addon_ui WHERE auth_secret IS NOT NULL"):
            decrypt_token(row[0])
        load_oauth(db)

    def validate(self):
        """Deployment/startup integrity check; never seed, repair, or rotate."""
        try:
            with closing(self.connect()) as db, db:
                db.execute("BEGIN")
                if self._schema_state(db) != "current":
                    raise RegistryError("Retained Registry requires explicit install/up upgrade")
                self._validate_db(db)
            self.activity_log.validate()
        except (sqlite3.Error, IndexError, TypeError, UpstreamCredentialError, RegistryAccessDenied):
            raise RegistryError("Gateway registry or encrypted credential validation failed") from None

    def upgrade_required(self):
        """Validate supported retained state without modifying either database."""
        try:
            with closing(self.connect()) as db, db:
                db.execute("BEGIN")
                state = self._schema_state(db)
                legacy = state == "legacy"
                self._validate_db(db, legacy=legacy, pre_host=state == "pre-host")
            if legacy:
                if self.activity_log.path.exists() or self.activity_log.path.is_symlink():
                    self.activity_log.validate(empty=True)
            else:
                self.activity_log.validate()
            return state != "current"
        except (sqlite3.Error, IndexError, TypeError, UpstreamCredentialError, RegistryAccessDenied):
            raise RegistryError("Gateway registry or encrypted credential validation failed") from None

    def upgrade(self):
        """Owner-local R1.1 cutover, with old Core and Manager stopped."""
        if not self.upgrade_required():
            return
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            state = self._schema_state(db)
            if state not in ("legacy", "pre-host", "pre-settings"):
                raise RegistryError("Registry schema changed during upgrade")
            self._validate_db(db, legacy=state == "legacy", pre_host=state == "pre-host")
            if state == "legacy":
                if not (self.activity_log.path.exists() or self.activity_log.path.is_symlink()):
                    self.activity_log.provision()
                self.activity_log.validate(empty=True)
                db.execute("ALTER TABLE tools ADD COLUMN present INTEGER NOT NULL DEFAULT 1 CHECK(present IN (0,1))")
                db.execute("ALTER TABLE sources ADD COLUMN trusted INTEGER CHECK(trusted IN (0,1))")
                db.execute("DROP TABLE tool_calls")
            # A legacy test/retained database can already contain the empty
            # extension table; do not overwrite any existing deployment data.
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='host_deployments'").fetchone():
                db.execute(HOST_DEPLOYMENTS_SCHEMA)
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='gateway_settings'").fetchone():
                db.execute(GATEWAY_SETTINGS_SCHEMA)
            self._validate_db(db)
        self.validate()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def audit(db, actor, action, target, before, after):
    db.execute("INSERT INTO audit(at,actor,action,target,before_json,after_json) "
               "VALUES(?,?,?,?,?,?)",
               (_now(), actor, action, target,
                _json(before) if before is not None else None,
                _json(after) if after is not None else None))

def validate_profiles(db, values):
    if not isinstance(values, list) or any(not isinstance(p, str) for p in values):
        raise RegistryError("Profiles must be a list of IDs")
    if len(set(values)) != len(values):
        raise RegistryError("Duplicate profile IDs")
    existing = {row[0] for row in db.execute("SELECT id FROM profiles")}
    if set(values) - existing:
        raise RegistryError("Unknown profile")

