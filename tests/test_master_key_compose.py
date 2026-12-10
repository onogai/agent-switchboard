"""Compose security guarantees."""

from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ComposeTests(unittest.TestCase):
    def test_secrets_are_loaded_from_private_runtime_files(self):
        fresh = (ROOT / "compose.yaml").read_text(encoding="utf-8")
        self.assertIn("${SWITCHBOARD_STATE_ROOT:?Use ./switchboard}/secrets.env", fresh)
        self.assertNotIn("runtime.env", fresh)
        self.assertEqual(fresh.count('source: "${SWITCHBOARD_STATE_ROOT:?Use ./switchboard}"'), 2)
        self.assertEqual(fresh.count("create_host_path: false"), 2)
        self.assertEqual(2, fresh.count("GATEWAY_DB_PATH:"))
        self.assertNotIn("GATEWAY_ENCRYPTION_KEY:", fresh)
        self.assertEqual(2, fresh.count("GATEWAY_MASTER_KEY_FILE: /data/gateway-master.key"))
        self.assertNotIn("GATEWAY_BOOTSTRAP_LEGACY_SOURCES:", fresh)
        self.assertNotIn("GATEWAY_MINIMAL_LOCAL_TOOLS:", fresh)

    def test_core_and_manager_have_independent_host_interfaces(self):
        fresh = (ROOT / "compose.yaml").read_text(encoding="utf-8")
        self.assertIn("${BIND_ADDRESS:?Use ./switchboard}", fresh)
        self.assertIn('host_ip: "${MANAGER_BIND_ADDRESS:?Use ./switchboard}"', fresh)
        self.assertIn('published: "${MANAGER_PORT:?Use ./switchboard}"', fresh)
        self.assertIn('ADMIN_SECURE_COOKIE: "${ADMIN_SECURE_COOKIE:?Use ./switchboard}"', fresh)
        self.assertIn("no-new-privileges:true", fresh)
        self.assertIn("cap_drop: [ALL]", fresh)

    def test_master_key_not_a_bootstrap_setting(self):
        example = (ROOT / ".env.example").read_text(encoding="utf-8")
        self.assertNotIn("GATEWAY_MASTER_KEY_FILE=", example)
        self.assertNotIn("GATEWAY_ENCRYPTION_KEY=", example)



if __name__ == "__main__":
    unittest.main()
