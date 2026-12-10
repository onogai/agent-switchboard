"""Explicit DB provisioning and retained-state integrity, using disposable files."""
import os
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from gateway.registry import Registry, RegistryError
from gateway.activity import ACTIVITY_SCHEMA
from gateway.upstream_auth import encrypt_token
from infrastructure_admin import auth, provision
from tests.key_fixture import key_environment


class PersistentStateTests(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.temp)
        self.gateway = self.root / "gateway.sqlite3"
        self.manager = self.root / "admin.sqlite3"
        self.key = self.enterContext(key_environment(
            GATEWAY_DB_PATH=str(self.gateway), ADMIN_DB_PATH=str(self.manager),
            ADMIN_PIN_PEPPER="p" * 40, ADMIN_SESSION_SECRET="s" * 40,
        ))

    def execute(self, path, sql, args=()):
        with sqlite3.connect(path) as db:
            db.execute(sql, args)

    def test_explicit_provision_and_retained_credentials(self):
        provision.initialize()
        r = Registry()
        token = r.private_profile_token("unattended")
        self.assertEqual(0, auth.pin_version())
        auth.set_pin("123456", "p" * 40)
        provision.validate()
        self.assertTrue(auth.verify_pin("123456", "p" * 40))
        self.assertEqual(token, Registry().private_profile_token("unattended"))
        with self.assertRaises(RegistryError):
            provision.initialize()
        provision.validate()

    def test_host_journal_provision_upgrade_and_no_reseed(self):
        from gateway.host_operations import OperationStore
        from gateway.host_deployments import reserve_source
        provision.initialize()
        registry = Registry()
        store = OperationStore.for_registry(registry)
        self.assertFalse(store.runtime_activation_requested())
        self.assertEqual(0o600, store.path.stat().st_mode & 0o777)
        store.path.unlink()
        with closing(registry._connect()) as db, db:
            db.execute("DROP TABLE host_deployments")
        self.assertTrue(provision.check_upgrade())
        provision.upgrade()
        self.assertFalse(provision.check_upgrade())
        self.assertFalse(store.runtime_activation_requested())
        reserve_source(registry._connect, "example", "/mcp")
        store.path.unlink()
        with self.assertRaises(ValueError):
            provision.check_upgrade()
        with self.assertRaises(ValueError):
            provision.upgrade()
        self.assertFalse(store.path.exists())

    def test_missing_current_host_journal_never_reseeded_even_without_installations(self):
        from gateway.host_operations import OperationStore
        provision.initialize()
        store = OperationStore.for_registry(Registry())
        store.put_recipe("example", {"command": ["server"]})
        store.path.unlink()
        for action in (provision.check_upgrade, provision.upgrade):
            with self.assertRaises(ValueError):
                action()
        self.assertFalse(store.path.exists())

    def test_optional_initial_pin(self):
        provision.initialize("123456")
        self.assertEqual((True, 1), auth.security_state())
        self.assertEqual(1, auth.verify_pin("123456", "p" * 40))
        provision.validate()

    def test_routine_open_never_creates_missing_database(self):
        with self.assertRaises(RegistryError):
            Registry()
        with self.assertRaises(ValueError):
            auth.pin_version()
        self.assertFalse(self.gateway.exists())
        self.assertFalse(self.manager.exists())

    def legacy_fixture(self):
        """Reproduce the exact R1.1 DDL boundary, with retained credentials and audit."""
        provision.initialize("123456")
        r = Registry()
        r.set_source("weather", url="http://weather/mcp", auth_type="bearer", bearer_token="fixture-token")
        r._store_discovery({"id": "weather"}, [{
            "name": "read", "inputSchema": {"type": "object", "properties": {}},
        }])
        r.set_tool("weather/read", {"review": True, "grants": ["unattended"]})
        r.set_oauth(dict(public_origin="https://mcp.fixture.test", client_id="fixture",
                         allowed_email="ci@fixture.test", client_secret="fixture-secret"))
        before = (r.sources(), r.tools(), r.audit(), r.profiles(), r.private_profile_token("unattended"), r.oauth_settings())
        with closing(r._connect()) as db, db:
            db.execute("ALTER TABLE tools DROP COLUMN present")
            db.execute("ALTER TABLE sources DROP COLUMN trusted")
            db.executescript(ACTIVITY_SCHEMA)
            db.execute("INSERT INTO tool_calls(started_at,profile,tool_id,source_id,duration_ms,status) VALUES(?,?,?,?,?,?)",
                       ("2099-01-01T00:00:00+00:00", "unattended", "weather/read", "weather", 1, "success"))
        r.activity_log.path.unlink()
        return r, before

    def test_upgrade_discards_old_activity_once_preserves_configuration(self):
        r, before = self.legacy_fixture()
        self.assertTrue(provision.check_upgrade())
        self.assertFalse(r.activity_log.path.exists())
        with self.assertRaises(RegistryError):
            provision.validate()
        provision.upgrade()
        self.assertFalse(provision.check_upgrade())
        self.assertEqual(before, (r.sources(), r.tools(), r.audit(), r.profiles(), r.private_profile_token("unattended"), r.oauth_settings()))
        self.assertTrue(auth.verify_pin("123456", "p" * 40))
        self.assertEqual(0, r.activity()["summary"]["calls"])
        with closing(r._connect()) as db:
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='tool_calls'").fetchone())
        r.activity_log.record_tool_call("2099-01-01T00:00:00+00:00", "unattended", "weather/read", 1, "success", 1, 1)
        events = r.activity()["events"]
        provision.upgrade()
        self.assertEqual(events, r.activity()["events"])
        r.activity_log.path.unlink()
        with self.assertRaises(RegistryError):
            provision.check_upgrade()
        with self.assertRaises(RegistryError):
            provision.upgrade()
        self.assertFalse(r.activity_log.path.exists())

    def test_upgrade_accepts_empty_interrupted_target_but_not_populated(self):
        r, before = self.legacy_fixture()
        r.activity_log.provision()
        self.assertTrue(provision.check_upgrade())
        r.activity_log.record_tool_call("2099-01-01T00:00:00+00:00", "unattended", "weather/read", 1, "success", 1, 1)
        with self.assertRaises(RegistryError):
            provision.upgrade()
        self.assertEqual(1, r.activity()["summary"]["calls"])
        with closing(r.activity_log._connect()) as db, db:
            db.execute("DELETE FROM tool_calls")
        provision.upgrade()
        self.assertEqual(before, (r.sources(), r.tools(), r.audit(), r.profiles(), r.private_profile_token("unattended"), r.oauth_settings()))

    def test_corrupt_activity_is_not_recreated(self):
        provision.initialize()
        r = Registry()
        path = r.activity_log.path
        path.write_bytes(b"corrupt fixture")
        with self.assertRaises(RegistryError):
            provision.check_upgrade()
        with self.assertRaises(RegistryError):
            provision.upgrade()
        self.assertEqual(b"corrupt fixture", path.read_bytes())

    def test_deleted_profile_is_not_reseeded(self):
        provision.initialize()
        self.execute(self.gateway, "DELETE FROM profiles WHERE id='unattended'")
        with self.assertRaises(RegistryError):
            provision.validate()
        with sqlite3.connect(self.gateway) as db:
            self.assertIsNone(db.execute(
                "SELECT id FROM profiles WHERE id='unattended'").fetchone())

    def test_deleted_system_source_is_not_reseeded(self):
        provision.initialize()
        self.execute(self.gateway, "DELETE FROM sources WHERE id='switchboard'")
        with self.assertRaises(RegistryError):
            Registry().validate()
        with sqlite3.connect(self.gateway) as db:
            self.assertIsNone(db.execute(
                "SELECT id FROM sources WHERE id='switchboard'").fetchone())

    def test_deleted_security_row_is_not_repaired(self):
        provision.initialize()
        self.execute(self.manager, "DELETE FROM security")
        for operation in (auth.validate, auth.pin_version,
                          lambda: auth.verify_pin("123456", "p" * 40),
                          lambda: auth.set_pin("123456", "p" * 40)):
            with self.assertRaises(ValueError):
                operation()
        with sqlite3.connect(self.manager) as db:
            self.assertEqual(0, db.execute("SELECT count(*) FROM security").fetchone()[0])

    def test_malformed_security_mode_rejected(self):
        provision.initialize()
        self.execute(self.manager, "UPDATE security SET pin_salt='123' WHERE id=1")
        with self.assertRaises(ValueError):
            provision.validate()

    def test_wrong_valid_key_and_disabled_profile_digest_rejected(self):
        provision.initialize()
        r = Registry()
        r.set_profile("unattended", private_token_enabled=False)
        with key_environment():
            with self.assertRaises(RegistryError):
                provision.validate()
        provision.validate()
        self.execute(self.gateway, "UPDATE profiles SET private_token_digest=? WHERE id='unattended'",
                     ("a" * 64,))
        with self.assertRaises(RegistryError):
            provision.validate()

    def test_incomplete_empty_tool_schema_is_rejected(self):
        provision.initialize()
        self.execute(self.gateway, "ALTER TABLE tools RENAME COLUMN public_name TO unexpected_name")
        with self.assertRaises(RegistryError):
            provision.validate()

    def test_every_stored_credential_is_checked(self):
        provision.initialize()
        r = Registry()
        r.set_source("weather", url="http://weather.test/mcp",
                     auth_type="bearer", bearer_token="fixture-secret")
        self.execute(self.gateway, "INSERT INTO addon_ui(instance,title,url,auth_secret) VALUES(?,?,?,?)",
                     ("example", "Example", "http://example.test", encrypt_token("fixture-ui")))
        r.set_oauth(dict(public_origin="https://mcp.fixture.test", client_id="fixture", allowed_email="ci@fixture.test", client_secret="fixture-secret"))
        provision.validate()
        for table, field, predicate in (
            ("sources", "auth_secret", "id='weather'"),
            ("addon_ui", "auth_secret", "instance='example'"),
            ("oauth_config", "client_secret", "id=1"),
            ("oauth_config", "signing_key", "id=1"),
        ):
            with self.subTest(table=table):
                with sqlite3.connect(self.gateway) as db:
                    original = db.execute(f"SELECT {field} FROM {table} WHERE {predicate}").fetchone()[0]
                self.execute(self.gateway, f"UPDATE {table} SET {field}=? WHERE {predicate}", ("invalid",))
                with self.assertRaises(RegistryError):
                    provision.validate()
                self.execute(self.gateway, f"UPDATE {table} SET {field}=? WHERE {predicate}", (original,))
                provision.validate()


if __name__ == "__main__":
    unittest.main()
