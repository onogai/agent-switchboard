"""Registry deployment gate and single transaction regression tests."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gateway import host_deployments as hd
from gateway.registry import Registry, RegistryError


def descriptor(required=None):
    return {"name": "status", "description": "Read status",
            "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}},
                            "required": required or []},
            "annotations": {"readOnlyHint": True, "destructiveHint": False,
                            "openWorldHint": False}}


class HostDeploymentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.r = Registry.provision(Path(self.temp.name) / "gateway.sqlite3", private_unattended=False)

    def reserve(self):
        return hd.reserve_source(self.r._connect, "example", "/mcp")

    def begin(self, suffix):
        row = hd.begin_cutover(self.r._connect, "example", suffix*32, suffix*32)
        return {"operation_id": row["operation_id"], "generation": row["generation"],
                "version": row["candidate_version"]}

    def source(self):
        with self.r._connect() as db:
            return dict(db.execute("SELECT * FROM sources WHERE id='example'").fetchone())

    def commit(self, deployment, tool=None):
        return self.r._store_discovery(self.source(), [tool or descriptor()], deployment=deployment)

    def initial(self):
        self.reserve()
        first = self.begin("a")
        self.assertTrue(self.commit(first))
        hd.open_committed_gate(self.r._connect, "example", first)
        self.r.set_tool("example/status", {"review": True, "grants": ["interactive"]})
        return first

    def test_reservation_and_owned_protection(self):
        row = self.reserve()
        self.assertEqual(row, self.reserve())
        self.assertEqual(self.source()["url"], "http://mcp-host:8100/mcp")
        self.assertEqual(self.source()["trusted"], 0)
        self.r.set_source("foreign", url="http://example.test/mcp")
        with self.assertRaises(RegistryError):
            hd.reserve_source(self.r._connect, "foreign", "/mcp")
        with self.assertRaises(RegistryError):
            self.r.set_source("example", url="http://other.test/mcp")
        with self.assertRaises(RegistryError):
            self.r.set_source("example", trusted=True)
        with self.assertRaises(RegistryError):
            self.r.delete_source("example", expected_revision=self.source()["revision"], confirm=True)
        with self.assertRaises(RegistryError):
            self.r.rebind_source("example", self.source()["url"], "http://other.test/mcp", ["status"])

    def test_atomic_commit_and_stale_discovery(self):
        previous = self.initial()
        self.assertIsNotNone(self.r.public_tool("example_status", "interactive"))
        stale = self.source()
        candidate = self.begin("b")
        self.assertIsNone(self.r.public_tool("example_status", "interactive"))
        self.assertIsNone(self.r._execution_row("example/status", "interactive"))
        self.assertEqual(self.r._refresh_sources({"example"}), [])
        self.assertFalse(self.r._store_discovery(stale, [descriptor(["id"])]))
        self.assertFalse(self.commit(previous))
        with patch.object(hd, "commit_candidate_marker", side_effect=RuntimeError("crash before commit")):
            with self.assertRaises(RuntimeError):
                self.commit(candidate, descriptor(["id"]))
        state = hd.get_deployment(self.r._connect, "example")
        self.assertEqual(state["committed_operation"], previous["operation_id"])
        self.assertEqual(next(t for t in self.r.tools() if t["id"] == "example/status")["status"], "active")
        with self.assertRaises(RegistryError):
            hd.open_committed_gate(self.r._connect, "example", candidate)
        self.assertTrue(self.commit(candidate, descriptor(["id"])))
        state = hd.get_deployment(self.r._connect, "example")
        self.assertEqual(state["committed_operation"], candidate["operation_id"])
        self.assertTrue(state["gate_closed"])
        self.assertEqual(next(t for t in self.r.tools() if t["id"] == "example/status")["status"], "review")
        self.assertFalse(self.commit(candidate))
        hd.open_committed_gate(self.r._connect, "example", candidate)
        self.assertIsNone(self.r.public_tool("example_status", "interactive"))
        self.assertFalse(self.r._store_discovery(stale, [descriptor()]))

    def test_physical_fence_invalidates_pending_and_committed_publication(self):
        old = self.initial()
        candidate = self.begin("b")
        hd.fence_physical_transition(self.r._connect)
        self.assertFalse(self.commit(candidate))
        state = hd.get_deployment(self.r._connect, "example")
        self.assertEqual(old["version"], state["committed_version"])
        self.assertTrue(state["gate_closed"])
        restore = {"operation_id": state["operation_id"], "generation": state["generation"],
                   "version": old["version"]}
        self.assertTrue(self.r._store_discovery(self.source(), [descriptor()], restore=restore))
        candidate = self.begin("c")
        self.assertTrue(self.commit(candidate))
        hd.fence_physical_transition(self.r._connect)
        with self.assertRaises(RegistryError):
            hd.open_committed_gate(self.r._connect, "example", candidate)
        state = hd.get_deployment(self.r._connect, "example")
        self.assertEqual(candidate["version"], state["committed_version"])
        self.assertTrue(state["gate_closed"])
        self.assertIsNone(self.r.public_tool("example_status", "interactive"))
        self.assertFalse(self.r._store_discovery(self.source(), [descriptor()],
                                                restore={**candidate, "version": candidate["version"]}))

    def test_verified_restore_keeps_previous_commit_and_grants(self):
        previous = self.initial()
        candidate = self.begin("b")
        self.r.set_source("example", enabled=False)
        restore = {**candidate, "version": previous["version"]}
        self.assertTrue(self.r._store_discovery(self.source(), [descriptor()], restore=restore))
        row = hd.get_deployment(self.r._connect, "example")
        self.assertEqual(row["committed_operation"], previous["operation_id"])
        self.assertEqual(row["committed_version"], previous["version"])
        self.assertFalse(row["gate_closed"])
        self.assertFalse(self.source()["enabled"])
        self.r.set_source("example", enabled=True)
        self.assertIsNotNone(self.r.public_tool("example_status", "interactive"))
        self.assertFalse(self.commit(candidate))

    def test_removal_preserves_intent_and_allows_reinstall(self):
        self.initial()
        removal = self.begin("b")
        hd.commit_uninstall(self.r._connect, "example", removal)
        self.assertFalse(self.source()["enabled"])
        self.assertTrue(hd.get_deployment(self.r._connect, "example")["gate_closed"])
        self.assertIsNone(self.r.public_tool("example_status", "interactive"))
        self.r.set_source("example", enabled=False)
        self.assertEqual(self.reserve()["port"], 8100)
        candidate = self.begin("c")
        self.assertTrue(self.commit(candidate))
        hd.open_committed_gate(self.r._connect, "example", candidate)
        self.assertFalse(self.source()["enabled"])
        self.r.set_source("example", enabled=True)
        self.assertIsNotNone(self.r.public_tool("example_status", "interactive"))

    def test_operator_disabled_discovery(self):
        self.initial()
        candidate = self.begin("c")
        self.r.set_source("example", enabled=False)
        self.assertTrue(self.commit(candidate))
        self.assertFalse(self.source()["enabled"])
        hd.open_committed_gate(self.r._connect, "example", candidate)
        self.assertIsNone(self.r.public_tool("example_status", "interactive"))
        self.r.set_source("example", enabled=True)
        self.assertIsNotNone(self.r.public_tool("example_status", "interactive"))

    def test_upgrade_preserves_existing_registry(self):
        self.r.set_source("foreign", url="http://example.test/mcp")
        with self.r._connect() as db:
            db.execute("DROP TABLE host_deployments")
        self.assertTrue(self.r.upgrade_required())
        self.r.upgrade()
        self.assertFalse(self.r.upgrade_required())
        self.assertTrue(any(s["id"] == "foreign" for s in self.r.sources()))
        self.reserve()


if __name__ == "__main__":
    unittest.main()
