"""One-shot owning-code provisioning and validation for the host installer."""
import argparse
import os
import sqlite3
import sys
from pathlib import Path

from gateway.master_key import MasterKeyError, resolve_key
from gateway.registry import Registry, RegistryError
from . import auth


def validate_secrets():
    key = os.environ.get("GATEWAY_MASTER_KEY_FILE")
    resolve_key(Path(key) if key else None)
    for name in ("ADMIN_PIN_PEPPER", "ADMIN_SESSION_SECRET"):
        value = os.environ.get(name, "")
        if len(value) < 32 or value.startswith("CHANGE_ME"):
            raise ValueError(f"{name} is missing or invalid")


def validate():
    validate_secrets()
    Registry().validate()
    auth.validate()


def check_upgrade():
    validate_secrets()
    auth.validate()
    return Registry().upgrade_required()


def upgrade():
    validate_secrets()
    auth.validate()
    Registry().upgrade()


def initialize(pin=None):
    validate_secrets()
    Registry.provision(Path(os.environ["GATEWAY_DB_PATH"]))
    auth.initialize()
    if pin is not None:
        auth.set_pin(pin, os.environ['ADMIN_PIN_PEPPER'], expected=(False, 0))
    auth.validate()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("initialize", "validate", "check-upgrade", "upgrade"))
    args = parser.parse_args()
    try:
        if args.action == "initialize":
            initialize(sys.stdin.read().strip() or None)
        elif args.action == "check-upgrade":
            print("legacy" if check_upgrade() else "current")
            return
        elif args.action == "upgrade":
            upgrade()
        else:
            validate()
    except (RegistryError, MasterKeyError) as exc:
        parser.exit(1, f"ERROR: {exc}; inspect state without regenerating credentials\n")
    except (ValueError, OSError, KeyError, sqlite3.Error):
        parser.exit(1, "ERROR: Manager state or required configuration is invalid or inaccessible; inspect without regenerating credentials\n")
    print("Persistent state " + args.action + " OK")


if __name__ == "__main__":
    main()
