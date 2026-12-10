"""One-shot owning-code provisioning and validation for the host installer."""
import argparse
import os
import sqlite3
import sys
from pathlib import Path

from gateway.master_key import MasterKeyError, resolve_key
from gateway.registry import Registry, RegistryError
from gateway.host_operations import OperationStore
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
    registry = Registry()
    registry.validate()
    OperationStore.for_registry(registry).validate()
    auth.validate()


def check_upgrade():
    validate_secrets()
    auth.validate()
    registry = Registry()
    required = registry.upgrade_required()
    store = OperationStore.for_registry(registry)
    if store.path.exists() or store.path.is_symlink():
        store.validate()
        return required
    if not required:
        raise ValueError("Host operation journal is missing; inspect retained state")
    return True


def upgrade():
    validate_secrets()
    auth.validate()
    registry = Registry()
    required = registry.upgrade_required()
    store = OperationStore.for_registry(registry)
    if not store.path.exists() and not store.path.is_symlink():
        if not required:
            raise ValueError("Host operation journal is missing; inspect retained state")
        # Provision before the Registry schema commit. An interruption leaves
        # a valid empty journal and a still-upgradeable Registry, not a missing
        # journal that is indistinguishable from lost user state.
        store.provision()
    store.validate()
    registry.upgrade()


def initialize(pin=None):
    validate_secrets()
    registry = Registry.provision(Path(os.environ["GATEWAY_DB_PATH"]))
    store = OperationStore.for_registry(registry)
    store.provision()
    store.validate()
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
