"""Local Docker image, container and dedicated network contract.

No desired-state writes and no physical lifecycle orchestration. Inspection
and attachment are used only by the trusted local Installer and tests.
"""
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import tempfile

from . import deployment_config as deployment
from .host_command import command
from .host_contract import (HOST_SERVICE, HOST_IMAGE, HOST_REVISION, NETWORK, BRIDGE,
                            SUBNET, GATEWAY, HOST_IP, PEERS, DNS, OWNER_LABEL)

InstallError = deployment.InstallError


def docker(*args, check=True):
    return command("docker", *args, check=check)


def inspect(kind, name, *, missing=False):
    result = docker(kind, "inspect", name, check=False)
    if result.returncode:
        # Docker daemon errors are not evidence of absence.
        if missing:
            error = result.stderr.strip().lower()
            # Newer Docker reports "network NAME not found" rather than
            # "No such network: NAME". Match only this resource's absence.
            absent = (f"no such {kind}: {name}".lower(),
                      f"{kind} {name} not found".lower())
            if any(error == message or error == "error response from daemon: " + message
                   or error == "error: " + message for message in absent):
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


def local_routes():
    """Read-only check for conflicts with the dedicated bridge subnet."""
    try:
        rows = json.loads(command("ip", "-j", "-4", "route", "show", "table", "all").stdout)
        return tuple(sorted({str(ipaddress.IPv4Network(r["dst"], strict=False))
                             for r in rows if r.get("dst") not in (None, "default", "0.0.0.0/0")}))
    except (ValueError, KeyError, TypeError) as exc:
        raise InstallError("Cannot verify IPv4 host routes") from exc


def ensure_network(root, containers):
    value = inspect("network", NETWORK, missing=True)
    ids = {row["Id"] for row in containers.values()}
    if value is None:
        subnet = ipaddress.IPv4Network(SUBNET)
        if any(subnet.overlaps(ipaddress.IPv4Network(route)) for route in local_routes()):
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


