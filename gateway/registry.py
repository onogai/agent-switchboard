"""Persistent public tool contracts and profile-aware MCP dispatch.

The registry owns the public catalog. Upstream discovery is evidence about an
implementation, never an instruction to publish a new public tool.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import sqlite3
import time
from contextlib import ExitStack, closing, nullcontext
from pathlib import Path
from urllib.parse import urlsplit

from fastmcp import FastMCP

from . import rest_adapter, catalog, tool_management, discovery, dispatch, host_deployments
from .catalog import RegistryProvider
from .source_policy import CATALOG_PREFIX
from .addon_icon import validate_icon_data_uri
from .upstream_auth import UpstreamCredentialError, decrypt_token, encrypt_token
from .secret_store import load_oauth, save_oauth
from .control_tools import register_control_tools
from .registry_errors import RegistryError, RegistryAccessDenied, RegistryConflict
from .host_admission import HostAdmission
from .host_operations import OperationError, OperationStore
from .activity import Activity, TASK_ID
from .contracts import _json, _compatible  # Retain the existing compatibility import.
from .upstream_config import ConfigError, validate_url
from .access import _EXECUTABLE_JOINS, _EXECUTABLE_FILTER, _HOST_SOURCE_FILTER
from .storage import (RegistryStorage, PROFILES, create_database, profile_token_digest,
                      stored_profile_token, _now, audit)


PROFILE_ID = re.compile(r"^[a-z][a-z0-9-]{0,47}$")
_UNSET = object()


DEFAULT_DB = Path(os.environ.get("GATEWAY_DB_PATH") or
                  Path(os.environ.get("XDG_DATA_HOME", "/home/ubuntu")) / "gateway.sqlite3")

class Registry:
    def __init__(self, path: Path | None = None):
        # Resolve the default at construction time; test and local entrypoints can
        # set their environment after importing the registry module.
        self.path = path or Path(os.environ.get("GATEWAY_DB_PATH") or
                                 Path(os.environ.get("XDG_DATA_HOME", "/home/ubuntu")) / "gateway.sqlite3")
        self.activity_log = Activity(self.path.with_name("activity.sqlite3"))
        self.storage = RegistryStorage(self.path, self.activity_log)
        self.storage.require_database()
        self.host_admission = HostAdmission(self._connect)
        self.control = FastMCP("Switchboard Control")
        register_control_tools(self.control, self)

    @classmethod
    def provision(cls, path: Path, *, private_unattended: bool = True):
        """Create a new Registry only; callers cannot repair an existing DB."""
        path = Path(path)
        create_database(path)
        registry = cls(path)
        registry.storage.initialize(private_unattended)
        registry.activity_log.provision()
        registry.validate()
        return registry

    def _connect(self):
        return self.storage.connect()

    def validate(self):
        return self.storage.validate()

    def upgrade_required(self):
        return self.storage.upgrade_required()

    def upgrade(self):
        return self.storage.upgrade()

    def oauth_config(self):
        with closing(self._connect()) as db:
            return load_oauth(db)

    def oauth_settings(self):
        config = self.oauth_config()
        return config.public_settings() if config else {"configured": False,
            "public_origin": "", "client_id": "", "allowed_email": "",
            "client_secret_configured": False}

    def set_oauth(self, value, *, actor="admin"):
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old, config = save_oauth(db, value)
            result = config.public_settings()
            audit(db, actor, "oauth_config", "core", old.public_settings() if old else None, result)
        return result

    def ingress_policy(self):
        from .ingress import read_policy, DEFAULT_POLICY
        value = read_policy(self.path)
        return {"policy": value if value is not None else DEFAULT_POLICY,
                "configured": value is not None}

    def set_ingress_policy(self, value):
        from .ingress import validate_policy
        value = validate_policy(value)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT policy FROM ingress_policy WHERE id=1").fetchone()
            before = json.loads(row[0]) if row else None
            db.execute("INSERT INTO ingress_policy(id,policy) VALUES(1,?) "
                       "ON CONFLICT(id) DO UPDATE SET policy=excluded.policy", (_json(value),))
            audit(db, "manager", "ingress_policy", "core", before, value)
        return {"policy": value, "configured": True}

    def profile_enabled(self, profile_id):
        if not isinstance(profile_id, str) or not PROFILE_ID.fullmatch(profile_id):
            return False
        with self._connect() as db:
            return db.execute("SELECT 1 FROM profiles WHERE id=? AND enabled=1",
                              (profile_id,)).fetchone() is not None

    @staticmethod
    def _profile_record(row):
        # Explicit projection: credentials must never reach profile responses
        # (including Control MCP) or before/after audit snapshots.
        return {"id": row["id"], "label": row["label"],
                "enabled": bool(row["enabled"]),
                "public_oauth_enabled": bool(row["public_oauth_enabled"]),
                "private_token_enabled": bool(row["private_token_enabled"])}

    def profiles(self):
        with self._connect() as db:
            return [self._profile_record(row) for row in db.execute(
                "SELECT id,label,enabled,public_oauth_enabled,private_token_enabled "
                "FROM profiles ORDER BY id")]

    def profile_oauth_enabled(self, profile_id):
        if not isinstance(profile_id, str) or not PROFILE_ID.fullmatch(profile_id):
            return False
        with closing(self._connect()) as db:
            return db.execute(
                "SELECT 1 FROM profiles WHERE id=? AND enabled=1 AND public_oauth_enabled=1",
                (profile_id,)).fetchone() is not None

    def authenticate_private_token(self, token):
        """Resolve the current active profile, never a caller-selected profile.

        The digest lookup is indexed; verifying encrypted storage also fails
        closed if the master key is unavailable or the record is inconsistent.
        """
        digest = profile_token_digest(token)
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT id,private_token_digest,private_token_ciphertext FROM profiles "
                "WHERE private_token_digest=? AND enabled=1 AND private_token_enabled=1",
                (digest,)).fetchone()
            if row is None or not secrets.compare_digest(stored_profile_token(row), token):
                raise RegistryAccessDenied("Invalid private MCP credential")
            return row["id"]

    def private_profile_token(self, profile_id):
        """Host-local administrative retrieval only; never expose via MCP/HTTP."""
        return read_private_profile_token(profile_id, path=self.path)

    def create_profile(self, profile_id, label, *, actor="admin"):
        if not isinstance(profile_id, str) or not PROFILE_ID.fullmatch(profile_id):
            raise RegistryError("Invalid profile ID")
        if not isinstance(label, str) or not 1 <= len(label.strip()) <= 100:
            raise RegistryError("Profile label must be 1-100 characters")
        with self._connect() as db:
            if db.execute("SELECT 1 FROM profiles WHERE id=?", (profile_id,)).fetchone():
                raise RegistryConflict("Profile already exists")
            db.execute("INSERT INTO profiles(id,label,enabled) VALUES(?,?,1)", (profile_id, label.strip()))
            after = self._profile_record(db.execute("SELECT * FROM profiles WHERE id=?", (profile_id,)).fetchone())
            audit(db, actor, "profile_create", profile_id, None, after)
        return after

    def set_profile(self, profile_id, *, label=None, enabled=None,
                    public_oauth_enabled=None, private_token_enabled=None, actor="admin"):
        for field, value in (("enabled", enabled), ("public_oauth_enabled", public_oauth_enabled),
                             ("private_token_enabled", private_token_enabled)):
            if value is not None and type(value) is not bool:
                raise RegistryError(f"{field} must be boolean")
        if label is not None and (not isinstance(label, str) or not 1 <= len(label.strip()) <= 100):
            raise RegistryError("Profile label must be 1-100 characters")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM profiles WHERE id=?", (profile_id,)).fetchone()
            if row is None:
                raise RegistryError("Unknown profile")
            before = self._profile_record(row)
            ciphertext, digest = row["private_token_ciphertext"], row["private_token_digest"]
            if private_token_enabled is True:
                if ciphertext is None and digest is None and not row["private_token_enabled"]:
                    token = secrets.token_urlsafe(32)
                    try:
                        ciphertext = encrypt_token(token)
                    except UpstreamCredentialError:
                        raise RegistryError("Cannot initialize private MCP credential") from None
                    digest = profile_token_digest(token)
                else:
                    # Never silently replace an existing or inconsistent credential.
                    stored_profile_token(row)
            db.execute("UPDATE profiles SET label=?,enabled=?,public_oauth_enabled=?,"
                       "private_token_enabled=?,private_token_ciphertext=?,private_token_digest=? WHERE id=?",
                       (label.strip() if label is not None else row["label"],
                        int(enabled) if enabled is not None else row["enabled"],
                        int(public_oauth_enabled) if public_oauth_enabled is not None else row["public_oauth_enabled"],
                        int(private_token_enabled) if private_token_enabled is not None else row["private_token_enabled"],
                        ciphertext, digest, profile_id))
            after = self._profile_record(db.execute("SELECT * FROM profiles WHERE id=?", (profile_id,)).fetchone())
            audit(db, actor, "profile_set", profile_id, before, after)
        return after

    def delete_profile(self, profile_id, *, actor="admin"):
        if profile_id in PROFILES:
            raise RegistryError("Legacy profile endpoints cannot be deleted")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM profiles WHERE id=?", (profile_id,)).fetchone()
            if row is None:
                raise RegistryError("Unknown profile")
            count = db.execute("SELECT COUNT(*) FROM grants WHERE profile=?", (profile_id,)).fetchone()[0]
            db.execute("DELETE FROM grants WHERE profile=?", (profile_id,))
            db.execute("DELETE FROM profiles WHERE id=?", (profile_id,))
            audit(db, actor, "profile_delete", profile_id,
                        {**self._profile_record(row), "grants_removed": count}, None)
        return {"id": profile_id, "deleted": True, "grants_removed": count}

    def ui_panels(self) -> list[dict]:
        """Public UI catalog, never including credentials or internal URLs."""
        with self._connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT instance,title FROM addon_ui ORDER BY title,instance")]

    def ui_target(self, instance: str) -> dict | None:
        """Manager-only reverse proxy target."""
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,29}", instance):
            return None
        with self._connect() as db:
            row = db.execute(
                "SELECT url,auth_secret FROM addon_ui WHERE instance=?", (instance,)
            ).fetchone()
        if row is None:
            return None
        return {"url": row["url"],
                "token": decrypt_token(row["auth_secret"]) if row["auth_secret"] else None}

    def set_ui_panel(self, instance: str, title: str, url: str,
                     token: str | None = None, *, _db=None) -> None:
        """Trusted host installer registration; intentionally separate from MCP grants."""
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,29}", instance):
            raise RegistryError("Invalid add-on instance")
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= 80:
            raise RegistryError("Invalid UI title")
        try:
            parsed = urlsplit(url)
            allowed_host = instance if _db is not None else "addon-" + instance
            valid = (parsed.scheme == "http" and
                     (parsed.hostname == allowed_host or
                      (_db is None and parsed.hostname.startswith(allowed_host + "-"))) and
                     parsed.port is not None and parsed.username is None and
                     parsed.password is None and not parsed.query and not parsed.fragment and
                     re.fullmatch(r"/[a-zA-Z0-9/_-]+", parsed.path or "") is not None and
                     "//" not in parsed.path)
        except (ValueError, AttributeError):
            valid = False
        if not valid:
            raise RegistryError("Invalid managed UI endpoint")
        if token is not None and (not isinstance(token, str) or len(token) < 32):
            raise RegistryError("Invalid UI credential")
        with (self._connect() if _db is None else nullcontext(_db)) as db:
            old = db.execute("SELECT auth_secret FROM addon_ui WHERE instance=?", (instance,)).fetchone()
            encrypted = encrypt_token(token, existing=old["auth_secret"] if old else None) if token else None
            db.execute(
                "INSERT INTO addon_ui(instance,title,url,auth_secret) VALUES(?,?,?,?) "
                "ON CONFLICT(instance) DO UPDATE SET title=excluded.title,"
                "url=excluded.url,auth_secret=excluded.auth_secret",
                (instance, title.strip(), url.rstrip("/"), encrypted))

    def remove_ui_panel(self, instance: str) -> None:
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,29}", instance):
            raise RegistryError("Invalid add-on instance")
        with self._connect() as db:
            db.execute("DELETE FROM addon_ui WHERE instance=?", (instance,))

    def set_addon_source(self, instance: str, source_id: str, addon_id: str,
                         name: str, mcp_url: str, icon: str | None = None, *, _db=None) -> None:
        """Host-installed add-on identity, separate from upstream grants and UI panels."""
        if (not re.fullmatch(r"[a-z][a-z0-9-]{0,29}", instance)
                or not re.fullmatch(r"[a-z][a-z0-9]{0,31}", source_id)
                or source_id != (instance if _db is not None else instance.replace("-", ""))
                or not re.fullmatch(r"[a-z][a-z0-9]{0,31}", addon_id)
                or not isinstance(name, str) or not 1 <= len(name.strip()) <= 80
                or not isinstance(mcp_url, str)
                or urlsplit(mcp_url).hostname != (instance if _db is not None else "addon-" + instance)):
            raise RegistryError("Invalid managed add-on identity")
        try:
            icon = validate_icon_data_uri(icon)
        except ValueError as exc:
            raise RegistryError(str(exc)) from exc
        with (self._connect() if _db is None else nullcontext(_db)) as db:
            row = db.execute("SELECT kind,url FROM sources WHERE id=?", (source_id,)).fetchone()
            if host_deployments.find_owned_source(db, source_id) is not None:
                raise RegistryConflict("Host-owned source cannot be registered as an add-on")
            if row is None or row["kind"] != "http" or row["url"] != mcp_url:
                raise RegistryError("Managed add-on MCP source mismatch")
            db.execute(
                "INSERT INTO addon_sources(source_id,instance,addon_id,name,mcp_url,icon) "
                "VALUES(?,?,?,?,?,?) ON CONFLICT(source_id) DO UPDATE SET "
                "instance=excluded.instance,addon_id=excluded.addon_id,"
                "name=excluded.name,mcp_url=excluded.mcp_url,icon=excluded.icon",
                (source_id, instance, addon_id, name.strip(), mcp_url, icon))

    def remove_addon_source(self, instance: str, source_id: str) -> None:
        """Retire display metadata, never the source, tools or grants."""
        if (not re.fullmatch(r"[a-z][a-z0-9-]{0,29}", instance)
                or source_id != instance.replace("-", "")):
            raise RegistryError("Invalid managed add-on identity")
        with self._connect() as db:
            db.execute("DELETE FROM addon_sources WHERE instance=? AND source_id=?",
                       (instance, source_id))

    @staticmethod
    def _native_addon_row(db, instance: str):
        """Require the managed association, never adopt by source name/URL alone."""
        if (not re.fullmatch(r"[a-z][a-z0-9]{0,29}", instance)
                or instance in {"local", "switchboard", "mcp"}):
            raise RegistryError("Invalid native add-on instance")
        row = db.execute("SELECT * FROM sources WHERE id=?", (instance,)).fetchone()
        managed = db.execute(
            "SELECT * FROM addon_sources WHERE instance=? OR source_id=?", (instance, instance)
        ).fetchall()
        panel = db.execute("SELECT url FROM addon_ui WHERE instance=?", (instance,)).fetchone()
        if row is None and not managed and panel is None:
            return None
        if (row is None or len(managed) != 1 or row["kind"] != "http"
                or managed[0]["instance"] != instance or managed[0]["source_id"] != instance
                or managed[0]["mcp_url"] != row["url"]
                or urlsplit(row["url"]).hostname != instance
                or (panel is not None and urlsplit(panel["url"]).hostname != instance)):
            raise RegistryError("Existing source or UI does not belong to this native add-on")
        return row

    def check_native_addon(self, instance: str) -> bool:
        """Host installer preflight; registration rechecks under its write lock."""
        with closing(self._connect()) as db:
            return self._native_addon_row(db, instance) is not None

    def register_native_addon(self, instance: str, *, addon_id: str, name: str,
                              url: str, auth_type: str, token: str | None = None,
                              icon: str | None = None, panel: dict | None = None) -> None:
        """Atomically register the selected native integration. Host-only API."""
        if (auth_type not in {"none", "bearer"}
                or (auth_type == "bearer") != (token is not None)):
            raise RegistryError("Invalid native add-on authentication")
        try:
            parsed = urlsplit(url)
            valid = (parsed.scheme == "http" and parsed.hostname == instance
                     and parsed.port is not None and parsed.username is None
                     and parsed.password is None and not parsed.query and not parsed.fragment
                     and re.fullmatch(r"/[A-Za-z0-9/_-]*", parsed.path)
                     and "//" not in parsed.path)
        except (ValueError, TypeError, AttributeError):
            valid = False
        if not valid:
            raise RegistryError("Invalid native add-on MCP endpoint")
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = self._native_addon_row(db, instance)
            self.set_source(instance, url=url, auth_type=auth_type, bearer_token=token,
                            actor="cli:addon-deploy", _db=db,
                            _preserve_approval=existing is not None)
            self.set_addon_source(instance, instance, addon_id, name, url, icon, _db=db)
            if panel is None:
                db.execute("DELETE FROM addon_ui WHERE instance=?", (instance,))
            else:
                self.set_ui_panel(instance, panel["title"], panel["url"],
                                  panel.get("token"), _db=db)
            db.execute("UPDATE sources SET refresh_requested=enabled WHERE id=?", (instance,))

    def remove_native_addon(self, instance: str) -> None:
        """Retire only an owned native source and UI together, with existing audit."""
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = self._native_addon_row(db, instance)
            if row is None:
                return
            self.delete_source(instance, expected_revision=row["revision"], confirm=True,
                               actor="cli:addon-uninstall", _db=db)
            db.execute("DELETE FROM addon_ui WHERE instance=?", (instance,))

    def sources(self, *, include_catalog_sizes=False):
        with self._connect() as db:
            rows = db.execute(
                "SELECT s.*,a.instance AS addon_instance,a.addon_id,a.name AS addon_name,"
                "a.icon AS addon_icon "
                "FROM sources s LEFT JOIN addon_sources a "
                "ON a.source_id=s.id AND a.mcp_url=s.url ORDER BY s.id")
            result = [self._public_source(row) for row in rows]
        if not include_catalog_sizes:
            return result
        sizes = {item["id"]: {} for item in result}
        for profile in self.profiles():
            for source_id, size in catalog.catalog_sizes(self, profile["id"]).items():
                if source_id in sizes:
                    sizes[source_id][profile["id"]] = size
        for item in result:
            item["catalog_sizes"] = sizes[item["id"]]
        return result

    @staticmethod
    def _public_source(row):
        # Never serialize encrypted credentials, even to the authenticated Admin API or audit.
        value = {field: row[field] for field in (
            "id", "kind", "url", "enabled", "status",
            "checked_at", "error", "retry_after", "catalog_checked_at", "auth_type", "revision",
            "discovery_mode", "instructions_override", "upstream_instructions", "capability_description"
        )}
        # SQLite stores booleans as 0/1; the public API must serialize JSON
        # booleans, otherwise editing a checkbox round-trips an integer and
        # set_source() correctly rejects it as "enabled must be a boolean".
        if row["kind"] == "http-get":
            value["http_get_tools"] = json.loads(row["http_get_tools"])
        value["enabled"] = bool(row["enabled"])
        value["trusted"] = None if row["trusted"] is None else bool(row["trusted"])
        value["label"] = row["label"] or row["id"]
        value["auth_configured"] = bool(row["auth_secret"])
        # Omit metadata for legacy call sites passing a bare sources row.
        value["addon"] = ({
            "instance": row["addon_instance"], "id": row["addon_id"],
            "name": row["addon_name"], "icon": row["addon_icon"],
        } if "addon_instance" in row.keys() and row["addon_instance"] else None)
        if value["url"] and row["kind"] != "http-get":
            parts = urlsplit(value["url"])
            value["url"] = parts.scheme + "://" + parts.netloc + "/[hidden]"
        return value

    def tools(self):
        return tool_management.tools(self._connect)

    def audit(self, limit=100):
        with self._connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM audit ORDER BY id DESC LIMIT ?", (min(max(int(limit), 1), 500),))]

    def request_refresh(self, source_id: str | None = None, *, skip_disabled=False):
        """Queue discovery for one source or all currently enabled sources."""
        with self._connect() as db:
            if source_id is None:
                db.execute("UPDATE sources SET refresh_requested=1 WHERE enabled=1")
            else:
                row = db.execute("UPDATE sources SET refresh_requested=1 "
                                 "WHERE id=? AND enabled=1", (source_id,))
                if row.rowcount != 1:
                    if skip_disabled and db.execute(
                            "SELECT 1 FROM sources WHERE id=? AND enabled=0", (source_id,)).fetchone():
                        return
                    raise RegistryError("Unknown or disabled upstream")

    def take_refresh_requests(self) -> set[str]:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            ids = {row[0] for row in db.execute(
                "SELECT id FROM sources WHERE enabled=1 AND refresh_requested=1")}
            db.execute("UPDATE sources SET refresh_requested=0 WHERE refresh_requested=1")
        return ids

    def _take_startup_refresh_requests(self):
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            selected = {row["id"] for row in db.execute(
                "SELECT id FROM sources WHERE enabled=1 AND "
                "(kind='control' OR refresh_requested=1 OR checked_at IS NULL)")}
            db.execute("UPDATE sources SET refresh_requested=0 WHERE refresh_requested=1")
        return selected

    async def refresh_on_startup(self):
        """Discover only Control and new or explicitly changed sources."""
        selected = await asyncio.to_thread(self._take_startup_refresh_requests)
        if selected:
            await self.refresh(selected)

    def set_source(self, source_id, *, enabled=None, url=None,
                   auth_type=None, bearer_token=None, label=None, discovery_mode=None,
                   instructions_override=_UNSET, capability_description=_UNSET,
                   kind=None, http_get_tools=_UNSET, trusted=_UNSET, actor="admin",
                   _db=None, _preserve_approval=False):
        if trusted is not _UNSET and trusted is not None and type(trusted) is not bool:
            raise RegistryError("trusted must be a boolean or null")
        if capability_description is not _UNSET and capability_description is not None:
            if not isinstance(capability_description, str) or len(capability_description) > 1000:
                raise RegistryError("Capability description must be a string of at most 1000 characters or null")
            capability_description = " ".join(capability_description.split()) or None
        if discovery_mode is not None and discovery_mode not in ("direct", "catalog"):
            raise RegistryError("Unknown discovery mode")
        if instructions_override is not _UNSET and instructions_override is not None and (
                not isinstance(instructions_override, str) or len(instructions_override) > 20000):
            raise RegistryError("Instructions must be a string of at most 20000 characters or null")
        if not re.fullmatch(r"[a-z][a-z0-9]{0,31}", source_id):
            raise RegistryError("Invalid upstream ID")
        if source_id == "local":
            raise RegistryError("The legacy 'local' source ID is retired")
        if enabled is not None and type(enabled) is not bool:
            raise RegistryError("enabled must be a boolean")
        if label is not None and (not isinstance(label, str) or
                                  not 1 <= len(label.strip()) <= 100):
            raise RegistryError("Upstream name must contain 1–100 characters")
        if auth_type is not None and (not isinstance(auth_type, str) or
                                      auth_type not in {"none", "bearer"}):
            raise RegistryError("Unknown upstream authentication type")
        if url is not None:
            if not isinstance(url, str):
                raise RegistryError("URL must be a string")
            try:
                validate_url(url)
            except ConfigError as exc:
                raise RegistryError(str(exc)) from exc
        with (self._connect() if _db is None else nullcontext(_db)) as db:
            if _db is None:
                db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
            hosted = host_deployments.find_owned_source(db, source_id)
            if hosted is None and (url is not None or enabled is True):
                host_deployments.require_ordinary_endpoint(url if url is not None else (row["url"] if row else None))
            if hosted is not None and (
                    (url is not None and url != row["url"]) or auth_type not in (None, "none")
                    or bearer_token is not None or (trusted is not _UNSET and trusted is not False)
                    or _preserve_approval):
                raise RegistryConflict("Host-owned source endpoint, trust and credentials are managed by Host deployment")
            if hosted is not None and hosted["saved_enabled"] is not None and enabled is not None:
                db.execute("UPDATE host_deployments SET saved_enabled=? WHERE source_id=?", (int(enabled), source_id))
                enabled = None  # Retired source stays disabled; remember operator intent.
            if source_id in {"local", "switchboard"} and label is not None:
                raise RegistryError("Built-in upstreams cannot be renamed")
            before = self._public_source(row) if row else None
            effective_kind = row["kind"] if row else (kind or "http")
            if kind is not None and (kind not in ("http", "http-get") or kind != effective_kind):
                raise RegistryError("Source kind cannot be changed")
            declaration = None
            if effective_kind == "http-get":
                try:
                    declaration = rest_adapter.validate_definition(
                        url if url is not None else (row["url"] if row else None),
                        http_get_tools if http_get_tools is not _UNSET else
                        (json.loads(row["http_get_tools"]) if row else None))
                except rest_adapter.DefinitionError as exc:
                    raise RegistryError(str(exc)) from exc
                if auth_type not in (None, "none", "bearer"):
                    raise RegistryError("HTTP GET supports only none or bearer authentication")
            elif http_get_tools is not _UNSET:
                raise RegistryError("HTTP GET declaration requires an http-get source")
            if row is not None and row["kind"] not in ("http", "http-get") and (
                    auth_type not in (None, "none") or bearer_token is not None):
                raise RegistryError("Only HTTP upstreams support bearer authentication")
            mode = auth_type if auth_type is not None else (row["auth_type"] if row else "none")
            if mode not in {"none", "bearer"}:
                raise RegistryError("Choose none or bearer authentication for this upstream")
            if bearer_token is not None and mode != "bearer":
                raise RegistryError("Bearer token requires bearer authentication")
            if bearer_token is not None:
                try:
                    ciphertext = encrypt_token(
                        bearer_token, existing=row["auth_secret"] if row else None)
                except UpstreamCredentialError as exc:
                    raise RegistryError(str(exc)) from exc
            elif mode == "bearer":
                ciphertext = row["auth_secret"] if row else None
                if not ciphertext:
                    raise RegistryError("Bearer token is required")
            else:
                ciphertext = None
            if mode == "none":
                ciphertext = None
            if (row is not None and url is not None and url != row["url"]
                    and row["url"] and mode == "bearer"
                    and (urlsplit(url).scheme, urlsplit(url).netloc)
                    != (urlsplit(row["url"]).scheme, urlsplit(row["url"]).netloc)):
                if ciphertext == row["auth_secret"]:
                    raise RegistryError("Replace the bearer token when changing upstream origin")
            changed = row is None
            if row is None:
                if url is None:
                    raise RegistryError("New upstream needs a URL")
                if source_id in {"local", "switchboard"}:
                    raise RegistryError("Reserved built-in upstream ID")
                db.execute("INSERT INTO sources(id,kind,url,enabled,auth_type,auth_secret,label,http_get_tools,revision) "
                           "VALUES(?,?,?,?,?,?,?,?,?)",
                           (source_id, effective_kind, url, int(enabled is not False), mode, ciphertext,
                            label.strip() if label is not None else None,
                            _json(declaration) if declaration is not None else None,
                            host_deployments.next_source_revision(db, source_id)))
            else:
                if label is not None and label.strip() != (row["label"] or row["id"]):
                    db.execute("UPDATE sources SET label=? WHERE id=?",
                               (label.strip(), source_id))
                if url is not None and url != row["url"]:
                    changed = True
                    if row["kind"] not in ("http", "http-get"):
                        raise RegistryError("Local source URL cannot change")
                    db.execute("UPDATE sources SET url=?,status='pending',error=NULL WHERE id=?",
                               (url, source_id))
                    if not _preserve_approval:
                        db.execute("UPDATE tools SET status='review' WHERE source_id=?", (source_id,))
                if declaration is not None and _json(declaration) != row["http_get_tools"]:
                    changed = True
                    db.execute("UPDATE sources SET http_get_tools=?,status='pending',error=NULL WHERE id=?",
                               (_json(declaration), source_id))
                    db.execute("UPDATE tools SET status='review' WHERE source_id=?", (source_id,))
                if enabled is not None and int(enabled) != row["enabled"]:
                    changed = True
                    db.execute("UPDATE sources SET enabled=? WHERE id=?", (int(enabled), source_id))
                if mode != row["auth_type"] or ciphertext != row["auth_secret"]:
                    changed = True
                    db.execute("UPDATE sources SET auth_type=?,auth_secret=?,"
                               "status='pending',error=NULL WHERE id=?",
                               (mode, ciphertext, source_id))
                    # Credential changes can represent a different upstream
                    # identity, even if discovery returns identical tool schemas.
                    # Review all prior contracts, including missing/variant tools.
                    if not _preserve_approval:
                        db.execute("UPDATE tools SET status='review' WHERE source_id=?",
                                   (source_id,))
            if discovery_mode is not None or instructions_override is not _UNSET:
                names = {f"{CATALOG_PREFIX}{source_id}_{suffix}"
                         for suffix in ("search", "read", "call")}
                for existing in db.execute("SELECT public_name,aliases FROM tools"):
                    if names.intersection([existing["public_name"], *json.loads(existing["aliases"])]):
                        raise RegistryError("Source catalog name conflicts with an existing public tool")
                if discovery_mode is not None:
                    db.execute("UPDATE sources SET discovery_mode=? WHERE id=?", (discovery_mode, source_id))
                if instructions_override is not _UNSET:
                    db.execute("UPDATE sources SET instructions_override=? WHERE id=?", (instructions_override, source_id))
            if capability_description is not _UNSET:
                db.execute("UPDATE sources SET capability_description=? WHERE id=?",
                           (capability_description, source_id))
            if trusted is not _UNSET:
                db.execute("UPDATE sources SET trusted=? WHERE id=?", (trusted, source_id))
            if changed:
                db.execute("UPDATE sources SET revision=revision+1,refresh_requested=enabled WHERE id=?", (source_id,))
            after = self._public_source(db.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone())
            if before != after:
                audit(db, actor, "source_set", source_id, before, after)
        return after

    def delete_source(self, source_id: str, *, expected_revision: int,
                      confirm: bool = False, actor="admin", _db=None) -> dict:
        """Unregister an HTTP upstream, all tools/variants and grants atomically.

        No external MCP process, Docker service or endpoint is deleted.
        """
        if type(expected_revision) is not int or expected_revision < 0 or confirm is not True:
            raise RegistryError("Deleting an upstream requires confirmation and its revision")
        with ExitStack() as stack:
            journal = None
            if _db is None:
                with closing(self._connect()) as probe:
                    hosted = host_deployments.find_owned_source(probe, source_id) is not None
                if hosted:
                    # Same lock order as Host request creation: journal, then Registry.
                    # Hold the journal writer boundary until the Registry commit.
                    try:
                        journal = stack.enter_context(OperationStore.for_registry(self).write())
                    except (OSError, sqlite3.Error, OperationError) as exc:
                        raise RegistryConflict("Cannot verify Host operations; removal is blocked") from exc
            db = stack.enter_context(self._connect() if _db is None else nullcontext(_db))
            if _db is None:
                db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
            if row is None:
                raise RegistryError("Unknown upstream")
            hosted = host_deployments.find_owned_source(db, source_id)
            if hosted is not None:
                if not host_deployments.is_empty_reservation(hosted):
                    raise RegistryConflict("Host installation or recovery still exists; uninstall the installation")
                if journal is None:
                    raise RegistryConflict("Cannot verify Host operations; refresh before removing")
                try:
                    OperationStore.require_removable_source(journal, source_id)
                except (OperationError, sqlite3.Error) as exc:
                    raise RegistryConflict(str(exc)) from exc
            if row["kind"] not in ("http", "http-get") or source_id in {"local", "switchboard"}:
                raise RegistryError("Built-in upstreams cannot be deleted")
            if row["revision"] != expected_revision:
                raise RegistryConflict("Upstream changed; refresh before deleting")
            return self._delete_source_record(db, row, actor)

    def _delete_source_record(self, db, row, actor):
        """One Registry transaction for both ordinary removal and Host uninstall."""
        source_id = row["id"]
        before = self._public_source(row)
        tool_count = db.execute(
            "SELECT COUNT(*) FROM tools WHERE source_id=?", (source_id,)
        ).fetchone()[0]
        grant_count = db.execute(
            "SELECT COUNT(*) FROM grants WHERE tool_id IN "
            "(SELECT id FROM tools WHERE source_id=?)", (source_id,)
        ).fetchone()[0]
        # Explicit grant deletion also supports migrated legacy databases
        # where the grants table predates ON DELETE CASCADE.
        db.execute("DELETE FROM grants WHERE tool_id IN "
                   "(SELECT id FROM tools WHERE source_id=?)", (source_id,))
        db.execute("DELETE FROM tools WHERE source_id=? AND parent_id IS NOT NULL",
                   (source_id,))
        db.execute("DELETE FROM tools WHERE source_id=?", (source_id,))
        db.execute("DELETE FROM host_deployments WHERE source_id=?", (source_id,))
        db.execute("DELETE FROM sources WHERE id=?", (source_id,))
        audit(db, actor, "source_delete", source_id, before,
                    {"deleted": True, "tools_removed": tool_count,
                     "grants_removed": grant_count})
        return {"id": source_id, "deleted": True, "tools_removed": tool_count,
                "grants_removed": grant_count}

    def commit_host_uninstall(self, source_id, deployment):
        """Delete a verified retired Host source and record the commit atomically."""
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            hosted = host_deployments.find_owned_source(db, source_id)
            if not host_deployments.matches_pending_candidate(hosted, deployment):
                raise RegistryConflict("Stale Host removal")
            row = db.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
            return self._delete_source_record(db, row, "host-uninstall:" + deployment["operation_id"])

    def host_uninstall_committed(self, source_id, operation_id):
        """The deletion audit survives removal of the deployment itself."""
        with closing(self._connect()) as db:
            return db.execute("SELECT 1 FROM audit WHERE action='source_delete' AND target=? AND actor=?",
                              (source_id, "host-uninstall:" + operation_id)).fetchone() is not None


    def rebind_source(self, source_id: str, old_url: str, new_url: str,
                      candidate_tools: list[str], *, actor="cli"):
        """Explicitly hand an HTTP source to a new adapter without losing contracts.

        Caller supplies a live, independently discovered catalog. This is a
        guarded endpoint handoff, NOT approval: existing tools are marked for
        review and previous grants and stable names remain in the registry.
        """
        if not re.fullmatch(r"[a-z][a-z0-9]{0,31}", source_id):
            raise RegistryError("Invalid upstream ID")
        if not isinstance(old_url, str) or not isinstance(new_url, str):
            raise RegistryError("Both endpoints are required")
        try:
            validate_url(old_url)
            validate_url(new_url)
        except ConfigError as exc:
            raise RegistryError(str(exc)) from exc
        host_deployments.require_ordinary_endpoint(new_url)
        if old_url == new_url:
            raise RegistryError("The target endpoint is identical to the current endpoint")
        if (not isinstance(candidate_tools, list) or not 1 <= len(candidate_tools) <= 100
                or any(not isinstance(name, str) or not 1 <= len(name) <= 128
                       for name in candidate_tools)
                or len(set(candidate_tools)) != len(candidate_tools)):
            raise RegistryError("Candidate tool catalog must be a bounded list of unique names")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
            if host_deployments.find_owned_source(db, source_id) is not None:
                raise RegistryConflict("Host-owned source cannot be rebound")
            if current is None or current["kind"] != "http":
                raise RegistryError("Only an existing HTTP source can be rebound")
            if current["url"] != old_url:
                raise RegistryError("Source endpoint changed; refusing stale rebind request")
            if not current["enabled"]:
                raise RegistryError("Enable the source before migrating it")
            if current["auth_type"] != "none" or current["auth_secret"]:
                raise RegistryError("Credentialed sources require a separate reviewed migration")
            contracts = db.execute(
                "SELECT t.upstream_name,t.status,EXISTS("
                "SELECT 1 FROM grants g WHERE g.tool_id=t.id) AS granted "
                "FROM tools t WHERE t.source_id=? AND t.parent_id IS NULL",
                (source_id,)
            ).fetchall()
            if not contracts:
                raise RegistryError("Source has no stored contracts; use normal registration")
            required = {row["upstream_name"] for row in contracts
                        if row["status"] == "active" or row["granted"]}
            missing = sorted(required - set(candidate_tools))
            if missing:
                raise RegistryError("Candidate is missing existing active/granted tools: "
                                    + ", ".join(missing))
            before = self._public_source(current)
            db.execute("UPDATE sources SET url=?,status='pending',error=NULL WHERE id=?",
                       (new_url, source_id))
            db.execute("UPDATE tools SET status='review' WHERE source_id=?", (source_id,))
            after = self._public_source(db.execute(
                "SELECT * FROM sources WHERE id=?", (source_id,)
            ).fetchone())
            db.execute("UPDATE sources SET revision=revision+1,refresh_requested=1 WHERE id=?", (source_id,))
            audit(db, actor, "source_rebind", source_id, before, after)
        return {"source_id": source_id, "review_required": True,
                "preserved_contracts": len(contracts), "new_catalog_size": len(candidate_tools)}

    def _record_health(self, source: dict, status: str, error: str | None = None,
                       retry_after: str | None = None, actor: str = "health") -> dict:
        return dispatch.record_health(self._connect, source, status, error, retry_after, actor)

    def enabled_source_config(self, source_id):
        """Internal connection configuration, including encrypted credentials."""
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT s.* FROM sources s WHERE id=? AND enabled=1" + _HOST_SOURCE_FILTER, (source_id,)
            ).fetchone()
        return dict(row) if row is not None else None

    async def test_connection(self, source_id: str) -> dict:
        return await dispatch.test_connection(
            source_id, enabled_source_config=self.enabled_source_config,
            upstream_transport=self._upstream_transport, record_health=self._record_health)

    def _upstream_transport(self, source, response_hook=None):
        return dispatch.upstream_transport(source, response_hook=response_hook)

    def set_tool(self, tool_id, changes: dict, *, actor="admin"):
        return tool_management.set_tool(self._connect, tool_id, changes, actor=actor)

    def set_grant(self, tool_id, profile_id, enabled, *, actor="admin"):
        return tool_management.set_grant(self._connect, tool_id, profile_id, enabled, actor=actor)

    def bulk_tools(self, tool_ids, operation, profiles, *, expected_snapshot=None,
                   confirm=False, adopt_observed=False, actor="admin", include_review_tool=False):
        return tool_management.bulk_tools(
            self._connect, tool_ids, operation, profiles, expected_snapshot=expected_snapshot,
            confirm=confirm, adopt_observed=adopt_observed, actor=actor,
            include_review_tool=include_review_tool)

    def create_variant(self, parent_id: str, *, public_name: str, description: str,
                       input_schema: dict, fixed_args: dict, actor="admin"):
        return tool_management.create_variant(
            self._connect, parent_id, public_name=public_name, description=description,
            input_schema=input_schema, fixed_args=fixed_args, actor=actor)

    def _refresh_sources(self, source_ids):
        with closing(self._connect()) as db:
            return [dict(row) for row in db.execute("SELECT s.* FROM sources s WHERE enabled=1" + _HOST_SOURCE_FILTER)
                    if source_ids is None or row["id"] in source_ids]

    async def refresh(self, source_ids: set[str] | None = None):
        sources = await asyncio.to_thread(self._refresh_sources, source_ids)
        await asyncio.gather(*(self._refresh_source(source) for source in sources))

    async def _refresh_source(self, source):
        return await discovery.refresh_source(
            source, control=self.control, upstream_transport=self._upstream_transport,
            record_health=self._record_health, store_discovery=self._store_discovery)

    def _store_discovery(self, source, tools, *, upstream_instructions=discovery.UNSET, deployment=None, restore=None, deadline=None):
        return discovery.store_discovery(self._connect, source, tools,
                                         upstream_instructions=upstream_instructions, deployment=deployment, restore=restore, deadline=deadline)

    def executable_profiles(self, tool_id):
        """Return enabled profiles that may execute this tool (not a health probe)."""
        with self._connect() as db:
            return [row[0] for row in db.execute(
                "SELECT g.profile" + _EXECUTABLE_JOINS +
                "WHERE " + _EXECUTABLE_FILTER + " AND t.id=? ORDER BY g.profile",
                (tool_id,))]

    def authorized_rows(self, profile, sources=None, name=None):
        with self._connect() as db:
            query = ("SELECT t.*,parent.observed AS parent_observed,s.discovery_mode,"
                     "s.instructions_override,s.upstream_instructions,s.capability_description,s.label AS source_label" + _EXECUTABLE_JOINS +
                     "WHERE " + _EXECUTABLE_FILTER + " AND g.profile=?")
            params = [profile]
            if sources is not None:
                if not sources:
                    return []
                query += " AND t.source_id IN (" + ",".join("?" for _ in sources) + ")"
                params.extend(sorted(sources))
            rows = [dict(row) for row in db.execute(query + " ORDER BY t.public_name", params)]
            return [row for row in rows
                    if name is None or name in [row["public_name"], *json.loads(row["aliases"])]]

    def occupied_catalog_names(self):
        """Historical reserved names, including currently ungranted contracts."""
        with closing(self._connect()) as db:
            occupied = set()
            for existing in db.execute("SELECT public_name,aliases FROM tools "
                                       "WHERE public_name GLOB 'sb_catalog_*' OR aliases LIKE '%sb_catalog_%'"):
                occupied.add(existing["public_name"])
                occupied.update(json.loads(existing["aliases"]))
        return occupied

    def public_tools(self, profile, sources=None, *, direct=False):
        return catalog.public_tools(self, profile, sources, direct=direct)

    def public_tool(self, name, profile, sources=None, *, direct=False):
        return catalog.public_tool(self, name, profile, sources, direct=direct)

    def activity(self, hours=24, source_id=None, tool_id=None, profile=None, status=None,
                 offset=0, task_id=None, limit=200, cursor=None, include_filters=True):
        return self.activity_log.activity(hours, source_id, tool_id, profile, status,
                                          offset, task_id, limit, cursor, include_filters)

    def source_activity(self, day_start):
        with closing(self._connect()) as db:
            source_ids = [row[0] for row in db.execute("SELECT id FROM sources ORDER BY id")]
        return self.activity_log.source_activity(day_start, source_ids)

    async def call(self, tool_id, profile, arguments, *, task_id=None, read_only=False):
        # Diagnostic metadata only; never authorize based on this value.
        if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
            task_id = None
        started_at = _now()
        start = time.monotonic()
        result = None
        status, error_kind = "error", "internal_error"
        try:
            if read_only:
                result = await self._call_impl(tool_id, profile, arguments, read_only=True)
            else:
                result = await self._call_impl(tool_id, profile, arguments)
            status = "error" if result.is_error else "success"
            error_kind = "upstream_error" if result.is_error else None
            return result
        except asyncio.CancelledError:
            status, error_kind = "cancelled", None
            raise
        except Exception as exc:
            error_kind = self.activity_log.error_kind(exc)
            raise
        finally:
            duration_ms = round((time.monotonic() - start) * 1000)
            try:
                await asyncio.to_thread(self.activity_log.record_activity, started_at, profile,
                                        tool_id, duration_ms, status, error_kind,
                                        arguments, result, task_id)
            except Exception:
                logging.getLogger(__name__).warning("Activity record could not be saved")

    def _execution_row(self, tool_id, profile):
        return dispatch.execution_row(self._connect, tool_id, profile)

    async def _call_impl(self, tool_id, profile, arguments, *, read_only=False):
        return await dispatch.execute(
            tool_id, profile, arguments, read_only=read_only, lookup=self._execution_row,
            control=self.control, upstream_transport=self._upstream_transport,
            record_health=self._record_health, admission=self.host_admission)


def read_private_profile_token(profile_id, *, path=None, require_enabled=True):
    """Read only, even when called by an installer dry-run before Core startup.

    Disabled credentials may be read solely by the trusted host installer to
    verify an already provisioned file. New dependencies require active access.
    """
    path = Path(path or DEFAULT_DB)
    if path.is_symlink() or not path.is_file():
        raise RegistryAccessDenied("Private MCP credential unavailable")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        query = ("SELECT private_token_digest,private_token_ciphertext FROM profiles WHERE id=?")
        if require_enabled:
            query += " AND enabled=1 AND private_token_enabled=1"
        row = db.execute(query, (profile_id,)).fetchone()
        if row is None:
            raise RegistryAccessDenied("Profile is unavailable or private Bearer access is disabled")
        return stored_profile_token(row)
