"""Native MCP/UI registration keeps bearer credentials out of argv and diagnostics."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from installer import addon_contract as contract
from installer import addon_deployment as deploy


class NativeUIManifestTests(unittest.TestCase):
    def test_bearer_integration_uses_private_stdin(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            state = source / "state"
            state.mkdir(mode=0o700)
            secrets = state / "secrets"
            secrets.mkdir(mode=0o700)
            for name, value in (("mcptoken", "M"*48), ("admintoken", "A"*48)):
                path = secrets / name
                path.write_text(value + "\n")
                path.chmod(0o600)
            (source / "switchboard-addon.yaml").write_text(
                "id: tasks\nname: Tasks\nmcp_port: 8776\nmcp_path: /mcp\n"
                "mcp_auth: bearer\nui_port: 8776\nui_path: /internal/ui\nui_auth: bearer\n")
            manifest = contract.read_manifest(source)
            payload = deploy.integration("tasksci", {"ui_title": "Fixture"}, manifest, source, state)
            self.assertEqual(payload["url"], "http://tasksci:8776/mcp")
            self.assertEqual(payload["token"], "M"*48)
            self.assertEqual(payload["panel"], {"title":"Fixture", "url":"http://tasksci:8776/internal/ui", "token":"A"*48})
            with patch.object(deploy.core, "compose", return_value=["docker", "compose", "exec"]), \
                 patch.object(deploy, "run") as run:
                deploy.register(payload)
                self.assertNotIn("A"*48, repr(run.call_args.args))
                self.assertNotIn("M"*48, repr(run.call_args.args))
                self.assertIn("A"*48, run.call_args.kwargs["input_text"])
                self.assertIn("M"*48, run.call_args.kwargs["input_text"])
            del manifest["ui_port"]
            manifest["mcp_auth"] = "none"
            payload = deploy.integration("tasksci", {}, manifest, source, state)
            self.assertIsNone(payload["panel"])
            self.assertIsNone(payload["token"])
