"""Canonical launcher dispatch."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class CliBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.checkout = Path(self.temp.name)
        shutil.copyfile(ROOT / "switchboard", self.checkout / "switchboard")
        (self.checkout / "switchboard_shared").mkdir()
        (self.checkout / "switchboard_shared" / "deployment.py").touch()
        (self.checkout / "installer").mkdir()
        (self.checkout / "installer/__init__.py").touch()
        for module in ("install_cli", "addon_deployment", "mcp_installer"):
            (self.checkout / "installer" / f"{module}.py").write_text(
                "import sys\nprint('%s:' + ','.join(sys.argv[1:]))\n" % module,
                encoding="utf-8",
            )

    def run_cli(self, *args, env=None):
        vars = os.environ.copy()
        vars.update(env or {})
        return subprocess.run(
            ["bash", str(self.checkout / "switchboard"), *args],
            cwd=self.checkout,
            env=vars,
            capture_output=True,
            text=True,
        )

    def test_installation_commands_dispatch(self):
        for command, prefix in (
            (("install",), "install_cli:install"),
            (("doctor",), "install_cli:doctor"),
            (("restart-core",), "install_cli:restart-core"),
            (("addons",), "addon_deployment:list"),
            (("mcp", "list"), "mcp_installer:mcp,list"),
        ):
            with self.subTest(command=command):
                result = self.run_cli(*command)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(prefix, result.stdout)

    def test_global_root_forwarded_to_all_host_commands(self):
        root = "/tmp/persistent state"
        for args, expected in (
            (("install",), "install_cli:--state-root," + root + ",install"),
            (("addon", "install", "https://example.test/a.git"),
             "addon_deployment:--state-root," + root + ",install,https://example.test/a.git"),
            (("addons",), "addon_deployment:--state-root," + root + ",list"),
            (("mcp", "list"), "mcp_installer:--state-root," + root + ",mcp,list"),
        ):
            with self.subTest(args=args):
                result = self.run_cli("--state-root", root, *args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), expected)
        result = self.run_cli("--state-root", root, "restore")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")

    def test_removed_backup_commands_do_not_dispatch(self):
        for args in (("snapshot",), ("restore", "--yes")):
            with self.subTest(args=args):
                result = self.run_cli(*args)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertIn("removed", result.stderr)

    def test_addon_lifecycle_commands_reach_addon_deployment(self):
        for action in ("start", "stop", "update", "redeploy", "uninstall"):
            with self.subTest(action=action):
                result = self.run_cli("addon", action, "ytdlp")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"addon_deployment:{action},ytdlp", result.stdout)

    def test_missing_shared_dependency_has_actionable_error(self):
        (self.checkout / "switchboard_shared" / "deployment.py").unlink()
        result = self.run_cli("addons")
        self.assertEqual(result.returncode, 1)
        self.assertIn("git submodule update --init --recursive", result.stderr)
        self.assertEqual(self.run_cli("doctor").returncode, 0)

    def test_launcher_has_valid_shell_syntax(self):
        result = subprocess.run(["bash", "-n", str(ROOT / "switchboard")],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
