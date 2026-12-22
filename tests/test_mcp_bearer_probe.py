"""Host-side bearer MCP probe must not expose tokens on Docker argv."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from installer import mcp_installer


CATALOG = 'MCP_CATALOG_JSON=["list", "search"]'


class AuthenticatedProbeTests(unittest.TestCase):
    def test_anonymous_probe_keeps_existing_arguments(self):
        with patch.object(mcp_installer, "run", return_value=CATALOG) as run:
            tools = mcp_installer.probe_mcp_endpoint("http://addon-demo:8771/mcp", "add-ons")
        self.assertEqual(tools, ["list", "search"])
        argv = run.call_args.args
        self.assertIn("--emit-catalog", argv)
        self.assertNotIn("--bearer-token-file", argv)
        self.assertFalse(any("/tmp/mcp-token" in str(arg) for arg in argv))

    def test_authenticated_probe_mounts_private_file_not_token_value(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "mcptoken"
            token = "private-mcp-token-" + "q" * 48
            path.write_text(token + "\n")
            with patch.object(mcp_installer, "run", return_value=CATALOG) as run:
                tools = mcp_installer.probe_mcp_endpoint(
                    "http://addon-demo:8771/mcp", "add-ons", bearer_token_file=path)
            self.assertEqual(tools, ["list", "search"])
            argv = run.call_args.args
            self.assertNotIn(token, repr(argv))
            self.assertIn("--bearer-token-file", argv)
            self.assertEqual(argv[-1], "/tmp/mcp-token")
            self.assertIn(
                f"type=bind,source={path},target=/tmp/mcp-token,readonly",
                argv)

    def test_missing_secret_rejected_without_docker(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "missing"
            with patch.object(mcp_installer, "run") as run:
                with self.assertRaisesRegex(ValueError, "unsafe MCP bearer token"):
                    mcp_installer.probe_mcp_endpoint("http://addon-demo:8771/mcp",
                                                     "add-ons", bearer_token_file=path)
                run.assert_not_called()

    def test_symlink_secret_rejected_without_docker(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            original = root / "mcptoken"
            original.write_text("s" * 50)
            alias = root / "alias"
            alias.symlink_to(original)
            with patch.object(mcp_installer, "run") as run:
                with self.assertRaisesRegex(ValueError, "unsafe MCP bearer token"):
                    mcp_installer.probe_mcp_endpoint("http://addon-demo:8771/mcp",
                                                     "add-ons", bearer_token_file=alias)
                run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
