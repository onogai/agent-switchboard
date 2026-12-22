"""Host-only deployment inputs and ownership checks. No application dependencies."""
from __future__ import annotations

import ipaddress
import json
import os
import re
import stat
import subprocess
from pathlib import Path

from .host_contract import HOST_SERVICE, HOST_IMAGE, HOST_IP, NETWORK

PROJECT = "agent-switchboard"
CORE_SERVICES = frozenset({"mcp", "infrastructure_admin"})
SERVICES = CORE_SERVICES | {HOST_SERVICE}
DEFAULTS = {
    "BIND_ADDRESS": "127.0.0.1",
    "MCP_PORT": "18766",
    "MANAGER_BIND_ADDRESS": "127.0.0.1",
    "MANAGER_PORT": "18770",
    "ADMIN_SECURE_COOKIE": "1",
}
KEY = re.compile(r"^[A-Za-z_][A-Za-z_0-9]*$")


class InstallError(Exception):
    """Operational error with no credential values."""


def state_root(checkout: Path, selected: str | Path | None = None) -> Path:
    """Resolve the root without creating it or following symlinks."""
    checkout = checkout.resolve()
    candidate = (Path(selected).expanduser() if selected is not None
                 else checkout.parent / "switchboard-state")
    if not candidate.is_absolute():
        raise InstallError("State root must be an absolute path")
    if ".." in candidate.parts or any(ord(c) < 32 or ord(c) == 127 for c in str(candidate)):
        raise InstallError("Unsafe state-root path")
    try:
        for path in (*reversed(candidate.parents), candidate):
            if path.is_symlink():
                raise InstallError("State root must not traverse symlinks")
        root = candidate.resolve()
        if root == checkout or checkout in root.parents or root in checkout.parents:
            raise InstallError("State root must be separate from the checkout")
        if root.exists():
            info = root.stat()
            if not stat.S_ISDIR(info.st_mode):
                raise InstallError("State root must be a directory")
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise InstallError("State root must be owned by the operator with mode 0700")
        elif not root.parent.is_dir():
            raise InstallError("State root parent must already exist")
        return root
    except OSError:
        raise InstallError("Cannot inspect state root") from None


def core_directory(root: Path) -> Path:
    """The Core/Manager bind boundary, distinct from installer and add-on data."""
    path = root / "core"
    if path.exists() or path.is_symlink():
        try:
            info = path.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) != 0o700):
                raise InstallError("Core state must be an operator-owned directory (0700)")
        except OSError:
            raise InstallError("Cannot inspect Core state") from None
    return path


def private_file(path: Path) -> None:
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise InstallError(f"{path.name} must be an operator-owned regular file (0600)")
    except OSError:
        raise InstallError(f"Missing or inaccessible {path.name}") from None


def env_file(path: Path) -> dict[str, str]:
    """Parse literal KEY=value assignments; never interpolate or echo values."""
    try:
        if path.is_symlink() or not path.is_file():
            raise InstallError(f"Missing or unsafe {path.name}")
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        raise InstallError(f"Cannot read {path.name}") from None
    result = {}
    for number, source in enumerate(lines, 1):
        line = source.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:]
        if "=" not in line:
            raise InstallError(f"{path.name}:{number}: expected KEY=value")
        name, value = (part.strip() for part in line.split("=", 1))
        if not KEY.fullmatch(name) or name in result:
            raise InstallError(f"{path.name}:{number}: invalid or repeated variable name")
        if value.startswith(("'", '"')):
            if len(value) < 2 or value[-1] != value[0]:
                raise InstallError(f"{path.name}:{number}: unmatched quotes")
            value = value[1:-1]
        if any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise InstallError(f"{path.name}:{number}: invalid value")
        result[name] = value
    return result


def effective_settings(overrides: dict[str, str]) -> dict[str, str]:
    if overrides.keys() - DEFAULTS.keys():
        raise InstallError("Unsupported deployment override")
    settings = DEFAULTS | overrides
    for name in ("BIND_ADDRESS", "MANAGER_BIND_ADDRESS"):
        try:
            ipaddress.ip_address(settings[name])
        except ValueError:
            raise InstallError(f"{name} must be an IP address") from None
    for name in ("MCP_PORT", "MANAGER_PORT"):
        raw = settings[name]
        if not re.fullmatch(r"[0-9]{1,5}", raw) or not 1024 <= int(raw) <= 65535:
            raise InstallError(f"{name} must be a TCP port from 1024 to 65535")
        settings[name] = str(int(raw))
    if settings["MCP_PORT"] == settings["MANAGER_PORT"]:
        raise InstallError("MCP_PORT and MANAGER_PORT must differ")
    if settings["ADMIN_SECURE_COOKIE"] not in {"0", "1"}:
        raise InstallError("ADMIN_SECURE_COOKIE must be 0 or 1")
    return settings


def read_overrides(root: Path) -> dict[str, str]:
    path = root / "deployment.env"
    if not path.exists() and not path.is_symlink():
        return {}
    private_file(path)
    values = env_file(path)
    effective_settings(values)
    return values


def read_bootstrap(path: Path) -> tuple[dict[str, str], str | None]:
    """Read optional first-use input. The caller must only invoke on a new root."""
    if not path.exists() and not path.is_symlink():
        return {}, None
    private_file(path)
    values = env_file(path)
    pin = values.pop("ADMIN_PIN", None)
    if pin is not None and not re.fullmatch(r"[0-9]{6}", pin):
        raise InstallError("ADMIN_PIN must be exactly six digits")
    effective_settings(values)
    return values, pin


def operator_identity() -> tuple[str, str]:
    uid, gid = os.getuid(), os.getgid()
    if uid <= 0 or gid <= 0:
        raise InstallError("Installation requires non-root UID/GID")
    return str(uid), str(gid)


def container_matches(details: dict, service: str, root: Path,
                      uid: str, gid: str) -> bool:
    """A fixed Compose project is owned by its canonical /data mount, not checkout."""
    try:
        labels = details["Config"]["Labels"] or {}
        mounts = [m for m in details["Mounts"] if m["Destination"] == "/data"]
        nested = any(m["Destination"].startswith("/data/") for m in details["Mounts"])
        return (
            service in SERVICES
            and labels.get("com.docker.compose.project") == PROJECT
            and labels.get("com.docker.compose.service") == service
            and labels.get("com.docker.compose.oneoff", "False").lower() == "false"
            and details["Config"]["User"] == f"{uid}:{gid}"
            and not nested
            and len(mounts) == 1
            and mounts[0]["Type"] == "bind"
            and mounts[0]["Source"] == str(root.parent / "mcp-host" if service == HOST_SERVICE else root)
            and mounts[0]["RW"] is True
        )
    except (KeyError, TypeError, AttributeError):
        return False


def _docker_output(*args: str) -> str:
    try:
        result = subprocess.run(
            ["docker", *args], capture_output=True, text=True, check=True, timeout=30
        )
        return result.stdout
    except (OSError, subprocess.SubprocessError):
        raise InstallError("Cannot inspect Docker project ownership") from None


def verify_project(root: Path, *, settings: dict[str, str] | None = None) -> dict[str, dict]:
    """Verify ownership; doctor additionally checks running services and actual bindings."""
    uid, gid = operator_identity()
    ids = _docker_output("ps", "-aq", "--filter",
                         f"label=com.docker.compose.project={PROJECT}").split()
    if not ids:
        if settings is not None:
            raise InstallError("Core and Manager are not running")
        return {}
    try:
        rows = json.loads(_docker_output("inspect", *ids))
        if not isinstance(rows, list) or len(rows) != len(ids):
            raise ValueError
        owned = {}
        for row in rows:
            service = row["Config"]["Labels"]["com.docker.compose.service"]
            if service in owned or not container_matches(row, service, root, uid, gid):
                raise ValueError
            owned[service] = row
            if settings is not None and service != HOST_SERVICE:
                if row["State"]["Running"] is not True:
                    raise InstallError(f"{service} is not running")
                target, bind, port = (("8766/tcp", "BIND_ADDRESS", "MCP_PORT")
                                      if service == "mcp" else
                                      ("8768/tcp", "MANAGER_BIND_ADDRESS", "MANAGER_PORT"))
                published = {key: value for key, value in
                             row["NetworkSettings"]["Ports"].items() if value}
                bindings = published.get(target, [])
                if (set(published) != {target} or len(bindings) != 1
                        or ipaddress.ip_address(bindings[0]["HostIp"]) != ipaddress.ip_address(settings[bind])
                        or bindings[0]["HostPort"] != settings[port]):
                    raise InstallError(f"{service} published ports differ from deployment settings; run up")
                if service == "infrastructure_admin":
                    cookies = [value for value in row["Config"]["Env"]
                               if value.startswith("ADMIN_SECURE_COOKIE=")]
                    if cookies != ["ADMIN_SECURE_COOKIE=" + settings["ADMIN_SECURE_COOKIE"]]:
                        raise InstallError("Manager cookie policy differs from deployment settings; run up")
        if settings is not None and not CORE_SERVICES <= owned.keys():
            raise InstallError("Core and Manager are not both running")
        return owned
    except (ValueError, KeyError, TypeError, AttributeError):
        raise InstallError("Docker project ownership or persistent root mismatch") from None


def compose_command(checkout: Path, root: Path, settings: dict[str, str],
                    *args: str) -> list[str]:
    """Pass only nonsecret effective values; do not load an implicit .env."""
    uid, gid = operator_identity()
    values = effective_settings(settings) | {
        "HOST_UID": uid, "HOST_GID": gid, "SWITCHBOARD_STATE_ROOT": str(root),
        "MCP_HOST_STATE_ROOT": str(root.parent / "mcp-host"),
        "MCP_HOST_IMAGE": HOST_IMAGE, "MCP_HOST_IP": HOST_IP, "MCP_HOST_NETWORK": NETWORK,
    }
    # Keep Docker connection settings (DOCKER_HOST, context, etc.), not Compose
    # options from the caller's shell. Explicit assignments override shell values.
    command = ["env"]
    for name in sorted(os.environ):
        if name.startswith("COMPOSE_"):
            command += ["-u", name]
    command += [f"{name}={value}" for name, value in values.items()]
    return command + [
        "docker", "compose", "--project-directory", str(checkout),
        "-p", PROJECT, "--env-file", os.devnull, "-f", str(checkout / "compose.yaml"),
        *args,
    ]
