"""Canonical file-only master-key loading."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.fernet import Fernet
from gateway.master_key import MasterKeyError, resolve_key
from gateway.upstream_auth import decrypt_token, encrypt_token
from tests.key_fixture import key_environment


class MasterKeyTests(unittest.TestCase):
    def test_existing_file_is_stable(self):
        with key_environment() as key:
            original = key.read_bytes()
            self.assertEqual(original, resolve_key(key))
            self.assertEqual("token-123", decrypt_token(encrypt_token("token-123")))
            self.assertEqual(original, key.read_bytes())

    def test_missing_file_does_not_create(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = Path(tmp) / "missing.key"
            with self.assertRaises(MasterKeyError):
                resolve_key(key)
            self.assertFalse(key.exists())

    def test_legacy_value_never_used(self):
        with patch.dict(os.environ, {"GATEWAY_ENCRYPTION_KEY": Fernet.generate_key().decode()}, clear=True):
            with self.assertRaisesRegex(ValueError, "unavailable"):
                encrypt_token("legacy")
        with key_environment() as key:
            token = encrypt_token("file-only")
            with patch.dict(os.environ, {"GATEWAY_ENCRYPTION_KEY": Fernet.generate_key().decode()}):
                self.assertEqual(decrypt_token(token), "file-only")

    def test_insecure_key_file_rejected(self):
        with key_environment() as key:
            key.chmod(0o644)
            with self.assertRaisesRegex(MasterKeyError, "0600"):
                resolve_key(key)

    def test_malformed_key_rejected(self):
        with key_environment() as key:
            key.write_text("invalid")
            with self.assertRaisesRegex(MasterKeyError, "Invalid"):
                resolve_key(key)

    def test_symlink_rejected(self):
        with key_environment() as key:
            link = key.with_name("link")
            link.symlink_to(key)
            with self.assertRaisesRegex(MasterKeyError, "symlink"):
                resolve_key(link)


if __name__ == "__main__":
    unittest.main()
