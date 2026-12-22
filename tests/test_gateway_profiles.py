"""Profile lifecycle, isolation, and authoritative discovery reconciliation."""
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.key_fixture import key_environment

from gateway.registry import Registry, RegistryAccessDenied, RegistryConflict, RegistryError


def descriptor(name="forecast"):
    return {"name": name, "description": "Weather forecast", "inputSchema": {
        "type": "object", "properties": {"city": {"type": "string"}},
        "additionalProperties": False,
    }}


class ProfileRegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        with patch.dict(os.environ, {"GATEWAY_BOOTSTRAP_LEGACY_SOURCES": "0",
                                      "GATEWAY_MINIMAL_LOCAL_TOOLS": "1"}):
            self.registry = Registry.provision(Path(self.tmp.name) / "registry.db", private_unattended=False)

    def source(self):
        with self.registry._connect() as db:
            return dict(db.execute("SELECT * FROM sources WHERE id='weather'").fetchone())

    def discovered(self):
        self.registry.set_source("weather", url="http://example.test/mcp")
        self.assertTrue(self.registry._store_discovery(self.source(), [descriptor()]))

    def test_fresh_installer_profiles_have_private_unattended_only(self):
        root = Path(self.tmp.name) / "fresh-install"
        root.mkdir()
        path = root / "registry.db"
        with key_environment():
            def start(_):
                r = Registry(path)
                return r.private_profile_token("unattended")
            # Routine opening preserves the credential and settings.
            r = Registry.provision(path)
            token = r.private_profile_token("unattended")
            self.assertEqual("unattended", r.authenticate_private_token(token))
            self.assertFalse(r.profile_oauth_enabled("unattended"))
            self.assertTrue(r.profile_oauth_enabled("interactive"))
            with self.assertRaises(RegistryAccessDenied):
                r.private_profile_token("interactive")
            with ThreadPoolExecutor(max_workers=4) as pool:
                self.assertEqual({token}, set(pool.map(start, range(4))))
            r.set_profile("unattended", public_oauth_enabled=True, private_token_enabled=False)
            self.assertEqual(r.profiles(), Registry(path).profiles())
            # Turning on the installer defaults must not change existing rows.
            self.assertEqual(self.registry.profiles(), Registry(self.registry.path).profiles())
            self.assertTrue(self.registry.profile_oauth_enabled("unattended"))
            self.assertFalse(next(p for p in self.registry.profiles() if p["id"]=="unattended")["private_token_enabled"])

    def test_interrupted_provisioning_is_not_retried_or_repaired(self):
        root = Path(self.tmp.name) / "failed-install"
        root.mkdir()
        path = root / "registry.db"
        with patch.dict(os.environ, {"GATEWAY_MASTER_KEY_FILE": ""}):
            with self.assertRaisesRegex(RegistryError, "Cannot initialize private MCP credential"):
                Registry.provision(path)
        with key_environment():
            with self.assertRaises(RegistryError):
                Registry.provision(path)
            with self.assertRaises(RegistryError):
                Registry(path).validate()

    def test_default_profiles_and_new_named_endpoints(self):
        r = self.registry
        self.assertEqual({"interactive", "unattended"}, {p["id"] for p in r.profiles()})
        self.assertTrue(r.profile_enabled("interactive"))
        self.assertFalse(r.profile_enabled("maintenance"))
        r.create_profile("maintenance", "Local agent")
        self.assertTrue(r.profile_enabled("maintenance"))
        self.discovered()
        r.set_tool("weather/forecast", {"review": True, "grants": ["maintenance"]})
        self.assertIsNotNone(r.public_tool("weather_forecast", "maintenance"))
        self.assertIsNone(r.public_tool("weather_forecast", "interactive"))
        stale_reference = r.public_tool("weather_forecast", "maintenance")
        r.set_profile("maintenance", label="Operations", enabled=False)
        self.assertFalse(r.profile_enabled("maintenance"))
        self.assertIsNone(r.public_tool("weather_forecast", "maintenance"))
        with self.assertRaises(RegistryError):
            asyncio.run(stale_reference.run({"city": "Madrid"}))
        self.assertEqual(["maintenance"],
                         next(t for t in r.tools() if t["id"] == "weather/forecast")["grants"])
        r.set_profile("maintenance", enabled=True)
        self.assertIsNotNone(r.public_tool("weather_forecast", "maintenance"))
        result = r.delete_profile("maintenance")
        self.assertEqual(1, result["grants_removed"])
        self.assertFalse(r.profile_enabled("maintenance"))
        self.assertEqual([], next(t for t in r.tools() if t["id"] == "weather/forecast")["grants"])

    def test_restart_preserves_registered_profiles_and_grants(self):
        r = self.registry
        self.discovered()
        r.create_profile("maintenance", "Maintenance")
        r.set_tool("weather/forecast", {"review": True, "grants": ["maintenance"]})
        before = r.tools()
        reopened = Registry(r.path)
        self.assertEqual(r.profiles(), reopened.profiles())
        self.assertEqual(before, reopened.tools())
        self.assertIsNotNone(reopened.public_tool("weather_forecast", "maintenance"))

    def test_invalid_profiles_and_legacy_deletion_are_rejected(self):
        r = self.registry
        for profile_id in ("", "../admin", "Has Capitals", "local/tool", "-bad"):
            with self.assertRaises(RegistryError):
                r.create_profile(profile_id, "Test")
        with self.assertRaises(RegistryError):
            r.delete_profile("interactive")
        with self.assertRaises(RegistryConflict):
            r.create_profile("interactive", "Duplicate")
        self.discovered()
        with self.assertRaises(RegistryError):
            r.set_tool("weather/forecast", {"grants": ["unknown"]})

    def test_private_profile_token_lifecycle_and_redaction(self):
        r = self.registry
        with key_environment():
            initial = next(p for p in r.profiles() if p["id"] == "unattended")
            self.assertTrue(initial["public_oauth_enabled"])
            self.assertFalse(initial["private_token_enabled"])
            with self.assertRaises(RegistryAccessDenied):
                r.private_profile_token("unattended")
            r.set_profile("unattended", private_token_enabled=True)
            token = r.private_profile_token("unattended")
            self.assertEqual("unattended", r.authenticate_private_token(token))
            r.set_profile("interactive", private_token_enabled=True)
            self.assertNotEqual(token, r.private_profile_token("interactive"))
            r.set_profile("unattended", private_token_enabled=False)
            with self.assertRaises(RegistryAccessDenied):
                r.authenticate_private_token(token)
            with self.assertRaises(RegistryAccessDenied):
                r.private_profile_token("unattended")
            r.set_profile("unattended", private_token_enabled=True, public_oauth_enabled=False)
            self.assertEqual(token, r.private_profile_token("unattended"))
            self.assertFalse(r.profile_oauth_enabled("unattended"))
            self.assertTrue(r.profile_oauth_enabled("interactive"))
            r.set_profile("unattended", enabled=False)
            with self.assertRaises(RegistryAccessDenied):
                r.authenticate_private_token(token)
            r.set_profile("unattended", enabled=True, label="Automation")
            with patch.dict(os.environ, {"GATEWAY_BOOTSTRAP_LEGACY_SOURCES": "0"}):
                reopened = Registry(r.path)
            self.assertEqual(token, reopened.private_profile_token("unattended"))
            with r._connect() as db:
                row = db.execute("SELECT * FROM profiles WHERE id='unattended'").fetchone()
                self.assertNotIn(token, json.dumps(dict(row)))
                self.assertNotEqual(token, row["private_token_ciphertext"])
                self.assertNotIn(row["private_token_ciphertext"], json.dumps(r.audit()))
                self.assertNotIn(row["private_token_digest"], json.dumps(r.audit()))
            self.assertNotIn(token, json.dumps(r.profiles()))
            for bad in ("", "x" * 43, token + " ", None):
                with self.assertRaises(RegistryAccessDenied):
                    r.authenticate_private_token(bad)

    def test_private_profile_delete_recreate_does_not_restore_token(self):
        r = self.registry
        with key_environment():
            r.create_profile("local-agent", "Local agent")
            r.set_profile("local-agent", private_token_enabled=True)
            old = r.private_profile_token("local-agent")
            r.delete_profile("local-agent")
            r.create_profile("local-agent", "Local agent")
            r.set_profile("local-agent", private_token_enabled=True)
            self.assertNotEqual(old, r.private_profile_token("local-agent"))
            with self.assertRaises(RegistryAccessDenied):
                r.authenticate_private_token(old)

    def test_private_profile_concurrent_enable_is_idempotent(self):
        r = self.registry
        with key_environment():
            def enable(_):
                r.set_profile("unattended", private_token_enabled=True)
                return r.private_profile_token("unattended")
            with ThreadPoolExecutor(max_workers=4) as pool:
                self.assertEqual(1, len(set(pool.map(enable, range(8)))))

    def test_private_profile_unavailable_key_fails_closed(self):
        r = self.registry
        with patch.dict(os.environ, {"GATEWAY_MASTER_KEY_FILE": ""}):
            with self.assertRaises(RegistryError):
                r.set_profile("unattended", private_token_enabled=True)
            self.assertFalse(next(p for p in r.profiles() if p["id"] == "unattended")["private_token_enabled"])
        with key_environment():
            r.set_profile("unattended", private_token_enabled=True)
            token = r.private_profile_token("unattended")
        with patch.dict(os.environ, {"GATEWAY_MASTER_KEY_FILE": ""}):
            with self.assertRaises(RegistryAccessDenied):
                r.authenticate_private_token(token)
            with self.assertRaises(RegistryAccessDenied):
                r.private_profile_token("unattended")
            with self.assertRaises(RegistryAccessDenied):
                r.set_profile("unattended", private_token_enabled=True)

    def test_omitted_contract_and_variant_retain_grants_across_restart(self):
        r = self.registry
        self.discovered()
        r.set_tool("weather/forecast", {"review": True, "grants": ["interactive"]})
        variant = r.create_variant("weather/forecast",
            public_name="weather_fixed", description="Fixed city",
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            fixed_args={"city": "Madrid"})
        r.set_tool(variant["id"], {"grants": ["unattended"]})
        self.assertTrue(r._store_discovery(self.source(), []))
        missing = {t["id"]: t for t in r.tools() if t["source_id"] == "weather"}
        self.assertEqual({"weather/forecast", variant["id"]}, set(missing))
        self.assertEqual({"missing"}, {t["status"] for t in missing.values()})
        self.assertEqual({"active"}, {t["approval_status"] for t in missing.values()})
        self.assertEqual(["interactive"], missing["weather/forecast"]["grants"])
        self.assertEqual(["unattended"], missing[variant["id"]]["grants"])
        self.assertEqual([], r.public_tools("interactive", {"weather"}))
        self.assertEqual([], r.public_tools("unattended", {"weather"}))
        self.assertEqual("online", self.source()["status"])
        reopened = Registry(Path(self.tmp.name) / "registry.db")
        self.assertEqual(missing, {t["id"]: t for t in reopened.tools() if t["source_id"] == "weather"})
        r._store_discovery(self.source(), [descriptor()])
        row = next(t for t in r.tools() if t["id"] == "weather/forecast")
        self.assertEqual("active", row["status"])
        self.assertEqual(["interactive"], row["grants"])
        self.assertEqual(["unattended"], r.executable_profiles(variant["id"]))

    def test_stale_discovery_cannot_delete_current_tools(self):
        r = self.registry
        self.discovered()
        original = self.source()
        r.set_source("weather", url="http://new.example.test/mcp")
        self.assertNotEqual(original["revision"], self.source()["revision"])
        self.assertFalse(r._store_discovery(original, []))
        self.assertTrue(any(t["id"] == "weather/forecast" for t in r.tools()))
        self.assertEqual("pending", self.source()["status"])

    def test_successful_discovery_requires_enabled_source(self):
        r = self.registry
        self.discovered()
        r.set_source("weather", enabled=False)
        self.assertFalse(r._store_discovery(self.source(), []))
        self.assertTrue(any(t["id"] == "weather/forecast" for t in r.tools()))


if __name__ == "__main__":
    unittest.main()
