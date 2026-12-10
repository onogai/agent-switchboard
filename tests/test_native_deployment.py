"""Unified deployment lifecycle: filesystem and orchestration without Docker."""
from contextlib import ExitStack, nullcontext
from pathlib import Path
import tempfile
import json
import subprocess
import unittest
from unittest.mock import patch

from installer import addon_contract as contract
from installer import addon_deployment as deploy


REPO = "https://github.com/example/native"
A, B = "a" * 40, "b" * 40


class NativeDeploymentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "retained"
        self.root.mkdir(mode=0o700)
        (self.root / "addons").mkdir(mode=0o700)
        self.instance = self.root / "addons" / "native"
        self.state = self.instance / "state"
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(deploy.core, "STATE", self.root))
        for name, result in (("deployment_context", ("1000", "1000")),
                             ("check_namespace", []), ("check_registration", False),
                             ("remove_rows", None), ("owned", []), ("stop_rows", None),
                             ("owned_networks", []), ("remove_networks", None),
                             ("check_runtime", None), ("probe", None), ("register", None)):
            setattr(self, name, self.stack.enter_context(patch.object(deploy, name, return_value=result)))
        self.tip = A
        self.fetch = self.stack.enter_context(patch.object(deploy, "checkout", side_effect=self.checkout))
        self.script = self.stack.enter_context(patch.object(deploy, "run", side_effect=self.run_script))
        self.fail_script = False

    def checkout(self, repository, ref, target, *, commit=None):
        target.mkdir()
        (target / "switchboard-addon.yaml").write_text(
            "id: native\nname: Native\nmcp_port: 8777\nmcp_path: /mcp\n")
        for entry in ("install_addon.sh", "install_standalone.sh"):
            path = target / entry
            path.write_text("#!/bin/sh\n")
            path.chmod(0o700)
        return ref or "main", commit or self.tip

    def run_script(self, script, **kwargs):
        self.assertEqual(script.name, "install_addon.sh")
        self.assertTrue(kwargs["stream"])
        selection = contract.load_selection(self.instance)
        self.assertEqual(selection["repository"], REPO)
        self.assertEqual(kwargs["env"]["SWITCHBOARD_ADDON_STATE_DIR"], str(self.state))
        self.assertEqual(kwargs["env"]["SWITCHBOARD_ADDON_INSTANCE_NAME"], "native")
        self.assertNotIn("CORE_MCP_URL", kwargs["env"])
        (self.state / "retained").write_text(selection["commit"])
        if self.fail_script:
            raise deploy.AddonError("fixture failure after state write")
        return ""

    def test_exact_retry_after_failed_update_and_branch_advance(self):
        deploy.deploy(repository=REPO)
        self.assertEqual(contract.load_selection(self.instance)["commit"], A)
        self.assertFalse((self.instance / "source").exists())
        self.tip = B
        self.fail_script = True
        with self.assertRaises(deploy.AddonError):
            deploy.deploy(name="native")
        self.assertEqual(contract.load_selection(self.instance)["commit"], B)
        self.assertEqual((self.state / "retained").read_text(), B)
        self.tip = "c" * 40
        self.fail_script = False
        deploy.deploy(name="native", exact=True)
        self.assertEqual(self.fetch.call_args.kwargs["commit"], B)
        self.assertEqual(contract.load_selection(self.instance)["commit"], B)
        self.assertEqual(self.probe.call_count, 2)
        self.assertEqual(self.register.call_count, 2)

    def test_failed_first_deployment_preserves_selection(self):
        self.fail_script = True
        with self.assertRaises(deploy.AddonError):
            deploy.deploy(repository=REPO)
        self.assertEqual(contract.load_selection(self.instance)["commit"], A)
        self.fail_script = False
        deploy.deploy(name="native", exact=True)
        self.assertEqual(self.fetch.call_args.kwargs["commit"], A)

    def test_fresh_install_refuses_existing_selection(self):
        deploy.deploy(repository=REPO)
        with self.assertRaises(deploy.AddonError):
            deploy.deploy(repository=REPO)
        self.assertEqual(self.script.call_count, 1)

    def test_update_missing_retained_state_fails_closed(self):
        deploy.deploy(repository=REPO)
        (self.state / "retained").unlink()
        self.state.rmdir()
        with self.assertRaises(OSError):
            deploy.deploy(name="native")
        self.assertFalse(self.state.exists())

    def test_dry_run_does_not_touch_selected_revision_or_state(self):
        deploy.deploy(repository=REPO)
        self.tip = B
        deploy.deploy(name="native", dry_run=True)
        self.assertEqual(contract.load_selection(self.instance)["commit"], A)
        self.assertEqual((self.state / "retained").read_text(), A)
        self.assertEqual(self.script.call_count, 1)
        self.assertEqual(self.remove_rows.call_count, 1)

    def test_switch_ref_preview_update_and_exact_retry(self):
        deploy.deploy(repository=REPO, ref="feature/test")
        old = contract.load_selection(self.instance)
        self.tip = B
        deploy.deploy(name="native", ref="main", dry_run=True)
        self.assertEqual(self.fetch.call_args.args[1], "main")
        self.assertEqual(contract.load_selection(self.instance), old)
        self.assertEqual(self.script.call_count, 1)
        self.assertEqual(self.remove_rows.call_count, 1)

        self.fail_script = True
        with self.assertRaises(deploy.AddonError):
            deploy.deploy(name="native", ref="main")
        selected = contract.load_selection(self.instance)
        self.assertEqual((selected["ref"], selected["commit"]), ("main", B))
        self.tip = "c" * 40
        self.fail_script = False
        deploy.deploy(name="native", exact=True)
        self.assertEqual(self.fetch.call_args.args[1], "main")
        self.assertEqual(self.fetch.call_args.kwargs["commit"], B)

        deploy.deploy(name="native")
        self.assertEqual(self.fetch.call_args.args[1], "main")
        self.assertEqual(contract.load_selection(self.instance)["commit"], self.tip)

    def test_ref_override_failed_checkout_preserves_selection(self):
        deploy.deploy(repository=REPO, ref="feature/test")
        old = contract.load_selection(self.instance)
        self.fetch.side_effect = deploy.AddonError("missing ref")
        with self.assertRaisesRegex(deploy.AddonError, "missing ref"):
            deploy.deploy(name="native", ref="missing")
        self.assertEqual(contract.load_selection(self.instance), old)
        self.assertEqual(self.remove_rows.call_count, 1)

    def test_update_cli_forwards_ref_and_redeploy_rejects_it(self):
        with patch.object(deploy.core, "select_state_root"), \
             patch.object(deploy, "lifecycle_lock", return_value=nullcontext()), \
             patch.object(deploy, "deploy") as run:
            self.assertEqual(deploy.main(["update", "native", "--ref", "main", "--dry-run"]), 0)
            run.assert_called_once_with(name="native", ref="main", exact=False, dry_run=True)
            with self.assertRaises(SystemExit) as exc:
                deploy.main(["redeploy", "native", "--ref", "main"])
            self.assertEqual(exc.exception.code, 2)
        with self.assertRaisesRegex(deploy.AddonError, "Cannot override ref"):
            deploy.deploy(name="native", ref="main", exact=True)

    def test_uninstall_archives_and_dry_run_does_not_mutate(self):
        deploy.deploy(repository=REPO)
        with patch.object(deploy, "manager") as manager:
            deploy.uninstall("native", dry_run=True)
            manager.assert_not_called()
            self.assertTrue(self.instance.exists())
            with self.assertRaisesRegex(deploy.AddonError, "confirm-purge"):
                deploy.uninstall("native", yes=True, purge_data=True)
            manager.assert_not_called()
            manager.side_effect = deploy.AddonError("Registry unavailable")
            with self.assertRaisesRegex(deploy.AddonError, "Registry unavailable"):
                deploy.uninstall("native", yes=True)
            self.assertTrue(self.instance.exists())
            self.assertEqual(self.remove_rows.call_count, 1)
            manager.side_effect = None
            deploy.uninstall("native", yes=True)
        self.assertFalse(self.instance.exists())
        archived, = (self.root / "addons" / ".archives").glob("native-*")
        self.assertEqual((archived / "state" / "retained").read_text(), A)

    def test_uninstall_decline_or_eof_keeps_state(self):
        deploy.deploy(repository=REPO)
        with patch.object(deploy, "manager") as manager:
            with patch("builtins.input", return_value=""):
                with self.assertRaisesRegex(deploy.AddonError, "cancelled"):
                    deploy.uninstall("native")
            with patch("builtins.input", side_effect=EOFError):
                with self.assertRaises(EOFError):
                    deploy.uninstall("native")
            manager.assert_not_called()
        self.assertEqual(self.remove_rows.call_count, 1)
        self.assertEqual((self.state / "retained").read_text(), A)

    def test_uninstall_docker_removal_failure_keeps_state_for_retry(self):
        deploy.deploy(repository=REPO)
        self.remove_rows.side_effect = deploy.AddonError("Docker unavailable")
        with patch.object(deploy, "manager") as manager:
            with self.assertRaisesRegex(deploy.AddonError, "Docker unavailable"):
                deploy.uninstall("native", yes=True)
            self.assertEqual(contract.load_selection(self.instance)["commit"], A)
            self.assertEqual((self.state / "retained").read_text(), A)
            self.remove_rows.side_effect = None
            deploy.uninstall("native", yes=True)
            self.assertEqual(manager.call_count, 2)
        self.assertFalse(self.instance.exists())
        archived, = (self.root / "addons" / ".archives").glob("native-*")
        self.assertEqual((archived / "state" / "retained").read_text(), A)

    def test_stop_does_not_need_core_or_checkout(self):
        deploy.deploy(repository=REPO)
        self.deployment_context.reset_mock()
        self.owned.return_value = [{"Id": "fixture", "State": {"Running": True}}]
        deploy.operate("native", "stop")
        self.stop_rows.assert_called_once_with(self.owned.return_value)
        self.deployment_context.assert_not_called()


class OwnershipTests(unittest.TestCase):
    def row(self, state, *, name="native", owned=True, exited=False):
        return {"Id": ("a" if owned else "b") * 64, "Name": "/" + name + "-1",
                "Config": {"User": "1000:1000", "Labels": {
                    "com.docker.compose.project": name,
                    "com.docker.compose.service": name,
                    contract.OWNERSHIP_LABEL: str(state) if owned else "/foreign"}},
                "HostConfig": {"ReadonlyRootfs": True, "CapDrop": ["ALL"],
                               "SecurityOpt": ["no-new-privileges:true"],
                               "RestartPolicy": {"Name": "no" if exited else "unless-stopped"}},
                "State": {"Running": not exited, "Status": "exited" if exited else "running",
                          "ExitCode": 0},
                "Mounts": [],
                "NetworkSettings": {"Networks": {} if exited else {
                    deploy.NETWORK: {"Aliases": [name]}}}}

    def test_private_network_cleanup_checks_both_labels(self):
        state = Path("/retained/native/state")
        row = {"Id": "a" * 64, "Name": "native_private", "Labels": {
            "com.docker.compose.project": "native", contract.OWNERSHIP_LABEL: str(state)}}
        with patch.object(deploy, "run", side_effect=[row["Id"], json.dumps([row]), ""]) as run:
            deploy.remove_networks("native", state)
            run.assert_called_with("docker", "network", "rm", row["Id"])
        for bad in (dict(row, Name=deploy.NETWORK), dict(row, Labels={
                "com.docker.compose.project": "native", contract.OWNERSHIP_LABEL: "/foreign"})):
            with patch.object(deploy, "run", side_effect=[row["Id"], json.dumps([bad])]) as run:
                with self.assertRaisesRegex(deploy.AddonError, "Foreign network"):
                    deploy.remove_networks("native", state)
                self.assertEqual(run.call_count, 2)

    def test_foreign_project_is_not_owned(self):
        state = Path("/retained/native/state")
        with self.assertRaises(deploy.AddonError):
            deploy.owned("native", state, [self.row(state, owned=False)])

    def test_runtime_accepts_successful_private_one_shot(self):
        state = Path("/retained/native/state")
        endpoint = self.row(state)
        setup = self.row(state, exited=True)
        setup["Id"] = "c" * 64
        with patch.object(deploy, "inspect", return_value=[endpoint, setup]):
            deploy.check_runtime("native", state, core_required=False)
        self.assertTrue(deploy.completed_setup(setup))

    def test_runtime_rejects_cross_mount_and_alias_collision(self):
        state = Path("/retained/native/state")
        endpoint = self.row(state)
        foreign = self.row(Path("/other/state"), name="other", owned=False)
        foreign["NetworkSettings"]["Networks"][deploy.NETWORK]["Aliases"] = ["native"]
        with patch.object(deploy, "inspect", return_value=[endpoint, foreign]):
            with self.assertRaises(deploy.AddonError):
                deploy.check_runtime("native", state, core_required=False)
        endpoint["Mounts"] = [{"Type": "bind", "Source": str(state.parent), "RW": True}]
        with patch.object(deploy, "inspect", return_value=[endpoint]):
            with self.assertRaises(deploy.AddonError):
                deploy.check_runtime("native", state, core_required=False)


class CommandDiagnosticsTests(unittest.TestCase):
    def test_only_package_diagnostics_are_streamed(self):
        with patch.object(deploy.subprocess, "run", return_value=subprocess.CompletedProcess(
                ["installer"], 1)) as child:
            with self.assertRaisesRegex(deploy.AddonError, "exit 1"):
                deploy.run("installer", stream=True)
            self.assertFalse(child.call_args.kwargs["capture_output"])
        with patch.object(deploy.subprocess, "run", return_value=subprocess.CompletedProcess(
                ["private"], 0, stdout="secret", stderr="")) as child:
            self.assertEqual(deploy.run("private"), "secret")
            self.assertTrue(child.call_args.kwargs["capture_output"])
