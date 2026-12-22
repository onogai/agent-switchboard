"""R1.3 manifest, inventory and ownership contract, without Docker/network."""
import os
from pathlib import Path
import stat
import tempfile
import unittest

from installer import addon_contract as contract


class AddonContractTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.checkout = self.root / "source"
        self.checkout.mkdir()
        self.manifest = self.checkout / "switchboard-addon.yaml"
        self.base = "id: tasks\nname: Tasks\nmcp_port: 8776\nmcp_path: /mcp\n"
        self.selection = {"repository": "https://github.com/example/tasks",
                          "ref": "main", "commit": "a" * 40}

    def parse(self, extra=""):
        self.manifest.write_text(self.base + extra, encoding="utf-8")
        return contract.read_manifest(self.checkout)

    def test_minimal_manifest_and_explicit_dependencies(self):
        self.assertEqual(self.parse()["mcp_auth"], "none")
        self.assertFalse(self.parse()["requires_core_mcp"])
        result = self.parse("mcp_auth: bearer\nui_port: 8776\nui_path: /internal/ui\n"
                            "ui_auth: bearer\nrequires_core_mcp: true\n")
        self.assertTrue(result["requires_core_mcp"])
        self.assertEqual(result["ui_auth"], "bearer")

    def test_reject_legacy_and_invalid_manifest(self):
        for extra in ("schema: 2\n", "services: tasks\n", "postgres: true\n", "ui_port: 1\n",
                      "ui_auth: bearer\n", "mcp_auth: basic\n",
                      "mcp_port: 123\n", "requires_core_mcp: maybe\n"):
            with self.subTest(extra=extra), self.assertRaises(contract.ContractError):
                self.parse(extra)
        self.base = self.base.replace("8776", "65536")
        with self.assertRaises(contract.ContractError):
            self.parse()

    def test_native_ui_manifest_and_icon_safety(self):
        for extra in ("ui_port: 8776\nui_path: /../admin\n",
                      "ui_port: 99999\nui_path: /ui\n",
                      "ui_port: 8776\nui_path: /ui\nui_auth: basic\n",
                      "ui_service: other\n", "ui_secret: token\n"):
            with self.subTest(extra=extra), self.assertRaises(contract.ContractError):
                self.parse(extra)
        icon = self.checkout / "icon.svg"
        icon.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><circle cx="32" cy="32" r="20"/></svg>')
        self.assertEqual(self.parse("icon: icon.svg\n")["icon"], "icon.svg")
        with self.assertRaises(contract.ContractError):
            self.parse("icon: ../outside.svg\n")

    def test_instance_identity(self):
        self.assertEqual(contract.instance_name("tasks2"), "tasks2")
        for value in ("tasks-2", "Tasks", "mcp", "switchboard", "../tasks", "x" * 31):
            with self.subTest(value=value), self.assertRaises(contract.ContractError):
                contract.instance_name(value)

    def test_selection_is_exact_and_private(self):
        instance = contract.instance_directory(self.root, "tasks", create=True)
        state = contract.state_directory(instance, create=True)
        contract.save_selection(instance, self.selection)
        self.assertEqual(contract.load_selection(instance), self.selection)
        self.assertEqual(stat.S_IMODE((instance / "installation.json").stat().st_mode), 0o600)
        self.assertFalse((state / "installation.json").exists())
        # Selection is advanced before deployment; failure cannot imply downgrade.
        changed = dict(self.selection, commit="b" * 40, ui_title="Tasks test")
        contract.save_selection(instance, changed)
        self.assertEqual(contract.load_selection(instance), changed)
        self.assertEqual(set(instance.iterdir()), {state, instance / "installation.json"})
        with self.assertRaises(contract.ContractError):
            contract.save_selection(instance, dict(changed, enabled=True))
        self.assertEqual(contract.load_selection(instance), changed)

    def test_unsafe_inventory_and_state_refused(self):
        instance = contract.instance_directory(self.root, "tasks", create=True)
        (instance / "state").symlink_to(self.checkout)
        with self.assertRaises(contract.ContractError):
            contract.state_directory(instance)
        outside = self.root / "outside"
        outside.write_text("unchanged")
        outside.chmod(0o600)
        (instance / "installation.json").symlink_to(outside)
        with self.assertRaises(contract.ContractError):
            contract.save_selection(instance, self.selection)
        self.assertEqual(outside.read_text(), "unchanged")

    def test_secret_permissions_and_hardlinks(self):
        instance = contract.instance_directory(self.root, "tasks", create=True)
        state = contract.state_directory(instance, create=True)
        secrets = state / "secrets"
        secrets.mkdir(mode=0o700)
        token = secrets / "mcptoken"
        token.write_text("abc_123\n")
        token.chmod(0o600)
        self.assertEqual(contract.read_token(state, "mcptoken"), "abc_123")
        os.link(token, self.root / "hardlink")
        with self.assertRaises(contract.ContractError):
            contract.read_token(state, "mcptoken")

    def test_credentialed_repository_and_invalid_ref_rejected(self):
        for value in ("https://token@github.com/example/tasks",
                      "https://github.com/example/tasks?token=x", "file:///tmp/tasks"):
            with self.subTest(value=value), self.assertRaises(contract.ContractError):
                contract.repository_url(value)
        for value in ("../main", "main//feature", "-main", "main.lock"):
            with self.subTest(value=value), self.assertRaises(contract.ContractError):
                contract.selected_ref(value)

    def test_only_five_standard_variables(self):
        state = self.root / "addons/tasks/state"
        env = contract.deployment_environment("tasks", state, "net", "1000", "1000")
        self.assertEqual(set(env), {"SWITCHBOARD_ADDON_INSTANCE_NAME",
                                     "SWITCHBOARD_ADDON_STATE_DIR", "SWITCHBOARD_NETWORK",
                                     "HOST_UID", "HOST_GID"})
        self.assertEqual(contract.deployment_environment("tasks", state, "net", "1000", "1000",
                           core_url="http://mcp:8767/mcp"),
                         dict(env, CORE_MCP_URL="http://mcp:8767/mcp"))

    def test_labels_and_implicit_aliases_even_when_stopped(self):
        state = self.root / "addons/tasks/state"
        row = {"Config": {"Labels": {"com.docker.compose.project": "tasks",
                contract.OWNERSHIP_LABEL: str(state), "com.docker.compose.service": "tasksworker"}},
               "Name": "/tasks-worker-1", "State": {"Running": False},
               "NetworkSettings": {"Networks": {"net": {"Aliases": ["tasks2"]}}}}
        self.assertTrue(contract.owned_container(row, "tasks", state))
        self.assertFalse(contract.owned_container(row, "tasks", self.root / "foreign"))
        self.assertFalse(contract.owned_container(row, "tasks2", state))
        self.assertEqual(contract.shared_aliases(row, "net"), {"tasks-worker-1", "tasksworker", "tasks2"})
        self.assertEqual(contract.shared_aliases(row, "other"), set())
