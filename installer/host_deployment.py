"""Trusted Linux Installer for the physically isolated MCP Host.

No Docker access from Core/Manager. Host is created stopped with restart=no.
A missing image, firewall privilege, or unsupported topology leaves Host
unavailable without changing the existing Core/Manager deployment.
"""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import stat
import tempfile
import time
import uuid

from . import deployment_config as deployment, host_firewall as firewall, host_container as container
from .host_contract import HOST_SERVICE, NETWORK

InstallError = deployment.InstallError


@contextlib.contextmanager
def lifecycle_lock(root):
    fd = os.open(root / "host-installer.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def atomic_json(path, value):
    if path.exists() or path.is_symlink():
        deployment.private_file(path)
    fd, temporary = tempfile.mkstemp(prefix=".host-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(value, stream, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        Path(temporary).unlink(missing_ok=True)


def desired_running(root):
    path = root / "host-container.json"
    if not path.exists() and not path.is_symlink():
        return True
    deployment.private_file(path)
    value = json.loads(path.read_text())
    if not isinstance(value, dict) or set(value) != {"desired_running"} or type(value["desired_running"]) is not bool:
        raise InstallError("Invalid MCP Host container intent")
    return value["desired_running"]


def set_desired(root, running):
    atomic_json(root / "host-container.json", {"desired_running": running})


def observe(root, phase, *, boot_id=None, started=None):
    value = {"desired_running": desired_running(root), "observed": phase,
             "boot_id": boot_id, "observed_at": int(time.time())}
    if started is not None:
        value.update(container_id=started["Id"], started_at=started["State"]["StartedAt"])
    atomic_json(deployment.core_directory(root) / "host-physical.json", value)
    return value


def last_observation(root):
    path = deployment.core_directory(root) / "host-physical.json"
    try:
        deployment.private_file(path)
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else {}
    except (InstallError, OSError, ValueError):
        return {}


def host_directory(root):
    path = root / "mcp-host"
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise InstallError("MCP Host state must be an operator-owned directory (0700)")
    return path


def fence(root, containers):
    gateway = containers.get("mcp")
    if gateway and gateway["State"]["Running"]:
        container.docker("exec", gateway["Id"], "python", "-m", "gateway.host_cli", "physical-fence")


def stop_for_reconcile(root, *, explicit=False):
    containers = container.owned(root)
    if explicit:
        set_desired(root, False)
    elif not (root/"host-container.json").exists():
        set_desired(root, True)
    row = containers.get(HOST_SERVICE)
    if row and row["State"]["Running"]:
        observe(root, "transitioning")
        # A failed trusted fence must not prevent physically stopping Host.
        try:
            fence(root, containers)
        except InstallError:
            pass  # Physical stop is fail-closed even if Core is unavailable.
        finally:
            container.docker("stop", "--time", "15", row["Id"])
        row = container.inspect("container", row["Id"])
        if row["State"]["Running"]:
            raise InstallError("Could not confirm MCP Host stop")
    observe(root, "stopped" if not desired_running(root) else "unavailable")


def reconcile(root, compose_run):
    """Caller owns lifecycle_lock; Core and Manager are already running."""
    if not desired_running(root):
        stop_for_reconcile(root)
        return observe(root, "stopped")
    observe(root, "transitioning")
    containers = container.owned(root)
    row = containers.get(HOST_SERVICE)
    if row and row["State"]["Running"]:
        stop_for_reconcile(root)
    started_id = None
    try:
        pinned = container.image()
        container.verify_local_daemon()
        host_directory(root)
        container.ensure_network(root, containers)
        # Apply enforcement before any Host execution. Network joins themselves
        # run no Host code. Only trusted, owned Core/Manager containers join.
        firewall.apply()
        container.attach_peers(containers)
        compose_run("up", "--no-start", "--no-deps", "--no-build", "--pull", "never", HOST_SERVICE)
        containers = container.owned(root)
        row = containers[HOST_SERVICE]
        container.verify_container(row, pinned, root, running=False)
        container.verify_network(root, container.inspect("network", NETWORK), {r["Id"] for r in containers.values()})
        container.verify_peer_addresses(containers)
        fence(root, containers)
        firewall.verify()
        started_id = row["Id"]
        container.docker("start", started_id)
        started = container.inspect("container", started_id)
        container.verify_container(started, pinned, root, running=True)
        container.verify_peer_addresses(container.owned(root))
        firewall.verify()
        # Do not let the worker resume until the management plane is reachable
        # and the boot hold has prevented any automatic application launch.
        deadline = time.monotonic() + 15
        while True:
            result = container.docker("exec", containers["mcp"]["Id"], "python", "-m", "gateway.host_cli",
                            "physical-ready", check=False)
            if result.returncode == 0:
                break
            if time.monotonic() >= deadline:
                raise InstallError("Managed Host did not reach passive startup")
            time.sleep(.5)
        return observe(root, "running", boot_id=uuid.uuid4().hex, started=started)
    except BaseException:
        if started_id is not None:
            container.docker("stop", "--time", "15", started_id)
        observe(root, "unavailable")
        raise


def verify_running(root, containers):
    row = containers[HOST_SERVICE]
    observation = last_observation(root)
    if (not desired_running(root) or observation.get("observed") != "running"
            or observation.get("desired_running") is not True
            or not isinstance(observation.get("boot_id"), str)
            or not observation["boot_id"]
            or observation.get("container_id") != row["Id"]
            or not row["State"].get("StartedAt")
            or observation.get("started_at") != row["State"]["StartedAt"]):
        raise InstallError("Running Host has no matching trusted startup observation")
    container.verify_local_daemon()
    container.verify_container(row, container.image(), root, running=True)
    container.verify_peer_addresses(containers)
    container.verify_network(root, container.inspect("network", NETWORK), {r["Id"] for r in containers.values()})
    firewall.verify()
    return {**observation, "firewall": "verified"}


def start(root, compose_run):
    """Explicit local start is a no-op for a verified current managed boot."""
    containers = container.owned(root)
    row = containers.get(HOST_SERVICE)
    if row and row["State"]["Running"] and desired_running(root):
        try:
            return verify_running(root, containers)
        except (InstallError, OSError, ValueError):
            pass  # Reconcile stops it before any repair or firewall changes.
    set_desired(root, True)
    return reconcile(root, compose_run)


def status(root):
    containers = container.owned(root)
    row = containers.get(HOST_SERVICE)
    if row and row["State"]["Running"]:
        try:
            return verify_running(root, containers)
        except (InstallError, OSError, ValueError):
            stop_for_reconcile(root)
            raise InstallError("MCP Host stopped: isolation or managed startup verification failed") from None
    previous = last_observation(root)
    value = observe(root, "unavailable" if desired_running(root) else "stopped")
    # Fence a retained catalog even if the physical container already crashed.
    if previous.get("observed") in ("running", "transitioning"):
        try:
            fence(root, containers)
        except InstallError:
            pass  # Worker observes unavailable and fences on its own.
    return {**value, "container_id": row["Id"] if row else None}
