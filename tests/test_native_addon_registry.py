"""Atomic native integration registration on the ordinary Registry."""
import tempfile
import unittest
from pathlib import Path

from gateway.registry import Registry, RegistryError
from tests.key_fixture import key_environment

TOKEN = "fixture_" + "a" * 40
URL = "http://tasks:8776/mcp"
TOOL = {"name": "read", "description": "Read fixture", "inputSchema": {"type": "object"}}


class NativeAddonRegistryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.enterContext(key_environment())
        self.registry = Registry.provision(Path(temporary.name) / "registry.sqlite3",
                                           private_unattended=False)

    def register(self, **overrides):
        data = dict(addon_id="tasks", name="Tasks", url=URL, auth_type="none")
        data.update(overrides)
        self.registry.register_native_addon("tasks", **data)

    def source(self):
        return next(x for x in self.registry.sources() if x["id"] == "tasks")

    def test_registration_is_atomic_and_retries(self):
        r = self.registry
        self.assertFalse(r.check_native_addon("tasks"))
        with self.assertRaises(RegistryError):
            self.register(panel={"title": "Tasks", "url": "http://foreign:8776/ui"})
        self.assertFalse(r.check_native_addon("tasks"))
        self.assertFalse(any(x["id"] == "tasks" for x in r.sources()))
        self.register(auth_type="bearer", token=TOKEN,
                      panel={"title": "Tasks", "url": "http://tasks:8776/ui", "token": TOKEN})
        before = self.source()
        self.register(auth_type="bearer", token=TOKEN,
                      panel={"title": "Tasks", "url": "http://tasks:8776/ui", "token": TOKEN})
        self.assertEqual(self.source()["revision"], before["revision"])
        self.assertEqual(r.ui_target("tasks")["token"], TOKEN)
        self.assertTrue(r.check_native_addon("tasks"))
        self.register()
        self.assertFalse(self.source()["auth_configured"])
        self.assertIsNone(r.ui_target("tasks"))
        r.remove_native_addon("tasks")
        r.remove_native_addon("tasks")
        self.assertFalse(r.check_native_addon("tasks"))

    def test_existing_unmanaged_source_cannot_be_adopted(self):
        self.registry.set_source("tasks", url=URL)
        with self.assertRaises(RegistryError):
            self.register()
        with self.assertRaises(RegistryError):
            self.registry.remove_native_addon("tasks")
        self.assertIsNone(self.source()["addon"])

    def test_mapped_source_repointed_externally_is_not_owned(self):
        self.register()
        self.registry.set_source("tasks", url="http://foreign:8776/mcp")
        with self.assertRaises(RegistryError):
            self.register()
        with self.assertRaises(RegistryError):
            self.registry.remove_native_addon("tasks")

    def test_same_owned_instance_keeps_approval_and_grants(self):
        r = self.registry
        self.register()
        r._store_discovery({"id": "tasks", "bootstrap": 0}, [TOOL])
        r.set_tool("tasks/read", {"review": True, "grants": ["interactive"]})
        r.set_source("tasks", enabled=False)
        self.register(url="http://tasks:8776/changed", auth_type="bearer", token=TOKEN)
        row = next(t for t in r.tools() if t["id"] == "tasks/read")
        self.assertEqual(row["approval_status"], "active")
        self.assertEqual(row["grants"], ["interactive"])
        self.assertFalse(self.source()["enabled"])
        # Ordinary bearer origin safeguards continue to apply.
        with self.assertRaises(RegistryError):
            self.register(url="http://tasks:8777/changed", auth_type="bearer", token=TOKEN)
        self.assertTrue(r.check_native_addon("tasks"))
