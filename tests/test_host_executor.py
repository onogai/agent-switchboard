"""Executor tests use a deterministic backend and a real Registry/journal."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gateway import host_deployments as hd
from gateway.host_executor import HostExecutor
from gateway.host_worker import HostWorker
from gateway.host_operations import OperationStore
from gateway.host_management import HostManagement
from gateway.registry import Registry, RegistryError


class Interrupted(BaseException):
    pass


def descriptor(required=False):
    return {"name": "status", "description": "Status",
            "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}},
                            "required": ["id"] if required else []},
            "annotations": {"readOnlyHint": True, "destructiveHint": False,
                            "openWorldHint": False}}


class Backend:
    def __init__(self):
        self.versions = {}
        self.rows = {}
        self.actions = []
        self.active = True
        self.fail_prepare = False
        self.fail_select = None
        self.prepare_started = None
        self.prepare_release = None

    async def status(self):
        return {"runtime": {"phase": "active" if self.active else "passive", "enabled": self.active},
                "busy": False, "installations": list(self.rows.values())}

    def update_process(self, row):
        running = self.active and row["installed"] and row["enabled"]
        row["process"] = {"status": "running" if running else "stopped",
                          "generation": row["generation"], "version": row["version"], "pid": 42}

    async def request(self, path, body, **kwargs):
        self.actions.append((path, dict(body)))
        if path == "/prepare":
            if self.prepare_started is not None:
                self.prepare_started.set()
                await self.prepare_release.wait()
                if not self.active:
                    raise RuntimeError("Preparation cancelled")
            if self.fail_prepare:
                raise RuntimeError("dependency build failed")
            key = body["recipe"]["id"], body["version"]
            self.versions[key] = body["port"]
            return {"id": key[0], "version": key[1], "port": body["port"]}
        if path == "/runtime":
            self.active = body["enabled"]
            if not self.active and self.prepare_release is not None:
                self.prepare_release.set()
            for row in self.rows.values():
                self.update_process(row)
            return {}
        target = body["id"]
        if path == "/select":
            prior = self.rows.get(target)
            version = body["version"]
            if version == self.fail_select:
                raise RuntimeError("Cannot restore version")
            row = {"id": target, "version": version, "generation": version,
                   "installed": True, "enabled": body.get("enabled", prior["enabled"] if prior else True),
                   "port": self.versions[target, version]}
            self.rows[target] = row
            self.update_process(row)
        elif path == "/lifecycle":
            row = self.rows[target]
            row["enabled"] = body["action"] != "stop"
            self.update_process(row)
        elif path == "/retire":
            self.rows[target]["installed"] = False
            self.update_process(self.rows[target])
        elif path == "/discard":
            self.versions.pop((target, body["version"]), None)
            row = self.rows.get(target)
            if row and row["version"] == body["version"] and not row["installed"]:
                del self.rows[target]
        else:
            raise AssertionError(path)
        return {}


class Executor(HostExecutor):
    async def _probe_mcp(self, source):
        return

    async def _fetch_catalog(self, target):
        row = self.backend.rows[target]
        return hd.owned_source_config(self.connect, target), [descriptor(row["version"] == self.incompatible)], None

    incompatible = None


class ExecutorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.r = Registry.provision(Path(tmp.name)/"gateway.sqlite3", private_unattended=False)
        self.store = OperationStore.for_registry(self.r)
        self.store.provision()
        self.store.set_runtime_intent(True)
        self.management = HostManagement(self.r)
        self.recipe = {"repository": "https://github.com/example/server.git", "commit": "a"*40,
                       "recipe": "python-project", "transport": "stdio", "command": ["server"]}
        self.management.put_recipe("example", self.recipe)
        self.backend = Backend()
        self.e = Executor(self.r, self.store, self.backend, readiness=.5, reconcile=1, drain=.01)
        self.w = HostWorker(self.r, self.store, executor=self.e)

    def approved(self, action):
        op = self.management.create_request(action, "example", None if action == "uninstall" else "example")
        self.management.decide_human(op["id"], op["digest"], approve=True, actor="local-operator")
        return self.store.claim_approved_request()

    async def initial(self):
        op = self.approved("install")
        await self.w.execute(op)
        self.assertEqual(self.store.get_operation(op["id"])["status"], "succeeded")
        self.r.set_tool("example/status", {"review": True, "grants": ["interactive"]})
        return op

    def state(self):
        return hd.get_deployment(self.r._connect, "example")

    def granted(self):
        return self.r.public_tool("example_status", "interactive") is not None

    async def test_reinstall_after_stop_and_uninstall_starts_fresh(self):
        await self.initial()
        self.store.queue_lifecycle("stop", "example")
        await self.w.process_next_lifecycle()
        self.r.set_source("example", enabled=False)
        await self.w.execute(self.approved("uninstall"))
        self.assert_registration_removed()
        candidate = self.approved("install")
        await self.w.execute(candidate)
        self.assertEqual("succeeded", self.store.get_operation(candidate["id"])["status"])
        self.assertTrue(self.store.lifecycle_target("example")["enabled"])
        self.assertTrue(self.backend.rows["example"]["process"]["status"] == "running")
        self.assertFalse(self.granted())
        self.r.set_tool("example/status", {"review": True, "grants": ["interactive"]})
        self.assertTrue(self.granted())

    async def test_slow_preparation_preserves_old_access(self):
        old = await self.initial()
        self.backend.prepare_started = asyncio.Event()
        self.backend.prepare_release = asyncio.Event()
        op = self.approved("update")
        task = asyncio.create_task(self.w.execute(op))
        try:
            await asyncio.wait_for(self.backend.prepare_started.wait(), 2)
            self.assertTrue(self.granted())
            self.assertFalse(self.state()["gate_closed"])
            self.assertEqual(self.backend.rows["example"]["version"], old["id"])
        finally:
            self.backend.prepare_release.set()
            await task
        self.assertEqual(self.store.get_operation(op["id"])["status"], "succeeded")
        self.assertTrue(self.granted())

    async def test_known_incompatible_migration_blocks_rollback(self):
        old = await self.initial()
        self.management.put_recipe("example", {**self.recipe, "commit": "b"*40,
                                          "migration_warning": "Irreversible schema migration"})
        op = self.approved("update")
        with patch.object(hd, "commit_candidate_marker", side_effect=RuntimeError("commit failed")):
            await self.w.execute(op)
        self.assertTrue(self.state()["gate_closed"])
        self.assertEqual(self.state()["committed_version"], old["id"])
        self.assertEqual(self.backend.rows["example"]["version"], op["id"])
        self.assertEqual(self.backend.rows["example"]["process"]["status"], "stopped")
        self.assertTrue(self.store.installation_record("example")["enabled"])
        self.assertIn("automatic rollback prohibited", self.store.get_operation(op["id"])["outcome"])
        with self.assertRaisesRegex(RuntimeError, "automatic rollback prohibited"):
            await self.e.verify_authoritative_version("example")
        self.assertFalse(self.granted())

    async def test_failed_rollback_remains_gated(self):
        old = await self.initial()
        op = self.approved("update")
        self.backend.fail_select = old["id"]
        with patch.object(hd, "commit_candidate_marker", side_effect=RuntimeError("commit failed")):
            await self.w.execute(op)
        self.assertEqual(self.store.get_operation(op["id"])["status"], "failed")
        self.assertIn("recovery failed", self.store.get_operation(op["id"])["outcome"])
        self.assertTrue(self.state()["gate_closed"])
        self.assertFalse(self.granted())
        self.backend.fail_select = None
        self.assertTrue(await self.e.verify_authoritative_version("example"))
        self.assertTrue(self.granted())
        self.assertEqual(self.state()["committed_version"], old["id"])

    async def test_recovery_while_passive_preserves_individual_intent(self):
        old = await self.initial()
        op = self.approved("update")
        with patch.object(hd, "commit_candidate_marker", side_effect=Interrupted):
            with self.assertRaises(Interrupted):
                await self.w.execute(op)
        self.store.set_runtime_intent(False)
        await self.backend.request("/runtime", {"enabled": False})
        await self.w.recover_interrupted_operation()
        self.assertTrue(self.state()["gate_closed"])
        row = self.backend.rows["example"]
        self.assertEqual(row["version"], old["id"])
        self.assertTrue(row["enabled"])
        self.assertEqual(row["process"]["status"], "stopped")
        self.assertTrue(self.store.installation_record("example")["enabled"])
        self.store.set_runtime_intent(True)
        await self.backend.request("/runtime", {"enabled": True})
        self.assertTrue(await self.e.verify_authoritative_version("example"))
        self.assertTrue(self.granted())

    async def test_disable_during_preparation_and_reactivate(self):
        old = await self.initial()
        self.backend.prepare_started = asyncio.Event()
        self.backend.prepare_release = asyncio.Event()
        op = self.approved("update")
        task = asyncio.create_task(self.w.execute(op))
        try:
            await asyncio.wait_for(self.backend.prepare_started.wait(), 2)
            request = self.store.queue_lifecycle("disable")
            await asyncio.wait_for(task, 5)
        finally:
            self.backend.prepare_release.set()
            await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(self.store.lifecycle_requests()[0]["id"], request["id"])
        self.assertEqual(self.store.lifecycle_requests()[0]["status"], "succeeded")
        self.assertEqual(self.store.get_operation(op["id"])["status"], "failed")
        self.assertFalse(self.store.runtime_activation_requested())
        self.assertTrue(self.store.installation_record("example")["enabled"])
        self.assertEqual(self.state()["committed_version"], old["id"])
        self.assertTrue(self.state()["gate_closed"])
        self.assertFalse(self.granted())
        self.store.queue_lifecycle("enable")
        self.assertTrue(await self.w.process_next_lifecycle())
        self.assertEqual(self.store.lifecycle_requests()[0]["status"], "succeeded")
        self.assertTrue(self.granted())
        self.assertEqual(self.backend.rows["example"]["version"], old["id"])

    async def test_individual_lifecycle_defers_and_activates_update(self):
        old = await self.initial()
        self.store.queue_lifecycle("stop", "example")
        await self.w.process_next_lifecycle()
        self.assertFalse(self.granted())
        self.assertFalse(self.store.installation_record("example")["enabled"])
        op = self.approved("update")
        await self.w.execute(op)
        self.assertEqual(self.store.get_operation(op["id"])["status"], "deferred")
        self.assertEqual(self.state()["committed_version"], old["id"])
        self.store.queue_lifecycle("start", "example")
        await self.w.process_next_lifecycle()
        self.assertEqual(self.store.lifecycle_requests()[0]["status"], "succeeded")
        self.assertEqual(self.store.get_operation(op["id"])["status"], "succeeded")
        self.assertTrue(self.granted())

    async def test_deferred_committed_but_gated_is_not_verified_activation(self):
        await self.initial()
        self.store.queue_lifecycle("stop", "example")
        await self.w.process_next_lifecycle()
        op = self.approved("update")
        await self.w.execute(op)
        self.store.queue_lifecycle("start", "example")
        with patch.object(hd, "open_committed_gate", side_effect=RuntimeError("gate failure")), \
                patch.object(self.e, "restore_authoritative_version", side_effect=RuntimeError("unavailable")):
            await self.w.process_next_lifecycle()
        self.assertEqual("succeeded", self.store.get_operation(op["id"])["status"])
        self.assertEqual("failed", self.store.lifecycle_requests()[0]["status"])
        self.assertEqual("closed", self.management.operation(op["id"])["current_deployment_gate"])

    async def test_unrendered_internal_request_never_executes(self):
        op = self.store.create_request("install", "example", "example")
        self.store.decide_request(op["id"], op["digest"], approve=True, actor="local-operator")
        await self.w.execute(self.store.claim_approved_request())
        self.assertEqual(self.store.get_operation(op["id"])["status"], "failed")
        self.assertFalse(any(path == "/prepare" for path, _ in self.backend.actions))

    async def test_preparation_failure_leaves_old_live(self):
        old = await self.initial()
        self.backend.fail_prepare = True
        op = self.approved("update")
        await self.w.execute(op)
        self.assertEqual(self.store.get_operation(op["id"])["status"], "failed")
        self.assertEqual(self.state()["committed_version"], old["id"])
        self.assertTrue(self.granted())
        self.assertEqual(self.backend.rows["example"]["version"], old["id"])

    async def test_rollback_before_atomic_commit(self):
        old = await self.initial()
        op = self.approved("update")
        self.e.incompatible = op["id"]
        original = hd.commit_candidate_marker
        def fail(db, source_id, deployment):
            if deployment["operation_id"] == op["id"]:
                raise RuntimeError("failure before COMMIT")
            return original(db, source_id, deployment)
        with patch.object(hd, "commit_candidate_marker", side_effect=fail):
            await self.w.execute(op)
        self.assertEqual(self.store.get_operation(op["id"])["status"], "failed")
        self.assertEqual(self.state()["committed_version"], old["id"])
        self.assertEqual(self.backend.rows["example"]["version"], old["id"])
        self.assertTrue(self.granted())
        self.assertFalse(self.state()["gate_closed"])

    async def test_physical_fence_before_publication_preserves_authoritative_marker(self):
        old = await self.initial()
        op = self.approved("update")
        original = hd.open_committed_gate
        def fence(connect, target, deployment):
            hd.fence_physical_transition(connect)
            return original(connect, target, deployment)
        # Interruption after the physical fence models Installer stopping
        # the container before recovery can verify the retained version.
        async def unavailable(*args, **kwargs):
            raise RuntimeError("Host unavailable after physical fence")
        with patch.object(hd, "open_committed_gate", side_effect=fence), \
                patch.object(self.e, "restore_authoritative_version", side_effect=unavailable):
            await self.w.execute(op)
        self.assertEqual(op["id"], self.state()["committed_version"])
        self.assertTrue(self.state()["gate_closed"])
        self.assertFalse(self.granted())
        result = self.management.operation(op["id"])
        self.assertTrue(result["deployment_committed"])
        self.assertEqual("closed", result["current_deployment_gate"])
        self.assertTrue(await self.e.verify_authoritative_version("example"))
        self.assertTrue(self.granted())

    async def test_crash_after_commit_recovers_candidate(self):
        await self.initial()
        op = self.approved("update")
        self.e.incompatible = op["id"]
        with patch.object(hd, "open_committed_gate", side_effect=Interrupted):
            with self.assertRaises(Interrupted):
                await self.w.execute(op)
        self.assertEqual(self.store.running_operation()["id"], op["id"])
        self.assertEqual(self.state()["committed_version"], op["id"])
        self.assertTrue(self.state()["gate_closed"])
        self.assertFalse(self.granted())
        count = len([x for x in self.backend.actions if x[0] == "/prepare"])
        await self.w.recover_interrupted_operation()
        self.assertEqual(self.store.get_operation(op["id"])["status"], "succeeded")
        self.assertFalse(self.state()["gate_closed"])
        self.assertEqual(self.backend.rows["example"]["version"], op["id"])
        self.assertFalse(self.granted())  # Legitimate contract review remains.
        self.assertEqual(count, len([x for x in self.backend.actions if x[0] == "/prepare"]))

    async def test_crash_before_commit_restores_predecessor(self):
        old = await self.initial()
        op = self.approved("update")
        self.e.incompatible = op["id"]
        with patch.object(hd, "commit_candidate_marker", side_effect=Interrupted):
            with self.assertRaises(Interrupted):
                await self.w.execute(op)
        self.assertEqual(self.store.running_operation()["id"], op["id"])
        self.assertTrue(self.state()["gate_closed"])
        self.assertEqual(self.state()["committed_version"], old["id"])
        await self.w.recover_interrupted_operation()
        self.assertEqual(self.store.get_operation(op["id"])["status"], "failed")
        self.assertEqual(self.backend.rows["example"]["version"], old["id"])
        self.assertTrue(self.granted())

    async def test_deferred_candidate_and_activation(self):
        old = await self.initial()
        self.store.set_installation_enabled("example", False)
        await self.backend.request("/lifecycle", {"id": "example", "action": "stop"})
        op = self.approved("update")
        await self.w.execute(op)
        self.assertEqual(self.store.get_operation(op["id"])["status"], "deferred")
        self.assertEqual(self.backend.rows["example"]["version"], old["id"])
        self.assertIn(("example", old["id"]), self.backend.versions)
        resumed = self.store.claim_deferred_request("example")
        await self.w.execute(resumed)
        self.assertEqual(self.store.get_operation(op["id"])["status"], "succeeded")
        self.assertEqual(self.state()["committed_version"], op["id"])
        self.assertTrue(self.granted())

    def remove_registration(self):
        source = next(s for s in self.r.sources() if s["id"] == "example")
        return self.r.delete_source("example", expected_revision=source["revision"], confirm=True)

    async def test_remove_retired_registration(self):
        await self.initial()
        with self.assertRaisesRegex(RegistryError, "uninstall"):
            self.remove_registration()
        self.store.queue_lifecycle("stop", "example")
        await self.w.process_next_lifecycle()
        with self.assertRaisesRegex(RegistryError, "uninstall"):
            self.remove_registration()
        removal = self.approved("uninstall")
        await self.e._retire_installation("example")
        state = hd.begin_cutover(self.r._connect, "example", removal["id"], removal["id"])
        hd.commit_uninstall(self.r._connect, "example", self.e._deployment_identity(state))
        self.store.record_outcome(removal["id"], committed=True, outcome="Legacy retirement")
        port = self.state()["port"]
        pending = self.management.create_request("install", "example", "example")
        with self.assertRaisesRegex(RegistryError, "unfinished"):
            self.remove_registration()
        self.management.decide_human(pending["id"], pending["digest"], approve=False, actor="local-operator")
        result = self.remove_registration()
        self.assertTrue(result["deleted"])
        self.assertEqual(result["tools_removed"], 1)
        self.assertEqual(result["grants_removed"], 1)
        self.assertFalse(any(s["id"] == "example" for s in self.r.sources()))
        self.assertFalse(any(t["source_id"] == "example" for t in self.r.tools()))
        self.assertFalse(hd.list_deployments(self.r._connect))
        self.assertEqual(self.store.get_operation(removal["id"])["status"], "succeeded")
        self.assertEqual(self.store.get_operation(pending["id"])["status"], "rejected")
        self.assertIn("example", self.management.list_recipes())
        self.store.queue_lifecycle("disable")
        await self.w.process_next_lifecycle()
        self.store.queue_lifecycle("enable")
        await self.w.process_next_lifecycle()
        self.assertEqual(self.store.lifecycle_requests()[0]["status"], "succeeded")
        reinstall = self.approved("install")
        await self.w.execute(reinstall)
        self.assertEqual(self.store.get_operation(reinstall["id"])["status"], "succeeded")
        self.assertEqual(self.state()["port"], port)
        self.assertFalse(self.granted())  # Explicit removal discarded grants.

    async def test_remove_rejected_reservation_but_not_running_install(self):
        pending = self.management.create_request("install", "example", "example")
        with self.assertRaisesRegex(RegistryError, "unfinished"):
            self.remove_registration()
        self.management.decide_human(pending["id"], pending["digest"], approve=False, actor="local-operator")
        self.assertTrue(self.remove_registration()["deleted"])
        candidate = self.approved("install")
        with self.assertRaisesRegex(RegistryError, "unfinished"):
            self.remove_registration()
        await self.w.execute(candidate)
        self.assertEqual(self.store.get_operation(candidate["id"])["status"], "succeeded")

    def assert_registration_removed(self):
        self.assertFalse(any(s["id"] == "example" for s in self.r.sources()))
        self.assertFalse(any(t["source_id"] == "example" for t in self.r.tools()))
        self.assertFalse(hd.list_deployments(self.r._connect))
        self.assertFalse(self.management.installed())
        self.assertFalse(self.granted())
        self.assertFalse(self.store.installation_record("example")["installed"])
        self.assertNotIn("example", self.backend.rows)

    async def test_uninstall_removes_registration_and_releases_port(self):
        await self.initial()
        old_port = self.state()["port"]
        old_source = hd.owned_source_config(self.r._connect, "example")
        remove = self.approved("uninstall")
        await self.w.execute(remove)
        self.assertEqual(self.store.get_operation(remove["id"])["status"], "succeeded")
        self.assert_registration_removed()
        self.assertTrue(self.r.host_uninstall_committed("example", remove["id"]))
        self.assertIn("example", self.management.list_recipes())
        other = self.management.create_request("install", "other", "example")
        self.assertEqual(hd.get_deployment(self.r._connect, "other")["port"], old_port)
        reinstall = self.approved("install")
        await self.w.execute(reinstall)
        self.assertEqual(self.store.get_operation(reinstall["id"])["status"], "succeeded")
        self.assertNotEqual(self.state()["port"], old_port)
        self.assertGreater(hd.owned_source_config(self.r._connect, "example")["revision"], old_source["revision"])
        self.assertFalse(self.r._store_discovery(old_source, [descriptor()]))
        self.assertFalse(self.granted())

    async def test_crash_after_uninstall_commit_recovers_without_reinstall(self):
        await self.initial()
        remove = self.approved("uninstall")
        with patch.object(self.e, "_finish_uninstall", side_effect=Interrupted):
            with self.assertRaises(Interrupted):
                await self.w.execute(remove)
        self.assertTrue(self.r.host_uninstall_committed("example", remove["id"]))
        self.assertFalse(hd.list_deployments(self.r._connect))
        self.assertEqual(self.store.running_operation()["id"], remove["id"])
        await self.w.recover_interrupted_operation()
        self.assertEqual(self.store.get_operation(remove["id"])["status"], "succeeded")
        self.assert_registration_removed()

    async def test_crash_before_uninstall_commit_restores_predecessor(self):
        old = await self.initial()
        remove = self.approved("uninstall")
        with patch.object(self.r, "commit_host_uninstall", side_effect=Interrupted):
            with self.assertRaises(Interrupted):
                await self.w.execute(remove)
        self.assertFalse(self.r.host_uninstall_committed("example", remove["id"]))
        await self.w.recover_interrupted_operation()
        self.assertEqual(self.store.get_operation(remove["id"])["status"], "failed")
        self.assertEqual(self.state()["committed_version"], old["id"])
        self.assertTrue(self.granted())


if __name__ == "__main__":
    unittest.main()
