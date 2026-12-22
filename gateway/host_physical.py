"""Read the trusted Installer's physical intent and last observation.

This is not Docker access and not a claim that a previous observation is
current. The Host container cannot write this file or mount Core state.
"""
import json
import os
import stat


def read_physical_state(registry):
    path = registry.path.with_name("host-physical.json")
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError("Unsafe physical observation")
        value = json.loads(path.read_text())
        if (not isinstance(value, dict) or type(value.get("desired_running")) is not bool
                or value.get("observed") not in ("running", "stopped", "unavailable", "transitioning")
                or type(value.get("observed_at")) is not int
                or (value["observed"] == "running" and
                    (not value["desired_running"] or not isinstance(value.get("boot_id"), str)))):
            raise ValueError("Invalid physical observation")
        return value
    except FileNotFoundError:
        # Standalone tests/development may wire the backend without Installer.
        # A standard installed Core always has an Installer observation.
        if os.environ.get("MCP_HOST_MANAGED") != "1":
            return None
        return {"desired_running": None, "observed": "unavailable", "boot_id": None,
                "observed_at": None}
    except (OSError, ValueError, TypeError):
        return {"desired_running": None, "observed": "unavailable", "boot_id": None,
                "observed_at": None}


def physical_execution_permitted(registry):
    """Last trusted startup observation allows an attempt, not a live health claim."""
    state = read_physical_state(registry)
    return state is None or state["observed"] == "running"
