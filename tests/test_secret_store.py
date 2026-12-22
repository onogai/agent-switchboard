"""Registry-owned OAuth: atomic settings, redaction and stable signing identity."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from gateway.registry import Registry, RegistryError
from tests.key_fixture import key_environment


class OAuthSecretStoreTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(key_environment())
        self.registry = Registry.provision(Path(self.root) / "gateway.sqlite3")
        self.value = dict(public_origin="https://mcp.fixture.test", client_id="fixture-id",
                          allowed_email="ci@fixture.test", client_secret="fixture-secret")

    def test_unconfigured_and_atomic_configuration(self):
        self.assertIsNone(self.registry.oauth_config())
        self.assertFalse(self.registry.oauth_settings()["configured"])
        response = self.registry.set_oauth(self.value)
        self.assertTrue(response["configured"])
        self.assertNotIn("fixture-secret", repr(response))
        original = self.registry.oauth_config()
        self.assertNotIn("fixture-secret", repr(original))
        with sqlite3.connect(self.registry.path) as db:
            row = db.execute("SELECT client_secret,signing_key FROM oauth_config").fetchone()
            self.assertNotEqual(row[0], original.client_secret)
            self.assertNotEqual(row[1], original.signing_key)
        self.assertEqual(original, Registry(self.registry.path).oauth_config())
        self.registry.validate()

    def test_reconfiguration_retains_secret_and_signing_identity(self):
        self.registry.set_oauth(self.value)
        original = self.registry.oauth_config()
        value = {k:v for k,v in self.value.items() if k != "client_secret"}
        self.registry.set_oauth(dict(value, client_id="new-client"))
        current = self.registry.oauth_config()
        self.assertEqual(original.client_secret, current.client_secret)
        self.assertEqual(original.signing_key, current.signing_key)
        self.registry.set_oauth(dict(value, client_secret="replacement"))
        self.assertEqual("replacement", self.registry.oauth_config().client_secret)
        self.assertEqual(original.signing_key, self.registry.oauth_config().signing_key)

    def test_invalid_updates_leave_previous_configuration_unchanged(self):
        self.registry.set_oauth(self.value)
        original = self.registry.oauth_config()
        for value in ({"client_id": "partial"}, dict(self.value, public_origin="http://remote.test"),
                      dict(self.value, public_origin="https://mcp.test/path"),
                      dict(self.value, client_secret=""), dict(self.value, allowed_email="invalid"),
                      dict(self.value, signing_key="override")):
            with self.subTest(fields=list(value)), self.assertRaises(RegistryError):
                self.registry.set_oauth(value)
            self.assertEqual(original, self.registry.oauth_config())

    def test_missing_first_secret_rejected(self):
        with self.assertRaises(RegistryError):
            self.registry.set_oauth({k:v for k,v in self.value.items() if k != "client_secret"})
        self.assertIsNone(self.registry.oauth_config())

    def test_wrong_key_fails_closed(self):
        self.registry.set_oauth(self.value)
        with key_environment():
            with self.assertRaises(ValueError):
                self.registry.oauth_config()


if __name__ == "__main__":
    unittest.main()
