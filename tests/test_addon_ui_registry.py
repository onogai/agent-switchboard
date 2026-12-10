"""UI metadata are separate from MCP tool grants and preserve encrypted credentials."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from cryptography.fernet import Fernet

from gateway.addon_icon import DATA_PREFIX
import base64

from gateway.registry import Registry, RegistryError


class AddonUiRegistryTests(unittest.TestCase):
    def test_add_list_and_remove_ui_without_touching_mcp(self):
        with tempfile.TemporaryDirectory() as tmp:
            keyfile = Path(tmp) / "key"
            keyfile.write_bytes(Fernet.generate_key())
            keyfile.chmod(0o600)
            with patch.dict(os.environ, {"GATEWAY_MASTER_KEY_FILE": str(keyfile)}):
                registry = Registry.provision(Path(tmp) / "gateway.sqlite3", private_unattended=False)
                before = registry.sources()
                registry.set_ui_panel("telegram", "Telegram",
                                      "http://addon-telegram:8781/internal/ui",
                                      "example-secret-" + "x" * 40)
                self.assertEqual(
                    [{"instance": "telegram", "title": "Telegram"}],
                    registry.ui_panels())
                self.assertEqual(
                    "example-secret-" + "x" * 40,
                    registry.ui_target("telegram")["token"])
                self.assertEqual(before, registry.sources())
                registry.remove_ui_panel("telegram")
                self.assertEqual([], registry.ui_panels())
                self.assertIsNone(registry.ui_target("telegram"))

    def test_installed_addon_identity_only_for_matching_registered_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            registry = Registry.provision(Path(tmp) / "gateway.sqlite3", private_unattended=False)
            url = "http://addon-knowledge:8773/mcp"
            registry.set_source("knowledge", url=url)
            self.assertIsNone(next(s for s in registry.sources()
                                   if s["id"] == "knowledge")["addon"])

            with self.assertRaises(RegistryError):
                registry.set_addon_source("knowledge", "knowledge", "silverbullet",
                                          "Knowledge", "http://other:8773/mcp")
            icon = DATA_PREFIX + base64.b64encode(
                b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><path d="M0 0"/></svg>'
            ).decode("ascii")
            registry.set_addon_source("knowledge", "knowledge", "silverbullet",
                                      "Knowledge", url, icon)
            registered = next(s for s in registry.sources() if s["id"] == "knowledge")
            self.assertEqual(registered["addon"], {
                "instance": "knowledge", "id": "silverbullet", "name": "Knowledge",
                "icon": icon,
            })
            self.assertNotIn("/mcp", registered["url"])

            # A manually repointed upstream must no longer appear installed.
            registry.set_source("knowledge", url="http://other:8773/mcp")
            self.assertIsNone(next(s for s in registry.sources()
                                   if s["id"] == "knowledge")["addon"])
            registry.set_source("knowledge", url=url)
            with self.assertRaisesRegex(RegistryError, "SVG"):
                registry.set_addon_source("knowledge", "knowledge", "silverbullet",
                                          "Knowledge", url, DATA_PREFIX + "AAAA")
            registry.remove_addon_source("knowledge", "knowledge")
            self.assertIsNone(next(s for s in registry.sources()
                                   if s["id"] == "knowledge")["addon"])

    def test_reject_unmanaged_urls(self):
        with tempfile.TemporaryDirectory() as tmp:
            registry = Registry.provision(Path(tmp) / "gateway.sqlite3", private_unattended=False)
            for url in ("http://example.org:8781/internal/ui",
                        "http://addon-telegram:8781/../admin",
                        "http://addon-telegram:8781/internal/ui?x=1"):
                with self.subTest(url=url), self.assertRaises(RegistryError):
                    registry.set_ui_panel("telegram", "Telegram", url)
