import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gateway import host_cli
from gateway.host_management import HostManagement
from gateway.host_operations import OperationStore
from gateway.registry import Registry


class HostCLITests(unittest.TestCase):
    def test_local_cli_exact_digest_and_same_journal(self):
        with tempfile.TemporaryDirectory() as tmp:
            registry = Registry.provision(Path(tmp)/"gateway.sqlite3", private_unattended=False)
            store = OperationStore.for_registry(registry)
            store.provision()
            store.set_runtime_intent(True)
            service = HostManagement(registry)
            service.put_recipe("example", {"repository": "https://github.com/example/server.git",
                "commit": "a"*40, "recipe": "python-project", "transport": "stdio", "command": ["server"]})
            op = service.create_request("install", "example", "example")
            with patch.object(host_cli, "Registry", return_value=registry), patch("sys.stdout", new_callable=io.StringIO), patch("sys.stderr", new_callable=io.StringIO):
                self.assertEqual(1, host_cli.main(["approve", op["id"], "--digest", "wrong"]))
                self.assertIsNone(store.claim_approved_request())
                self.assertEqual(0, host_cli.main(["approve", op["id"], "--digest", op["digest"]]))
                self.assertEqual("local-operator", store.get_operation(op["id"])["decided_by"])
                self.assertEqual(op["id"], store.claim_approved_request()["id"])
                self.assertEqual(1, host_cli.main(["approve", op["id"], "--digest", op["digest"]]))
                self.assertEqual(0, host_cli.main(["lifecycle", "disable"]))
                self.assertEqual("disable", store.claim_lifecycle()["action"])
