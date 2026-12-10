"""Trusted Linux Installer for the physically isolated MCP Host.

No Docker access from Core/Manager. Host is created stopped with restart=no.
A missing image, firewall privilege, or unsupported topology leaves Host
unavailable without changing the existing Core/Manager deployment.
"""
import contextlib
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import time
import uuid

from . import deployment_config as deployment, host_firewall as firewall
from .host_contract import (HOST_SERVICE, HOST_IMAGE, HOST_REVISION, NETWORK, BRIDGE,
                            SUBNET, GATEWAY, HOST_IP, PEERS, DNS, OWNER_LABEL)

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


def observe(root, phase, *, boot_id=None):
    value = {"desired_running": desired_running(root), "observed": phase,
             "boot_id": boot_id, "observed_at": int(time.time())}
    atomic_json(deployment.core_directory(root) / "host-physical.json", value)
    return value


def docker(*args, check=True):
    return firewall.command("docker", *args, check=check)


def inspect(kind, name, *, missing=False):
    result = docker(kind, "inspect", name, check=False)
    if result.returncode:
        # Docker daemon errors are not evidence of absence.
        if missing and ("No such" in result.stderr or "no such" in result.stderr):
            return None
        raise InstallError("Cannot inspect Docker " + kind + ": " + name)
    try:
        values = json.loads(result.stdout)
        if not isinstance(values, list) or len(values) != 1:
            raise ValueError
        return values[0]
    except (ValueError, KeyError, TypeError) as exc:
        raise InstallError("Invalid Docker inspection") from exc


def owned(root):
    return deployment.verify_project(deployment.core_directory(root))


def host_directory(root):
    path = root / "mcp-host"
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise InstallError("MCP Host state must be an operator-owned directory (0700)")
    return path


def image():
    value = inspect("image", HOST_IMAGE, missing=True)
    if value is None:
        raise InstallError("Pinned MCP Host image unavailable; run ./switchboard host build HOST_CHECKOUT")
    if (value.get("Config", {}).get("Labels") or {}).get("org.opencontainers.image.revision") != HOST_REVISION:
        raise InstallError("Pinned MCP Host image revision label mismatch")
    if not str(value.get("Id", "")).startswith("sha256:"):
        raise InstallError("Invalid pinned MCP Host image ID")
    return value


def build_image(checkout, source):
    """Build only a pinned Git tree. No working-tree edits or credentials in context."""
    source = Path(source).expanduser().resolve()
    pin = subprocess.run(["git", "-C", str(source), "rev-parse", HOST_REVISION+"^{commit}"],
                         text=True, capture_output=True, check=True).stdout.strip()
    if pin != HOST_REVISION:
        raise InstallError("MCP Host source revision mismatch")
    planner = subprocess.run(["git", "-C", str(source), "show", HOST_REVISION+":host/recipes.py"],
                             capture_output=True, check=True).stdout
    if planner != (checkout/"gateway"/"host_recipe_plan.py").read_bytes():
        raise InstallError("Pinned Host recipe planner differs from trusted Core")
    # git archive excludes .git, local credentials, untracked and modified files.
    with tempfile.TemporaryFile() as archive:
        subprocess.run(["git", "-C", str(source), "archive", HOST_REVISION],
                       stdout=archive, check=True)
        archive.seek(0)
        subprocess.run(["docker", "build", "--label",
                        "org.opencontainers.image.revision="+HOST_REVISION,
                        "-t", HOST_IMAGE, "-"], stdin=archive, check=True)
    return image()["Id"]


def verify_network(root, value, allowed_ids):
    try:
        expected = {"Subnet": SUBNET, "Gateway": GATEWAY}
        config = value["IPAM"]["Config"]
        if (value["Driver"] != "bridge" or value["Scope"] != "local"
                or value["EnableIPv6"] is not False or value.get("Internal") is not False
                or len(config) != 1 or any(config[0].get(k) != v for k,v in expected.items())
                or value["Options"].get("com.docker.network.bridge.name") != BRIDGE
                or (value["Labels"] or {}).get(OWNER_LABEL) != str(root)
                or set(value.get("Containers") or {}) - set(allowed_ids)):
            raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise InstallError("MCP Host network ownership or isolation topology mismatch") from exc


def verify_local_daemon():
    if os.environ.get("DOCKER_CONTEXT"):
        endpoint = json.loads(docker("context", "inspect", "--format", "{{json .Endpoints.docker.Host}}").stdout)
    elif os.environ.get("DOCKER_HOST"):
        endpoint = os.environ["DOCKER_HOST"]
    else:
        endpoint = json.loads(docker("context", "inspect", "--format", "{{json .Endpoints.docker.Host}}").stdout)
    if endpoint not in ("unix:///var/run/docker.sock", "unix:///run/docker.sock"):
        raise InstallError("MCP Host requires the local Linux Docker socket")
    info = json.loads(docker("info", "--format", "{{json .}}").stdout)
    if (info.get("OSType") != "linux" or info.get("LiveRestoreEnabled") is not False
            or any("rootless" in v for v in info.get("SecurityOptions", []))):
        raise InstallError("MCP Host requires rootful Linux Docker with live-restore disabled")


def verify_peer_addresses(containers):
    for service, addr in PEERS.items():
        row = containers.get(service)
        if (row is None or not row["State"]["Running"] or
                row["NetworkSettings"]["Networks"].get(NETWORK, {}).get("IPAddress") != addr):
            raise InstallError("Trusted peer attachment changed: " + service)


def ensure_network(root, containers):
    value = inspect("network", NETWORK, missing=True)
    ids = {row["Id"] for row in containers.values()}
    if value is None:
        subnet = ipaddress.IPv4Network(SUBNET)
        if any(subnet.overlaps(ipaddress.IPv4Network(route)) for route in firewall.local_routes(include_covered=True)):
            raise InstallError("Dedicated MCP Host subnet conflicts with an existing local route")
        docker("network", "create", "--driver", "bridge", "--subnet", SUBNET,
               "--gateway", GATEWAY, "--opt", "com.docker.network.bridge.name="+BRIDGE,
               "--label", OWNER_LABEL+"="+str(root), NETWORK)
        value = inspect("network", NETWORK)
    verify_network(root, value, ids)
    return value


def attach_peers(containers):
    for service, address in PEERS.items():
        row = containers.get(service)
        if row is None or row["State"]["Running"] is not True:
            raise InstallError("Core and Manager must be running before MCP Host")
        current = row["NetworkSettings"]["Networks"].get(NETWORK)
        if current is None:
            docker("network", "connect", "--ip", address, NETWORK, row["Id"])
        elif current.get("IPAddress") != address:
            raise InstallError("Trusted peer address differs from reserved address: " + service)


def verify_container(row, pinned, root, *, running):
    try:
        config, hc = row["Config"], row["HostConfig"]
        networks = row["NetworkSettings"]["Networks"]
        endpoint = networks[NETWORK]
        uid, gid = deployment.operator_identity()
        expected_env = dict(item.split("=", 1) for item in pinned["Config"]["Env"])
        expected_env.update(MCP_HOST_ROOT="/data", MCP_HOST_NAME="mcp-host", MCP_HOST_BOOT_PASSIVE="1")
        actual_env = dict(item.split("=", 1) for item in config["Env"])
        if (row["Image"] != pinned["Id"] or row["State"]["Running"] is not running
                or not deployment.container_matches(row, HOST_SERVICE, deployment.core_directory(root), uid, gid)
                or len(row["Mounts"]) != 1 or set(networks) != {NETWORK}
                or endpoint.get("IPAMConfig", {}).get("IPv4Address") != HOST_IP
                or running and endpoint.get("IPAddress") != HOST_IP
                or endpoint.get("GlobalIPv6Address") or "mcp-host" not in endpoint.get("Aliases", [])
                or hc["RestartPolicy"]["Name"] != "no" or hc["Privileged"] is not False
                or hc["ReadonlyRootfs"] is not True or hc.get("CapAdd")
                or set(hc.get("CapDrop") or []) != {"ALL"} or hc.get("Devices")
                or hc.get("DeviceRequests") or hc.get("VolumesFrom")
                or hc.get("PidMode") == "host" or hc.get("IpcMode") == "host"
                or hc.get("NetworkMode") != NETWORK
                or hc.get("PublishAllPorts") or hc.get("PortBindings")
                or set(hc.get("Dns") or []) != set(DNS)
                or not any(v in ("no-new-privileges", "no-new-privileges:true") for v in hc["SecurityOpt"])
                or any(hc["Sysctls"].get(k) != "1" for k in (
                    "net.ipv6.conf.all.disable_ipv6", "net.ipv6.conf.default.disable_ipv6"))
                or config["Entrypoint"] != pinned["Config"]["Entrypoint"]
                or config["Cmd"] != pinned["Config"]["Cmd"]
                or actual_env != expected_env):
            raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise InstallError("MCP Host container does not match the pinned isolation contract") from exc


def fence(root, containers):
    gateway = containers.get("mcp")
    if gateway and gateway["State"]["Running"]:
        docker("exec", gateway["Id"], "python", "-m", "gateway.host_cli", "physical-fence")


def stop_for_reconcile(root, *, explicit=False):
    containers = owned(root)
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
            docker("stop", "--time", "15", row["Id"])
        row = inspect("container", row["Id"])
        if row["State"]["Running"]:
            raise InstallError("Could not confirm MCP Host stop")
    observe(root, "stopped" if not desired_running(root) else "unavailable")


def reconcile(root, compose_run):
    """Caller owns lifecycle_lock; Core and Manager are already running."""
    if not desired_running(root):
        stop_for_reconcile(root)
        return observe(root, "stopped")
    observe(root, "transitioning")
    containers = owned(root)
    row = containers.get(HOST_SERVICE)
    if row and row["State"]["Running"]:
        stop_for_reconcile(root)
    started_id = None
    try:
        pinned = image()
        verify_local_daemon()
        host_directory(root)
        ensure_network(root, containers)
        # Apply enforcement before any Host execution. Network joins themselves
        # run no Host code. Only trusted, owned Core/Manager containers join.
        firewall.apply()
        attach_peers(containers)
        compose_run("up", "--no-start", "--no-deps", "--no-build", "--pull", "never", HOST_SERVICE)
        containers = owned(root)
        row = containers[HOST_SERVICE]
        verify_container(row, pinned, root, running=False)
        verify_network(root, inspect("network", NETWORK), {r["Id"] for r in containers.values()})
        verify_peer_addresses(containers)
        fence(root, containers)
        firewall.verify()
        started_id = row["Id"]
        docker("start", started_id)
        verify_container(inspect("container", started_id), pinned, root, running=True)
        verify_peer_addresses(owned(root))
        firewall.verify()
        # Do not let the worker resume until the management plane is reachable
        # and the boot hold has prevented any automatic application launch.
        deadline = time.monotonic() + 15
        while True:
            result = docker("exec", containers["mcp"]["Id"], "python", "-m", "gateway.host_cli",
                            "physical-ready", check=False)
            if result.returncode == 0:
                break
            if time.monotonic() >= deadline:
                raise InstallError("Managed Host did not reach passive startup")
            time.sleep(.5)
        return observe(root, "running", boot_id=uuid.uuid4().hex)
    except BaseException:
        if started_id is not None:
            docker("stop", "--time", "15", started_id)
        observe(root, "unavailable")
        raise


def status(root):
    containers = owned(root)
    row = containers.get(HOST_SERVICE)
    if row and row["State"]["Running"]:
        try:
            if not desired_running(root):
                raise InstallError("Host is running against local stop intent")
            verify_local_daemon()
            verify_container(row, image(), root, running=True)
            verify_peer_addresses(containers)
            verify_network(root, inspect("network", NETWORK), {r["Id"] for r in containers.values()})
            firewall.verify()
        except (InstallError, OSError, ValueError):
            stop_for_reconcile(root)
            raise InstallError("MCP Host stopped: isolation verification failed") from None
        return {"desired_running": desired_running(root), "observed": "running",
                "container_id": row["Id"], "firewall": "verified"}
    value = observe(root, "unavailable" if desired_running(root) else "stopped")
    # Fence a retained catalog even if the physical container already crashed.
    try:
        fence(root, containers)
    except InstallError:
        pass  # Worker observes unavailable and fences on its own.
    return {**value, "container_id": row["Id"] if row else None}
