"""First-run installer unit tests: no Docker, credentials or network required."""
from __future__ import annotations

import base64
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, call

from installer import install_cli


CONFIG = (
    "BIND_ADDRESS=127.0.0.1\n"
    "MCP_PORT=18766\n"
    "MANAGER_PORT=18770\n"
    "MANAGER_BIND_ADDRESS=127.0.0.1\n"
)


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.checkout = self.root / "checkout"
        self.checkout.mkdir()
        self.state = self.root / "switchboard-state"
        self.data = self.state / "core"
        self.user_env = self.checkout / ".env"
        self.user_env.write_text(CONFIG, encoding="utf-8")
        self.user_env.chmod(0o600)
        project = patch.object(install_cli, "verify_selected_project", return_value=False)
        self.project = project.start()
        self.addCleanup(project.stop)
        provisioning = patch.object(install_cli, "provision_databases", side_effect=self.provision_fixture)
        self.provisioning = provisioning.start()
        self.addCleanup(provisioning.stop)
        for key, value in (
            ("ROOT", self.checkout), ("STATE", self.state),
            ("USER_ENV", self.user_env),
            ("SECRETS_ENV", self.data / "secrets.env"),
        ):
            patcher = patch.object(install_cli, key, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def provision_fixture(self, pin=None):
        for name in ("gateway.sqlite3", "admin.sqlite3", "activity.sqlite3", "host-operations.sqlite3"):
            path = self.data / name
            path.touch()
            path.chmod(0o600)

    def test_init_is_private_and_idempotent(self):
        install_cli.initialize()
        private = self.data / "secrets.env"
        original = private.read_bytes()
        self.assertEqual(stat.S_IMODE(private.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.data.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.user_env.stat().st_mode), 0o600)
        values = install_cli.env_file(private)
        key = self.data / "gateway-master.key"
        self.assertEqual(len(base64.urlsafe_b64decode(key.read_bytes())), 32)
        self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600)
        self.assertNotIn("GATEWAY_ENCRYPTION_KEY", values)
        original_key = key.read_bytes()
        self.assertTrue(all(values.get(key) for key in install_cli.REQUIRED_SECRETS))
        install_cli.initialize()
        self.assertEqual(original, private.read_bytes())
        self.assertEqual(original_key, key.read_bytes())
        self.provisioning.assert_called_once_with(None)
        self.assertFalse((self.data / "runtime.env").exists())
        self.assertEqual(install_cli.env_file(self.data / "deployment.env")["MCP_PORT"], "18766")

    def test_core_mount_does_not_include_addon_state(self):
        install_cli.initialize()
        addons = self.state / "addons"
        addons.mkdir(mode=0o700)
        with patch.object(install_cli.deployment, "operator_identity", return_value=("1000", "1000")):
            command = install_cli.compose("config")
        self.assertIn("SWITCHBOARD_STATE_ROOT=" + str(self.data), command)
        self.assertNotIn("SWITCHBOARD_STATE_ROOT=" + str(self.state), command)

    def test_flat_retained_state_is_not_silently_reinitialized(self):
        self.state.mkdir(mode=0o700)
        old_key = self.state / "gateway-master.key"
        old_key.write_text("retained")
        old_key.chmod(0o600)
        with self.assertRaisesRegex(install_cli.InstallError, "explicit migration"):
            install_cli.initialize()
        self.assertFalse(self.data.exists())
        self.assertEqual(old_key.read_text(), "retained")
        self.provisioning.assert_not_called()

    def test_core_directory_must_not_be_symlink(self):
        self.state.mkdir(mode=0o700)
        self.data.symlink_to(self.checkout)
        with self.assertRaises(install_cli.InstallError):
            install_cli.initialize()
        self.provisioning.assert_not_called()

    def test_missing_bootstrap_is_valid(self):
        self.user_env.unlink()
        install_cli.initialize()
        self.assertEqual(install_cli.initialized(), install_cli.deployment.DEFAULTS)
        self.assertFalse((self.data / "deployment.env").exists())

    def test_oauth_bootstrap_is_rejected(self):
        self.user_env.write_text("GOOGLE_CLIENT_ID=fixture\n")
        with self.assertRaises(install_cli.InstallError):
            install_cli.initialize()
        self.assertFalse(self.state.exists())

    def test_symlink_and_insecure_secrets_refused(self):
        self.state.mkdir(mode=0o700)
        self.data.mkdir(mode=0o700)
        outside = self.root / "outside"
        outside.write_text("untrusted")
        (self.data / "secrets.env").symlink_to(outside)
        with self.assertRaisesRegex(install_cli.InstallError, "regular file"):
            install_cli.initialize()
        (self.data / "secrets.env").unlink()
        (self.data / "secrets.env").write_text("GATEWAY_ENCRYPTION_KEY=secret\n")
        (self.data / "secrets.env").chmod(0o644)
        with self.assertRaisesRegex(install_cli.InstallError, "0600"):
            install_cli.initialize()

    def test_init_fails_closed_on_truncated_keyfile(self):
        install_cli.initialize()
        (self.data / "secrets.env").write_text("GATEWAY_ENCRYPTION_KEY=foo\n")
        (self.data / "secrets.env").chmod(0o600)
        with self.assertRaisesRegex(install_cli.InstallError, "(?i)incomplete"):
            install_cli.initialize()

    def test_missing_or_invalid_master_key_is_not_recreated(self):
        install_cli.initialize()
        key = self.data / "gateway-master.key"
        key.unlink()
        with self.assertRaises(install_cli.InstallError):
            install_cli.initialize()
        self.assertFalse(key.exists())
        key.write_text("bad-key")
        key.chmod(0o600)
        with self.assertRaisesRegex(install_cli.InstallError, "Invalid Fernet"):
            install_cli.initialize()
        self.assertEqual(key.read_text(), "bad-key")

    def test_interrupted_provisioning_never_retried(self):
        self.provisioning.side_effect = install_cli.InstallError("fixture interrupted")
        with self.assertRaisesRegex(install_cli.InstallError, "fixture interrupted"):
            install_cli.initialize()
        self.assertFalse((self.data / ".initialized").exists())
        original = (self.data / "gateway-master.key").read_bytes()
        with self.assertRaises(install_cli.InstallError):
            install_cli.initialize()
        self.assertEqual(original, (self.data / "gateway-master.key").read_bytes())
        self.provisioning.assert_called_once_with(None)

    def test_retained_missing_database_is_not_recreated(self):
        install_cli.initialize()
        path = self.data / "gateway.sqlite3"
        path.unlink()
        with self.assertRaises(install_cli.InstallError):
            install_cli.initialize()
        self.assertFalse(path.exists())
        self.provisioning.assert_called_once_with(None)

    def test_compose_selects_canonical_manifest(self):
        install_cli.initialize()
        with patch.object(install_cli.deployment, "operator_identity", return_value=("1000", "1000")):
            cmd = install_cli.compose("up", "-d", "mcp", "infrastructure_admin")
        self.assertEqual(cmd[cmd.index("-f") + 1], str(self.checkout / "compose.yaml"))
        self.assertIn("agent-switchboard", cmd)

    def test_matching_project_with_missing_or_empty_root_never_bootstraps(self):
        self.project.return_value = True
        with self.assertRaisesRegex(install_cli.InstallError, "missing or empty"):
            install_cli.initialize()
        self.assertFalse(self.state.exists())
        self.state.mkdir(mode=0o700)
        with self.assertRaisesRegex(install_cli.InstallError, "missing or empty"):
            install_cli.initialize()
        self.assertEqual([], list(self.state.iterdir()))

    def test_retained_override_not_reapplied_from_bootstrap(self):
        install_cli.initialize()
        self.user_env.write_text(CONFIG.replace("MCP_PORT=18766", "MCP_PORT=19001") + "GOOGLE_CLIENT_SECRET=stale\n")
        self.assertEqual(install_cli.initialized()["MCP_PORT"], "18766")
        (self.data / "deployment.env").unlink()
        with patch.dict(install_cli.deployment.DEFAULTS, {"MCP_PORT": "19002"}):
            self.assertEqual(install_cli.initialized()["MCP_PORT"], "19002")

    def test_set_pin_uses_one_shot_manager_container(self):
        install_cli.initialize()
        with patch.object(install_cli, "run") as mock_run:
            install_cli.set_pin()
        self.assertEqual(mock_run.call_args_list[0].args, ("build", "infrastructure_admin"))
        self.assertIn("run", mock_run.call_args_list[1].args)
        self.assertIn("infrastructure_admin.auth", mock_run.call_args_list[1].args)

    def test_install_is_noninteractive_and_preserves_state(self):
        install_cli.initialize()
        original = (self.data / "secrets.env").read_bytes()
        with patch.object(install_cli, "set_pin") as set_pin, \
             patch.object(install_cli, "up") as up, \
             patch.object(install_cli, "doctor") as doctor:
            self.assertEqual(0, install_cli.main(["install"]))
        set_pin.assert_not_called()
        up.assert_called_once_with()
        doctor.assert_called_once_with()
        self.assertEqual(original, (self.data / "secrets.env").read_bytes())

    def test_retained_upgrade_stops_only_old_core_and_manager(self):
        install_cli.initialize()
        action = ("run", "--rm", "--no-deps", "-T", "infrastructure_admin",
                  "python", "-m", "infrastructure_admin.provision")
        with patch.object(install_cli, "run", side_effect=lambda *a, **k: "legacy" if k.get("capture") else None) as run:
            install_cli.up()
        self.assertEqual(run.call_args_list, [
            call("build", "mcp", "infrastructure_admin"),
            call(*action, "check-upgrade", capture=True),
            call("stop", "mcp", "infrastructure_admin"),
            call(*action, "upgrade"),
            call(*action, "validate"),
            call("up", "-d", "--no-build", "mcp", "infrastructure_admin"),
        ])

    def test_current_up_does_not_stop_services_or_reset_activity(self):
        install_cli.initialize()
        with patch.object(install_cli, "run", return_value="current") as run:
            install_cli.up()
        self.assertFalse(any(c.args[0] == "stop" or "upgrade" in c.args for c in run.call_args_list))
        self.assertEqual(run.call_args_list[-1].args, ("up", "-d", "--no-build", "mcp", "infrastructure_admin"))

    def test_fresh_install_reuses_provisioned_manager_image(self):
        with patch.object(install_cli, "run") as run, \
             patch.object(install_cli, "doctor") as doctor:
            install_cli.install()
        self.provisioning.assert_called_once_with(None)
        self.assertEqual(run.call_args_list, [
            call("build", "mcp"),
            call("up", "-d", "--no-build", "mcp", "infrastructure_admin"),
        ])
        doctor.assert_called_once_with()

    def test_initial_pin_is_only_passed_to_provision_once(self):
        self.user_env.write_text(CONFIG + "ADMIN_PIN=123456\n")
        install_cli.initialize()
        self.provisioning.assert_called_once_with("123456")
        self.user_env.write_text(CONFIG + "ADMIN_PIN=654321\n")
        install_cli.initialize()
        self.provisioning.assert_called_once_with("123456")
        self.assertNotIn("123456", (self.data / "secrets.env").read_text())
        self.assertNotIn("ADMIN_PIN=", (self.data / "deployment.env").read_text())

    def test_doctor_uses_configured_tailnet_listener_not_loopback(self):
        config = install_cli.env_file(self.user_env)
        config["BIND_ADDRESS"] = "100.64.0.10"
        results = [
            {"ready": True, "oauth_configured": False},
            {"authenticated": False, "pin_required": False},
        ]
        with patch.object(install_cli, "state_settings", return_value=config), \
             patch.object(install_cli, "run") as run, \
             patch.object(install_cli.deployment, "verify_project") as verify, \
             patch.object(install_cli, "http_check", side_effect=results) as http:
            install_cli.doctor()
        verify.assert_called_once_with(self.data, settings=config)
        run.assert_any_call("exec", "-T", "infrastructure_admin", "python", "-m",
                            "infrastructure_admin.provision", "validate")
        self.assertEqual(
            [
                call("http://100.64.0.10:18766/healthz"),
                call("http://127.0.0.1:18770/admin/api/session"),
            ],
            http.call_args_list,
        )

    def test_doctor_keeps_default_loopback_listener(self):
        config = install_cli.env_file(self.user_env)
        with patch.object(install_cli, "state_settings", return_value=config), \
             patch.object(install_cli, "run") as run, \
             patch.object(install_cli.deployment, "verify_project") as verify, \
             patch.object(install_cli, "http_check", side_effect=[
                 {"ready": True, "oauth_configured": False},
                 {"authenticated": False, "pin_required": False},
             ]) as http:
            install_cli.doctor()
        verify.assert_called_once_with(self.data, settings=config)
        run.assert_any_call("exec", "-T", "infrastructure_admin", "python", "-m",
                            "infrastructure_admin.provision", "validate")
        self.assertEqual(
            "http://127.0.0.1:18766/healthz",
            http.call_args_list[0].args[0],
        )

    def test_doctor_uses_independent_manager_bind(self):
        config = install_cli.env_file(self.user_env)
        config["MANAGER_BIND_ADDRESS"] = "192.168.1.20"
        config["ADMIN_SECURE_COOKIE"] = "0"
        install_cli.deployment.effective_settings(config)
        with patch.object(install_cli, "state_settings", return_value=config), \
             patch.object(install_cli, "run") as run, \
             patch.object(install_cli.deployment, "verify_project") as verify, \
             patch.object(install_cli, "http_check", side_effect=[
                 {"ready": True, "oauth_configured": False},
                 {"authenticated": False, "pin_required": False},
             ]) as http:
            install_cli.doctor()
        verify.assert_called_once_with(self.data, settings=config)
        run.assert_any_call("exec", "-T", "infrastructure_admin", "python", "-m",
                            "infrastructure_admin.provision", "validate")
        self.assertEqual("http://192.168.1.20:18770/admin/api/session",
                         http.call_args_list[1].args[0])
        for key, bad in (("MANAGER_BIND_ADDRESS", "not-an-ip"), ("ADMIN_SECURE_COOKIE", "yes")):
            with self.assertRaises(install_cli.InstallError):
                install_cli.deployment.effective_settings(dict(config, **{key: bad}))

    def test_doctor_refuses_invalid_state_even_after_successful_http_probes(self):
        install_cli.initialize()
        with patch.object(install_cli.deployment, "verify_project"), \
             patch.object(install_cli, "run", side_effect=install_cli.InstallError("invalid state")), \
             patch.object(install_cli, "http_check", side_effect=[
                 {"ready": True, "oauth_configured": False},
                 {"authenticated": False, "pin_required": False},
             ]) as http:
            with self.assertRaisesRegex(install_cli.InstallError, "invalid state"):
                install_cli.doctor()
        self.assertEqual(2, http.call_count)

    def test_retained_init_runs_full_validation_without_starting_services(self):
        install_cli.initialize()
        with patch.object(install_cli, "run") as run:
            self.assertEqual(0, install_cli.main(["init"]))
        self.assertEqual(run.call_args_list, [
            call("build", "infrastructure_admin"),
            call("run", "--rm", "--no-deps", "-T", "infrastructure_admin",
                 "python", "-m", "infrastructure_admin.provision", "validate"),
        ])
        self.provisioning.assert_called_once_with(None)

    def test_fresh_registry_discovers_control_without_default_grants(self):
        import asyncio
        from gateway.registry import Registry

        registry = Registry.provision(self.root / "fresh-registry.sqlite3", private_unattended=False)
        asyncio.run(registry.refresh_on_startup())
        self.assertEqual(["switchboard"], [source["id"] for source in registry.sources()])
        self.assertTrue(registry.tools())
        self.assertTrue(all(tool["source_id"] == "switchboard" for tool in registry.tools()))
        self.assertEqual([], registry.public_tools("interactive"))
        self.assertEqual([], registry.public_tools("unattended"))

    def test_registry_restart_preserves_existing_configuration(self):
        from gateway.registry import Registry

        db = self.root / "existing-gateway.sqlite3"
        original = Registry.provision(db, private_unattended=False)
        original.set_source("sample", url="http://sample.test/mcp")
        original.create_profile("sample", "Sample")
        restarted = Registry(db)
        self.assertEqual(original.sources(), restarted.sources())
        self.assertEqual(original.tools(), restarted.tools())
        self.assertEqual(original.profiles(), restarted.profiles())


if __name__ == "__main__":
    unittest.main()
