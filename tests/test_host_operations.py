import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from gateway.host_operations import OperationError, OperationStore


class HostOperationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = OperationStore(Path(self.temp.name) / "host.sqlite3")
        self.store.provision()
        self.store.put_recipe("example", {"commit": "a"*40, "command": ["server"]})

    def prepare(self, action="install", target="target"):
        return self.store.prepare(action, target, None if action == "uninstall" else "example")

    def approve(self, row, actor="manager-pin"):
        return self.store.decide(row["id"], row["digest"], approve=True, actor=actor)

    def test_passive_and_snapshot(self):
        self.assertFalse(self.store.runtime_enabled())
        with self.assertRaises(OperationError):
            self.prepare()
        self.store.set_runtime(True)
        row = self.prepare()
        self.store.put_recipe("example", {"commit": "b"*40, "command": ["new"]})
        self.store.delete_recipe("example")
        self.assertEqual(self.store.get(row["id"]), row)
        self.assertEqual(row["snapshot"]["recipe"]["commit"], "a"*40)
        self.assertEqual(row["snapshot"]["recipe"]["id"], "target")
        with self.assertRaises(OperationError):
            self.approve(row, actor="control:interactive")
        with self.assertRaises(OperationError):
            self.store.decide(row["id"], "wrong", approve=True, actor="manager-pin")
        self.approve(row)
        with self.assertRaises(OperationError):
            self.approve(row)

    def test_serial_claim_and_stale_approval(self):
        self.store.set_runtime(True)
        first, stale = self.prepare(), self.prepare()
        self.approve(first)
        self.approve(stale, actor="local-operator")
        with ThreadPoolExecutor(max_workers=2) as pool:
            rows = list(pool.map(lambda _: self.store.claim(), range(2)))
        self.assertEqual([row["id"] for row in rows if row], [first["id"]])
        self.assertEqual(self.store.running()["id"], first["id"])
        self.assertIsNone(self.store.claim())
        self.store.phase(first["id"], "cutover")
        self.assertEqual(self.store.running()["phase"], "cutover")
        # A new worker sees interrupted work instead of replaying it.
        reopened = OperationStore(self.store.path)
        self.assertIsNone(reopened.claim())
        reopened.finish(first["id"], committed=True, outcome="verified registry marker")
        reopened.finish(first["id"], committed=True, outcome="idempotent catchup")
        self.assertIsNone(reopened.claim())
        self.assertEqual(reopened.get(stale["id"])["status"], "cancelled")
        update = self.prepare("update")
        self.assertEqual(update["expected_revision"], 1)

    def test_disable_and_failure(self):
        self.store.set_runtime(True)
        first, queued = self.prepare(), self.prepare(target="other")
        self.approve(first)
        self.approve(queued)
        self.assertEqual(self.store.claim()["id"], first["id"])
        self.store.set_runtime(False)
        self.assertEqual(self.store.get(queued["id"])["status"], "cancelled")
        self.assertEqual(self.store.running()["id"], first["id"])
        with self.assertRaises(OperationError):
            self.store.set_runtime(True)
        self.store.finish(first["id"], committed=False, outcome="cancelled preparation")
        self.store.set_runtime(True)
        self.assertEqual(self.prepare()["expected_revision"], 0)

    def test_deferred_candidate_does_not_block_other_sources(self):
        self.store.set_runtime(True)
        first = self.prepare()
        self.approve(first)
        self.store.claim()
        self.store.finish(first["id"], committed=True, outcome="installed")
        self.store.set_enabled("target", False)
        update = self.prepare("update")
        self.approve(update)
        self.store.claim()
        self.store.phase(update["id"], "prepared")
        self.store.defer(update["id"])
        self.assertIsNone(self.store.running())
        self.assertFalse(self.store.installation("target")["enabled"])
        with self.assertRaises(OperationError):
            self.prepare("update")
        other = self.prepare(target="other")
        self.approve(other)
        self.assertEqual(self.store.claim()["id"], other["id"])
        self.store.finish(other["id"], committed=True, outcome="installed")
        resumed = self.store.claim_deferred("target")
        self.assertEqual(resumed["id"], update["id"])
        self.assertEqual(resumed["phase"], "prepared")
        self.assertTrue(self.store.installation("target")["enabled"])

    def test_uninstall_reinstall_revision(self):
        self.store.set_runtime(True)
        install = self.prepare()
        self.approve(install)
        self.store.claim()
        self.store.finish(install["id"], committed=True, outcome="verified")
        self.store.set_runtime(False)
        remove = self.prepare("uninstall")
        self.approve(remove, actor="local-operator")
        self.store.claim()
        self.store.finish(remove["id"], committed=True, outcome="verified")
        self.store.set_runtime(True)
        reinstall = self.prepare()
        self.assertEqual(reinstall["expected_revision"], 2)


if __name__ == "__main__":
    unittest.main()
