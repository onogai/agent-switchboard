"""No-Docker tests for host-side stdio installation."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from installer import mcp_installer as m


class StdioInstallerTests(unittest.TestCase):
    def test_repository_and_stable_gateway_id(self):
        name = m.parse_repo("https://github.com/microsoft/lets-learn-mcp-javascript")
        self.assertEqual(name, "lets-learn-mcp-javascript")
        source_id = m.gateway_source_id(name)
        self.assertRegex(source_id, r"^[a-z][a-z0-9]{0,31}$")
        self.assertEqual(source_id, m.gateway_source_id(name))
        self.assertNotEqual(source_id, m.gateway_source_id("letslearnmcpjavascript"))
        self.assertEqual(m.gateway_source_id("weather"), "weather")

    def test_rejects_credentialed_git_url(self):
        with self.assertRaisesRegex(ValueError, "credential-free"):
            m.parse_repo("https://secret@github.com/org/repo")

    def test_command_detection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "package.json").write_text(json.dumps({"scripts": {}}))
            (root / "main.ts").write_text('console.log("ok")')
            self.assertEqual(m.detect_command(root), "node main.ts")
            (root / "index.js").write_text("")
            with self.assertRaisesRegex(ValueError, "unambiguous"):
                m.detect_command(root)

    def test_stdio_compose_has_no_published_port(self):
        compose = m.compose_text("weather", "gateway_private", "node main.ts")
        self.assertIn("external: true", compose)
        self.assertNotIn("ports:", compose)
        self.assertIn("switchboard-mcp-weather", compose)
        self.assertIn("--stdio", compose)

    def test_selects_unique_gateway_network(self):
        gateway = {"State": {"Running": True}, "NetworkSettings": {
            "Networks": {"gateway_private": {}}}}
        with patch.object(m, "gateway_inspect", return_value=gateway):
            self.assertEqual(m.get_network(None), "gateway_private")

    def test_requires_network_on_multinetwork_gateway(self):
        gateway = {"State": {"Running": True}, "NetworkSettings": {
            "Networks": {"gateway_private": {}, "addons": {}}}}
        with patch.object(m, "gateway_inspect", return_value=gateway):
            with self.assertRaisesRegex(ValueError, "pass --network"):
                m.get_network(None)
            self.assertEqual(m.get_network("addons"), "addons")

    def test_removed_container_override_is_rejected(self):
        with patch.dict("os.environ", {"SWITCHBOARD_GATEWAY_CONTAINER": "other-core"}), \
             patch("sys.argv", ["mcp_installer.py", "mcp", "list"]):
            with self.assertRaises(SystemExit) as exc:
                m.cli()
            self.assertEqual(exc.exception.code, 2)

    def test_detects_core_from_owned_project(self):
        owned = {"mcp": {"Id": "core-id", "State": {"Running": True}}}
        with patch.object(m.core, "verify_selected_project", return_value=owned) as verify, \
             patch.object(m, "run") as run:
            self.assertEqual(m.gateway_container(), "core-id")
        verify.assert_called_once_with()
        run.assert_not_called()

    def test_refuses_missing_or_stopped_core(self):
        for owned in ({}, {"mcp": {"Id": "core-id", "State": {"Running": False}}}):
            with patch.object(m.core, "verify_selected_project", return_value=owned):
                with self.assertRaisesRegex(RuntimeError, "Cannot select one running Core"):
                    m.gateway_container()

    def test_rejects_network_not_connected_to_gateway(self):
        gateway = {"NetworkSettings": {"Networks": {"gateway_private": {}}}}
        with patch.object(m, "gateway_inspect", return_value=gateway):
            with self.assertRaisesRegex(ValueError, "not connected"):
                m.get_network("external_network")

    def test_preflight_rejects_old_running_gateway(self):
        help_text = "usage: registry_cli.py [-h] {list,add,set-url,enable,disable,remove}"
        with patch.object(m, "gateway_inspect", return_value={}), \
             patch.object(m, "gateway_container", return_value="core-test"):
            with patch.object(m, "run", return_value=help_text):
                with self.assertRaisesRegex(RuntimeError, "missing new registry CLI commands"):
                    m.require_gateway_cli()

    def test_preflight_accepts_new_gateway(self):
        help_text = "usage: registry_cli.py [-h] {list,add,ensure,managed-disable}"
        with patch.object(m, "gateway_inspect", return_value={}), \
             patch.object(m, "gateway_container", return_value="core-test"):
            with patch.object(m, "run", return_value=help_text):
                self.assertTrue({"ensure", "managed-disable"} <= m.require_gateway_cli())

    def test_registration_failure_is_not_silently_successful(self):
        proc = type("Process", (), {
            "returncode": 1,
            "stdout": "",
            "stderr": "Error: Source ID already exists with a different endpoint",
        })()
        with patch.object(m, "gateway_inspect", return_value={}), \
             patch.object(m, "gateway_container", return_value="core-test"):
            with patch.object(m.subprocess, "run", return_value=proc):
                with self.assertRaisesRegex(RuntimeError, "Gateway registration failed"):
                    m.gateway_action("ensure", "weather", "http://switchboard-mcp-weather:8000/mcp")

    def test_id_conversion_is_bounded_for_long_repo_names(self):
        name = "a" + "b" * 47
        source_id = m.gateway_source_id(name)
        self.assertLessEqual(len(source_id), 32)
        self.assertRegex(source_id, r"^[a-z][a-z0-9]{0,31}$")

    def test_registration_passes_endpoint_via_stdin_and_no_public_api(self):
        proc = type("Process", (), {"returncode": 0, "stdout": "source: ensure complete", "stderr": ""})()
        with patch.object(m, "gateway_inspect", return_value={}), \
             patch.object(m, "gateway_container", return_value="core-test"):
            with patch.object(m.subprocess, "run", return_value=proc) as execute:
                m.gateway_action("ensure", "weather", "http://switchboard-mcp-weather:8000/mcp")
        call = execute.call_args
        self.assertEqual(call.args[0][:6], ["docker", "exec", "-i",
                         "core-test", "python", "-m"])
        self.assertEqual(call.kwargs["input"], "http://switchboard-mcp-weather:8000/mcp\n")


if __name__ == "__main__":
    unittest.main()
