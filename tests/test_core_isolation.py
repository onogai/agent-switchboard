"""Enforce the deployed Core/Manager ownership boundaries without Docker."""

import asyncio
import unittest
from pathlib import Path

from gateway.registry import Registry
from infrastructure_admin import auth


ROOT = Path(__file__).resolve().parents[1]


class CoreIsolationTests(unittest.TestCase):
    def test_core_discovers_control_tools(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as directory:
            registry = Registry.provision(Path(directory) / "gateway.sqlite3", private_unattended=False)
            asyncio.run(registry.refresh_on_startup())
            sources = {source["id"] for source in registry.sources()}
            names = {tool["upstream_name"] for tool in registry.tools()}
        self.assertEqual({"switchboard"}, sources)
        self.assertTrue(names)

    def test_manager_pin_creates_only_its_own_db(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "admin.sqlite3"
            auth.initialize(path)
            auth.set_pin("123456", "p" * 40, path)
            self.assertTrue(auth.verify_pin("123456", "p" * 40, path))
            self.assertEqual(auth.pin_version(path), 1)
            self.assertTrue(path.is_file())

    def test_images_are_independently_packaged(self):
        admin = (ROOT / "deploy/Dockerfile.manager").read_text()
        self.assertIn("COPY admin_ui", admin)
        self.assertIn("/app/admin_ui/dist", admin)

if __name__ == "__main__":
    unittest.main()
