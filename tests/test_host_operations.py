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
        return self.store.create_request(action, target, None if action == "uninstall" else "example")

    def approve(self, row, actor="manager-pin"):
        return self.store.decide_request(row["id"], row["digest"], approve=True, actor=actor)

    def test_passive_and_snapshot(self):
        self.assertFalse(self.store.runtime_activation_requested())
        with self.assertRaises(OperationError):
            self.prepare()
        self.store.set_runtime_intent(True)
        row = self.prepare()
        self.store.put_recipe("example", {"commit": "b"*40, "command": ["new"]})
        self.store.delete_recipe("example")
        self.assertEqual(self.store.get_operation(row["id"]), row)
        self.assertEqual(row["snapshot"]["recipe"]["commit"], "a"*40)
        self.assertEqual(row["snapshot"]["recipe"]["id"], "target")
        self.assertEqual(row["snapshot"]["recipe_id"], "example")
        with self.assertRaises(OperationError):
            self.approve(row, actor="control:interactive")
        with self.assertRaises(OperationError):
            self.store.decide_request(row["id"], "wrong", approve=True, actor="manager-pin")
        self.approve(row)
        with self.assertRaises(OperationError):
            self.approve(row)

    def test_stale_pending_is_visible_but_no_longer_decidable(self):
        self.store.set_runtime_intent(True)
        first, stale = self.prepare(), self.prepare()
        self.assertTrue(self.store.get_operation(stale["id"], decision_state=True)["decision_current"])
        self.approve(first)
        self.store.claim_approved_request()
        self.store.record_outcome(first["id"], committed=True, outcome="installed")
        row = self.store.get_operation(stale["id"], decision_state=True)
        self.assertEqual(row["status"], "pending")
        self.assertFalse(row["decision_current"])
        self.assertFalse(next(r for r in self.store.list_operations(decision_state=True)
                              if r["id"] == stale["id"])["decision_current"])
        with self.assertRaises(OperationError):
            self.approve(stale)

    def test_serial_claim_and_stale_approval(self):
        self.store.set_runtime_intent(True)
        first, stale = self.prepare(), self.prepare()
        self.approve(first)
        self.approve(stale, actor="local-operator")
        with ThreadPoolExecutor(max_workers=2) as pool:
            rows = list(pool.map(lambda _: self.store.claim_approved_request(), range(2)))
        self.assertEqual([row["id"] for row in rows if row], [first["id"]])
        self.assertEqual(self.store.running_operation()["id"], first["id"])
        self.assertIsNone(self.store.claim_approved_request())
        self.store.set_operation_phase(first["id"], "cutover")
        self.assertEqual(self.store.running_operation()["phase"], "cutover")
        # A new worker sees interrupted work instead of replaying it.
        reopened = OperationStore(self.store.path)
        self.assertIsNone(reopened.claim_approved_request())
        reopened.record_outcome(first["id"], committed=True, outcome="verified registry marker")
        reopened.record_outcome(first["id"], committed=True, outcome="idempotent catchup")
        self.assertIsNone(reopened.claim_approved_request())
        self.assertEqual(reopened.get_operation(stale["id"])["status"], "cancelled")
        update = self.prepare("update")
        self.assertEqual(update["expected_revision"], 1)

    def test_disable_and_failure(self):
        self.store.set_runtime_intent(True)
        first, queued = self.prepare(), self.prepare(target="other")
        self.approve(first)
        self.approve(queued)
        self.assertEqual(self.store.claim_approved_request()["id"], first["id"])
        self.store.set_runtime_intent(False)
        self.assertEqual(self.store.get_operation(queued["id"])["status"], "cancelled")
        self.assertEqual(self.store.running_operation()["id"], first["id"])
        with self.assertRaises(OperationError):
            self.store.set_runtime_intent(True)
        self.store.record_outcome(first["id"], committed=False, outcome="cancelled preparation")
        self.store.set_runtime_intent(True)
        self.assertEqual(self.prepare()["expected_revision"], 0)

    def test_lifecycle_disable_immediately_blocks_new_approvals_and_claims(self):
        self.store.set_runtime_intent(True)
        pending = self.prepare()
        queued = self.prepare(target="other")
        self.approve(queued)
        request = self.store.queue_lifecycle("disable")
        self.assertEqual(request, self.store.queue_lifecycle("disable"))
        with self.assertRaises(OperationError):
            self.prepare(target="third")
        with self.assertRaises(OperationError):
            self.approve(pending)
        self.assertIsNone(self.store.claim_approved_request())
        claimed = self.store.claim_lifecycle()
        self.assertEqual(request["id"], claimed["id"])
        with self.assertRaises(OperationError):
            self.store.queue_lifecycle("enable")
        self.store.set_runtime_intent(False)
        self.store.finish_lifecycle(claimed["id"], succeeded=True, outcome="passive")
        self.assertEqual(self.store.get_operation(queued["id"])["status"], "cancelled")
        self.assertEqual(self.store.queue_lifecycle("enable")["status"], "queued")

    def test_deferred_candidate_does_not_block_other_sources(self):
        self.store.set_runtime_intent(True)
        first = self.prepare()
        self.approve(first)
        self.store.claim_approved_request()
        self.store.record_outcome(first["id"], committed=True, outcome="installed")
        self.store.set_installation_enabled("target", False)
        update = self.prepare("update")
        self.approve(update)
        self.store.claim_approved_request()
        self.store.set_operation_phase(update["id"], "prepared")
        self.store.defer_prepared_request(update["id"])
        self.assertIsNone(self.store.running_operation())
        self.assertFalse(self.store.installation_record("target")["enabled"])
        with self.assertRaises(OperationError):
            self.prepare("update")
        other = self.prepare(target="other")
        self.approve(other)
        self.assertEqual(self.store.claim_approved_request()["id"], other["id"])
        self.store.record_outcome(other["id"], committed=True, outcome="installed")
        resumed = self.store.claim_deferred_request("target")
        self.assertEqual(resumed["id"], update["id"])
        self.assertEqual(resumed["phase"], "prepared")
        self.assertTrue(self.store.installation_record("target")["enabled"])

    def test_empty_reservation_is_not_a_lifecycle_target(self):
        self.store.set_runtime_intent(True)
        self.prepare()
        for action in ("start", "stop", "restart"):
            with self.assertRaises(OperationError):
                self.store.queue_lifecycle(action, "target")

    def test_uninstall_reinstall_revision(self):
        self.store.set_runtime_intent(True)
        install = self.prepare()
        self.approve(install)
        self.store.claim_approved_request()
        self.store.record_outcome(install["id"], committed=True, outcome="verified")
        self.store.set_runtime_intent(False)
        remove = self.prepare("uninstall")
        self.approve(remove, actor="local-operator")
        self.store.claim_approved_request()
        self.store.record_outcome(remove["id"], committed=True, outcome="verified")
        self.store.set_runtime_intent(True)
        reinstall = self.prepare()
        self.assertEqual(reinstall["expected_revision"], 2)


if __name__ == "__main__":
    unittest.main()
