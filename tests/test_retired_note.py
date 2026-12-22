"""The retired local source ID cannot be registered again."""

import tempfile
import unittest
from pathlib import Path

from gateway.registry import Registry, RegistryError


class RetiredLocalSourceTests(unittest.TestCase):
    def test_local_source_id_cannot_be_registered_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            registry = Registry.provision(Path(tmp) / "gateway.sqlite3", private_unattended=False)
            with self.assertRaisesRegex(RegistryError, "retired"):
                registry.set_source("local", url="http://legacy.test/mcp")


if __name__ == "__main__":
    unittest.main()
