"""Disposable file-backed credentials for unit tests."""
from contextlib import contextmanager
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from cryptography.fernet import Fernet


@contextmanager
def key_environment(**extra):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "gateway-master.key"
        path.write_bytes(Fernet.generate_key())
        path.chmod(0o600)
        with patch.dict(os.environ, {"GATEWAY_MASTER_KEY_FILE": str(path), **extra}):
            yield path
