"""Native deployment preflight, CLI dispatch and private credential boundary."""
from contextlib import nullcontext
from pathlib import Path
import tempfile
import unittest
from unittest.mock import call, patch

from installer import addon_deployment as deploy


def inspected(service, network=deploy.NETWORK):
    return {"State": {"Running": True},
            "NetworkSettings": {"Networks": {network: {}}}}


class DeploymentAddonTests(unittest.TestCase):
    def test_preflight_reuses_owned_containers(self):
        owned = {service: inspected(service) for service in ("mcp", "infrastructure_admin")}
        with patch.object(deploy.core, "state_settings"), \
             patch.object(deploy.core, "operator_identity", return_value=("1000", "1000")), \
             patch.object(deploy.core, "verify_selected_project", return_value=owned) as verify, \
             patch.object(deploy, "run") as run:
            self.assertEqual(deploy.deployment_context(), ("1000", "1000"))
        verify.assert_called_once_with()
        run.assert_not_called()

    def test_preflight_rejects_wrong_network(self):
        owned = {"mcp": inspected("mcp"), "infrastructure_admin": inspected("infrastructure_admin", "elsewhere")}
        with patch.object(deploy.core, "state_settings"), \
             patch.object(deploy.core, "operator_identity", return_value=("1000", "1000")), \
             patch.object(deploy.core, "verify_selected_project", return_value=owned):
            with self.assertRaisesRegex(deploy.AddonError, "Start Core and Manager"):
                deploy.deployment_context()

    def test_preflight_propagates_ownership_error(self):
        with patch.object(deploy.core, "state_settings"), \
             patch.object(deploy.core, "operator_identity", return_value=("1000", "1000")), \
             patch.object(deploy.core, "verify_selected_project", side_effect=deploy.core.InstallError("ownership mismatch")):
            with self.assertRaisesRegex(deploy.core.InstallError, "ownership mismatch"):
                deploy.deployment_context()

    def test_preflight_rejects_root_identity_before_docker(self):
        with patch.object(deploy.core, "state_settings"), \
             patch.object(deploy.core, "operator_identity", side_effect=deploy.core.InstallError("non-root required")), \
             patch.object(deploy.core, "verify_selected_project") as verify:
            with self.assertRaises(deploy.core.InstallError):
                deploy.deployment_context()
            verify.assert_not_called()

    def test_private_credential_rejects_mismatched_root_before_exec(self):
        with patch.object(deploy.core, "verify_selected_project",
                          side_effect=deploy.core.InstallError("ownership mismatch")) as verify, \
             patch.object(deploy, "manager") as manager:
            with self.assertRaisesRegex(deploy.core.InstallError, "ownership mismatch"):
                deploy.read_core_credential()
        verify.assert_called_once_with()
        manager.assert_not_called()

    def test_private_credential_reuse_and_mismatch(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            token = "A" * 43
            with patch.object(deploy.core, "verify_selected_project"), \
                 patch.object(deploy, "manager", return_value=token) as manager:
                deploy.provision_core_credential(state)
                deploy.provision_core_credential(state)
                path = state / "secrets" / "coretoken"
                self.assertEqual(path.read_text(), token + "\n")
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertNotIn(token, repr(manager.call_args))
                path.unlink()
                deploy.provision_core_credential(state)
                self.assertEqual(path.read_text(), token + "\n")
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                manager.return_value = "B" * 43
                with self.assertRaisesRegex(deploy.AddonError, "differs from retained state"):
                    deploy.provision_core_credential(state)
                self.assertEqual(path.read_text(), token + "\n")
                manager.return_value = "invalid"
                with self.assertRaisesRegex(deploy.AddonError, "credential unavailable"):
                    deploy.read_core_credential()

    def test_cli_installs_single_deployment(self):
        url = "https://github.com/example/native.git"
        with patch.object(deploy.core, "select_state_root"), \
             patch.object(deploy, "lifecycle_lock", return_value=nullcontext()), \
             patch.object(deploy, "deploy") as install:
            self.assertEqual(deploy.main(["install", url, "--name", "native"]), 0)
        install.assert_called_once_with(name="native", repository=url, ref=None, ui_title=None)

    def test_install_rejects_removed_snapshot_flag(self):
        with patch.object(deploy, "deploy") as install:
            with self.assertRaises(SystemExit) as exc:
                deploy.main(["install", "https://github.com/example/addon.git", "--snapshot"])
            self.assertEqual(exc.exception.code, 2)
            install.assert_not_called()

    def test_composition_preserves_explicit_instance_names(self):
        url = "https://github.com/example/native.git"
        with patch.object(deploy, "lifecycle_lock", return_value=nullcontext()), \
             patch.object(deploy, "deploy") as install:
            deploy.compose_addons([(url, "main"), (url, "main", "custom")])
        self.assertEqual(install.call_args_list, [
            call(repository=url, ref="main"),
            call(repository=url, ref="main", name="custom"),
        ])

    def test_composition_cli_passes_optional_name(self):
        url = "https://github.com/example/native.git"
        with patch.object(deploy.core, "select_state_root"), \
             patch.object(deploy.core, "install"), \
             patch.object(deploy, "compose_addons") as compose:
            self.assertEqual(deploy.core.main([
                "install", "--addon", url, "main", "custom", "--addon", url, "other"]), 0)
        compose.assert_called_once_with(
            [[url, "main", "custom"], [url, "other"]], retained=False, state_root=deploy.core.STATE)

    def test_composition_cli_rejects_bad_arity_before_install(self):
        with patch.object(deploy.core, "install") as install:
            for selection in (["repository"], ["repository", "main", "name", "extra"]):
                with self.assertRaises(SystemExit) as exc:
                    deploy.core.main(["install", "--addon", *selection])
                self.assertEqual(exc.exception.code, 2)
        install.assert_not_called()
