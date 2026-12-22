"""Host deployment contract tests: no Docker daemon or application dependencies."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from installer import deployment_config as config


class DeploymentConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.parent = Path(self.temp.name).resolve()
        self.checkout = self.parent / "checkout"
        self.checkout.mkdir()
        self.root = self.parent / "switchboard-state"

    def test_root_is_sibling_and_resolution_does_not_create_it(self):
        self.assertEqual(config.state_root(self.checkout), self.root)
        self.assertFalse(self.root.exists())
        self.root.mkdir(mode=0o700)
        other = self.parent / "new-checkout"
        other.mkdir()
        self.assertEqual(config.state_root(other, self.root), self.root)

    def test_unsafe_root_rejected_without_creation(self):
        for path in (self.checkout, self.checkout / "state", self.parent, "relative-state"):
            with self.subTest(path=path), self.assertRaises(config.InstallError):
                config.state_root(self.checkout, path)
        self.root.symlink_to(self.checkout)
        with self.assertRaises(config.InstallError):
            config.state_root(self.checkout, self.root)
        self.root.unlink()
        self.root.mkdir(mode=0o755)
        self.root.chmod(0o755)
        with self.assertRaises(config.InstallError):
            config.state_root(self.checkout, self.root)

    def test_foreign_root_rejected(self):
        self.root.mkdir(mode=0o700)
        with patch.object(config.os, "getuid", return_value=os.getuid() + 1):
            with self.assertRaises(config.InstallError):
                config.state_root(self.checkout, self.root)

    def test_optional_bootstrap_and_explicit_overrides(self):
        bootstrap = self.checkout / ".env"
        self.assertEqual(config.read_bootstrap(bootstrap), ({}, None))
        bootstrap.write_text("MCP_PORT=18766\nADMIN_PIN=012345\n")
        bootstrap.chmod(0o600)
        self.assertEqual(config.read_bootstrap(bootstrap), ({"MCP_PORT": "18766"}, "012345"))
        self.root.mkdir(mode=0o700)
        overrides = self.root / "deployment.env"
        overrides.write_text("MCP_PORT=18766\n")
        overrides.chmod(0o600)
        with patch.dict(config.DEFAULTS, {"MCP_PORT": "19000"}):
            self.assertEqual(config.effective_settings(config.read_overrides(self.root))["MCP_PORT"], "18766")
            overrides.unlink()
            self.assertEqual(config.effective_settings(config.read_overrides(self.root))["MCP_PORT"], "19000")

    def test_bad_values_and_unknown_bootstrap_fields(self):
        for values in ({"MCP_PORT": "018770"}, {"MCP_PORT": "18770"},
                       {"BIND_ADDRESS": "invalid"}, {"ADMIN_SECURE_COOKIE": "yes"},
                       {"GOOGLE_CLIENT_SECRET": "not-supported"}):
            with self.subTest(fields=list(values)), self.assertRaises(config.InstallError):
                config.effective_settings(values)
        bootstrap = self.checkout / ".env"
        bootstrap.write_text("ADMIN_PIN=12345\n")
        bootstrap.chmod(0o600)
        with self.assertRaises(config.InstallError):
            config.read_bootstrap(bootstrap)

    def details(self, service="mcp", *, root=None, running=False):
        return {
            "Config": {"User": "1000:1000", "Labels": {
                "com.docker.compose.project": config.PROJECT,
                "com.docker.compose.service": service,
                "com.docker.compose.project.working_dir": "/previous/checkout",
                "com.docker.compose.oneoff": "False",
            }},
            "Mounts": [{"Type": "bind", "Source": str(root or self.root),
                        "Destination": "/data", "RW": True}],
            "State": {"Running": running},
        }

    def test_project_checks_stopped_and_running_containers(self):
        rows = [self.details(), self.details("infrastructure_admin", running=True)]
        with patch.object(config, "operator_identity", return_value=("1000", "1000")), \
             patch.object(config, "_docker_output", side_effect=["a\nb\n", json.dumps(rows)]) as docker:
            self.assertEqual(config.verify_project(self.root), dict(zip(("mcp", "infrastructure_admin"), rows)))
        self.assertEqual(docker.call_args_list[0].args, (
            "ps", "-aq", "--filter", "label=com.docker.compose.project=agent-switchboard"))
        self.assertEqual(docker.call_args_list[1].args, ("inspect", "a", "b"))

    def test_host_has_separate_mount_and_doctor_accepts_stopped_host(self):
        core = self.root / "core"
        host = self.details(config.HOST_SERVICE, root=self.root / "mcp-host")
        self.assertTrue(config.container_matches(host, config.HOST_SERVICE, core, "1000", "1000"))
        host["Mounts"][0]["Source"] = str(core)
        self.assertFalse(config.container_matches(host, config.HOST_SERVICE, core, "1000", "1000"))

    def test_nested_state_mount_rejected(self):
        row = self.details()
        row["Mounts"].append({"Type": "bind", "Source": "/other/database",
                              "Destination": "/data/gateway.sqlite3", "RW": True})
        with patch.object(config, "operator_identity", return_value=("1000", "1000")), \
             patch.object(config, "_docker_output", side_effect=["a\n", json.dumps([row])]):
            with self.assertRaises(config.InstallError):
                config.verify_project(self.root)

    def test_project_presence_is_explicit(self):
        with patch.object(config, "operator_identity", return_value=("1000", "1000")), \
             patch.object(config, "_docker_output", return_value=""):
            self.assertFalse(config.verify_project(self.root))
        with patch.object(config, "operator_identity", return_value=("1000", "1000")), \
             patch.object(config, "_docker_output", side_effect=["a\n", json.dumps([self.details()])]):
            self.assertTrue(config.verify_project(self.root))

    def test_foreign_project_root_or_service_rejected(self):
        for row in (self.details(root=self.parent / "other"), self.details("unknown")):
            with patch.object(config, "operator_identity", return_value=("1000", "1000")), \
                 patch.object(config, "_docker_output", side_effect=["a\n", json.dumps([row])]):
                with self.assertRaises(config.InstallError):
                    config.verify_project(self.root)
        self.assertFalse(self.root.exists())

    def test_doctor_checks_actual_bindings_and_cookie_policy(self):
        rows = [self.details(running=True), self.details("infrastructure_admin", running=True)]
        for row, target, port in zip(rows, ("8766/tcp", "8768/tcp"), ("18766", "18770")):
            row["NetworkSettings"] = {"Ports": {
                target: [{"HostIp": "127.0.0.1", "HostPort": port}],
            }}
        rows[1]["Config"]["Env"] = ["ADMIN_SECURE_COOKIE=1"]
        def verify(settings):
            with patch.object(config, "operator_identity", return_value=("1000", "1000")), \
                 patch.object(config, "_docker_output", side_effect=["a\nb\n", json.dumps(rows)]):
                return config.verify_project(self.root, settings=settings)
        self.assertTrue(verify(config.DEFAULTS))
        for override in ({"BIND_ADDRESS": "0.0.0.0"}, {"MANAGER_PORT": "19000"},
                         {"ADMIN_SECURE_COOKIE": "0"}):
            with self.subTest(override=override), self.assertRaises(config.InstallError):
                verify(config.DEFAULTS | override)
        rows[0]["NetworkSettings"]["Ports"]["8767/tcp"] = [
            {"HostIp": "127.0.0.1", "HostPort": "18767"}]
        with self.assertRaises(config.InstallError):
            verify(config.DEFAULTS)

    def test_compose_uses_controlled_inputs(self):
        with patch.object(config, "operator_identity", return_value=("1000", "1000")), \
             patch.dict(os.environ, {"COMPOSE_FILE": "foreign.yml", "MCP_PORT": "9999"}):
            argv = config.compose_command(self.checkout, self.root, {}, "config", "--quiet")
        self.assertIn("MCP_PORT=18766", argv)
        self.assertIn("SWITCHBOARD_STATE_ROOT=" + str(self.root), argv)
        self.assertEqual(argv[argv.index("-u") + 1], "COMPOSE_FILE")
        self.assertEqual(argv[argv.index("--env-file") + 1], os.devnull)
        self.assertEqual(argv[-2:], ["config", "--quiet"])


if __name__ == "__main__":
    unittest.main()
