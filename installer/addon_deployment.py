"""Host-only native add-on deployment. One path for install/update/redeploy."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

from installer import addon_contract as contract
from switchboard_shared import deployment as shared
from installer import install_cli as core
from gateway.addon_icon import icon_data_uri


class AddonError(Exception):
    pass


NETWORK = core.PROJECT + "_default"
CORE_URL = "http://mcp:8767/mcp"


def run(*args, cwd=None, env=None, input_text=None, timeout=60, stream=False) -> str:
    """Capture private commands; explicitly stream package installer diagnostics."""
    try:
        result = subprocess.run([str(x) for x in args], cwd=cwd, env=env,
                                input=input_text, text=True, capture_output=not stream,
                                timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise AddonError(f"Cannot execute {Path(args[0]).name} ({type(exc).__name__})") from None
    if result.returncode:
        raise AddonError(f"{Path(args[0]).name} failed (exit {result.returncode})")
    return result.stdout.strip() if not stream else ""


def manager(code: str, payload=None, *, timeout=60) -> str:
    return run(*core.compose("exec", "-T", "infrastructure_admin", "python", "-B", "-c", code),
               input_text=json.dumps(payload), timeout=timeout)


def deployment_context() -> tuple[str, str]:
    core.state_settings()
    uid, gid = core.operator_identity()
    owned = core.verify_selected_project()
    for service in ("mcp", "infrastructure_admin"):
        row = owned.get(service)
        if (row is None or not row["State"]["Running"]
                or NETWORK not in row["NetworkSettings"]["Networks"]):
            raise AddonError("Start Core and Manager first")
    return uid, gid


@contextmanager
def lifecycle_lock(*, create=False):
    root = core.deployment.state_root(core.ROOT, core.STATE)
    if not root.is_dir():
        raise AddonError("Install Core and Manager first")
    directory = root / "addons"
    if not directory.exists() and not directory.is_symlink() and not create:
        raise AddonError("No installed add-ons")
    contract.private_directory(directory, create=create)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def checkout(repository: str, ref: str | None, target: Path,
             *, commit: str | None = None) -> tuple[str, str]:
    repository = contract.repository_url(repository)
    if ref is not None:
        contract.selected_ref(ref)
    if commit is not None:
        contract.selected_commit(commit)
    args = ["git", "clone", "--no-checkout", "--depth", "1"]
    if ref is not None and commit is None:
        args += ["--branch", ref]
    run(*args, "--", repository, target, timeout=300)
    if ref is None:
        ref = run("git", "-C", target, "symbolic-ref", "--short", "HEAD")
    contract.selected_ref(ref)
    current = run("git", "-C", target, "rev-parse", "HEAD")
    if commit is not None and current != commit:
        run("git", "-C", target, "fetch", "--depth", "1", "origin", commit, timeout=300)
    chosen = contract.selected_commit(commit or current)
    run("git", "-C", target, "checkout", "--detach", chosen)
    if run("git", "-C", target, "rev-parse", "HEAD") != chosen:
        raise AddonError("Fetched revision differs from selected commit")
    if (target / ".gitmodules").is_file():
        run("git", "-C", target, "submodule", "update", "--init", "--recursive", timeout=300)
    return ref, chosen


def inspect(*filters: str) -> list[dict]:
    try:
        return shared.inspect_containers(*filters, run=run)
    except shared.DeploymentError as exc:
        raise AddonError(str(exc)) from exc


def owned(name: str, state: Path, rows=None) -> list[dict]:
    if rows is None:
        rows = inspect("--filter", "label=com.docker.compose.project=" + name)
    try:
        return shared.owned_project(rows, name, state)
    except shared.DeploymentError as exc:
        raise AddonError(str(exc)) from exc


def stop_rows(rows: list[dict]) -> None:
    running = [r["Id"] for r in rows if r["State"]["Running"]]
    if running:
        run("docker", "stop", *running, timeout=180)


def remove_rows(rows: list[dict]) -> None:
    stop_rows(rows)
    if rows:
        run("docker", "rm", *(r["Id"] for r in rows), timeout=120)


def owned_networks(name: str, state: Path) -> list[str]:
    """Only non-shared Compose networks carrying both ownership labels."""
    ids = run("docker", "network", "ls", "-q", "--no-trunc", "--filter",
              "label=com.docker.compose.project=" + name).split()
    if not ids:
        return []
    rows = json.loads(run("docker", "network", "inspect", *ids))
    if {r["Id"] for r in rows} != set(ids):
        raise AddonError("Unexpected Docker network inventory")
    for row in rows:
        labels = row.get("Labels") or {}
        if (row["Name"] == NETWORK or labels.get("com.docker.compose.project") != name
                or labels.get(contract.OWNERSHIP_LABEL) != str(state)):
            raise AddonError("Foreign network in add-on project")
    return ids


def remove_networks(name: str, state: Path) -> None:
    networks = owned_networks(name, state)
    if networks:
        run("docker", "network", "rm", *networks)


def check_namespace(name: str, state: Path) -> list[dict]:
    try:
        return shared.check_namespace(inspect(), name, state, NETWORK)
    except shared.DeploymentError as exc:
        raise AddonError(str(exc)) from exc


def completed_setup(row: dict) -> bool:
    """A successful one-shot bootstrap is not a stopped workload."""
    return (row["State"].get("Status") == "exited"
            and row["State"].get("ExitCode") == 0
            and row["HostConfig"].get("RestartPolicy", {}).get("Name") == "no")


def container_ready(row: dict) -> bool:
    return completed_setup(row) or (
        row["State"]["Running"] and
        row["State"].get("Health", {}).get("Status", "healthy") == "healthy")


def check_runtime(name: str, state: Path, *, core_required: bool) -> None:
    """Independent post-check; the trusted package validates before startup."""
    rows = inspect()
    project = owned(name, state, rows)
    if not project:
        raise AddonError("Add-on installer did not create an owned project")
    ids = {row["Id"] for row in project}
    other_aliases = set().union(*(contract.shared_aliases(row, NETWORK)
                                  for row in rows if row["Id"] not in ids))
    aliases = set()
    endpoints = 0
    for row in project:
        cfg = row["Config"]
        host = row["HostConfig"]
        if not container_ready(row):
            raise AddonError("Add-on container is not ready")
        if (host.get("Privileged") or host.get("Devices") or host.get("DeviceRequests")
                or host.get("CapAdd") or host.get("PortBindings")
                or host.get("NetworkMode") == "host"
                or str(host.get("NetworkMode", "")).startswith("container:")
                or host.get("PidMode") == "host" or host.get("IpcMode") == "host"
                or not re.fullmatch(r"[1-9][0-9]*:[1-9][0-9]*", cfg.get("User", ""))
                or not host.get("ReadonlyRootfs")
                or "ALL" not in (host.get("CapDrop") or [])
                or not any(x.startswith("no-new-privileges") for x in host.get("SecurityOpt") or [])):
            raise AddonError("Add-on container violates integrated isolation")
        for mount in row.get("Mounts") or []:
            if mount.get("Type") == "tmpfs":
                continue
            path = Path(mount.get("Source") or "")
            if (mount.get("Type") != "bind" or not path.is_absolute()
                    or path.resolve() != path or state not in path.parents
                    or path == state / "secrets"):
                raise AddonError("Add-on container mounts data outside its permitted state")
            if state / "secrets" in path.parents and mount.get("RW"):
                raise AddonError("Integration credentials must be mounted read-only")
            if path == state / "secrets" / "coretoken" and not core_required:
                raise AddonError("Undeclared Core credential mount")
        visible = contract.shared_aliases(row, NETWORK)
        if visible & (aliases | other_aliases):
            raise AddonError("Colliding Docker aliases in shared network")
        if name in visible:
            if not row["State"]["Running"]:
                raise AddonError("Integration endpoint is not running")
            endpoints += 1
        aliases |= visible
    if endpoints != 1:
        raise AddonError("Add-on requires one shared-network integration endpoint")


def check_registration(name: str) -> bool:
    result = manager("import json,sys;from gateway.registry import Registry;"
                     "print(json.dumps(Registry().check_native_addon(json.load(sys.stdin))))", name)
    if result not in {"true", "false"}:
        raise AddonError("Invalid native registration preflight response")
    return result == "true"


def read_core_credential() -> str:
    """Read the selected deployment\'s unattended credential without logging it."""
    core.verify_selected_project()
    token = manager("from gateway.registry import read_private_profile_token;"
                    "print(read_private_profile_token('unattended',require_enabled=True))")
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        raise AddonError("Private unattended profile credential unavailable")
    return token


def provision_core_credential(state: Path) -> None:
    token = read_core_credential()
    directory = contract.private_directory(state / "secrets", create=True)
    path = directory / "coretoken"
    if not path.exists() and not path.is_symlink():
        core.atomic_private_file(path, token + "\n")
    if not secrets.compare_digest(contract.read_token(state, "coretoken"), token):
        raise AddonError("Core credential differs from retained state; reconcile explicitly")


def integration(name: str, selection: dict, data: dict, source: Path, state: Path) -> dict:
    panel = None
    if "ui_port" in data:
        panel = {
            "title": selection.get("ui_title", data["name"]),
            "url": f"http://{name}:{data['ui_port']}{data['ui_path']}",
            "token": contract.read_token(state, "admintoken") if data["ui_auth"] == "bearer" else None,
        }
    return {
        "instance": name, "addon_id": data["id"], "name": data["name"],
        "url": f"http://{name}:{data['mcp_port']}{data['mcp_path']}",
        "auth_type": data["mcp_auth"],
        "token": contract.read_token(state, "mcptoken") if data["mcp_auth"] == "bearer" else None,
        "icon": icon_data_uri(source, data.get("icon")),
        "panel": panel,
    }


def probe(payload: dict) -> None:
    """Probe live MCP and UI independently of the Registry's enabled setting."""
    code = """
import asyncio,json,sys
import httpx
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
p=json.load(sys.stdin)
async def main():
    headers={"Authorization":"Bearer "+p["token"]} if p["token"] else {}
    async with Client(StreamableHttpTransport(p["url"],headers=headers),timeout=15) as client:
        await client.list_tools()
    if p["panel"]:
        ui=p["panel"]
        headers={"Authorization":"Bearer "+ui["token"]} if ui["token"] else {}
        async with httpx.AsyncClient(timeout=10,follow_redirects=False) as client:
            response=await client.get(ui["url"].rstrip("/")+"/",headers=headers)
            response.raise_for_status()
asyncio.run(main())
"""
    # Avoid exposing tokens or upstream response bodies in child diagnostics.
    for attempt in range(3):
        try:
            manager(code, payload, timeout=45)
            return
        except AddonError:
            if attempt == 2:
                raise AddonError("Native add-on MCP/UI readiness probe failed") from None
            time.sleep(2)


def register(payload: dict) -> None:
    manager("import json,sys;from gateway.registry import Registry;"
            "Registry().register_native_addon(**json.load(sys.stdin))", payload)


def script_environment(values: dict) -> dict:
    # Preserve ordinary execution and Docker connection settings, not shell
    # Compose overrides, unrelated integration tokens or application secrets.
    allowed = {"PATH", "HOME", "USER", "LOGNAME", "LANG", "TMPDIR",
               "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR", "DOCKER_HOST",
               "DOCKER_CONTEXT", "DOCKER_CONFIG", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH"}
    return {key: value for key, value in os.environ.items()
            if key in allowed or key.startswith("LC_")} | values


def deploy(*, name=None, repository=None, ref=None, exact=False, ui_title=None,
           dry_run=False) -> None:
    """Deploy the selected revision. No previous manifest or checkout required."""
    fresh = repository is not None
    if exact and ref is not None:
        raise AddonError("Cannot override ref for an exact redeploy; use update")
    uid, gid = deployment_context()
    if not fresh:
        name = contract.instance_name(name)
        instance = contract.instance_directory(core.STATE, name)
        selection = contract.load_selection(instance)
        repository = selection["repository"]
        if ref is None:
            ref = selection["ref"]
        state = contract.state_directory(instance)
    else:
        selection = {}
    with tempfile.TemporaryDirectory(prefix="switchboard-addon-") as directory:
        source = Path(directory) / "source"
        ref, chosen = checkout(repository, ref, source,
                               commit=selection["commit"] if exact else None)
        data = contract.read_manifest(source)
        name = contract.instance_name(name or data["id"])
        for entry in ("install_addon.sh", "install_standalone.sh"):
            script = source / entry
            if script.is_symlink() or not script.is_file() or not os.access(script, os.X_OK):
                raise AddonError(f"Missing or non-executable {entry}")
        if fresh:
            instance = core.STATE / "addons" / name
            if instance.exists() or instance.is_symlink():
                raise AddonError("Instance already exists; use update/redeploy or another name")
            state = instance / "state"
        old = check_namespace(name, state)
        registered = check_registration(name)
        networks = owned_networks(name, state)
        if fresh and (old or registered or networks):
            raise AddonError("Existing resources cannot be adopted by a fresh install")
        selection = dict(selection, repository=repository, ref=ref, commit=chosen)
        if ui_title is not None:
            selection["ui_title"] = ui_title
        selection = contract.validate_selection(selection)
        if dry_run:
            print(f"{name}: selected {chosen[:12]} ({ref}; dry run; no deployment changes)")
            return
        if fresh:
            instance = contract.instance_directory(core.STATE, name, create=True)
            state = contract.state_directory(instance, create=True)
        contract.save_selection(instance, selection)
        try:
            remove_rows(old)
            remove_networks(name, state)
            if data["requires_core_mcp"]:
                provision_core_credential(state)
            env = contract.deployment_environment(
                name, state, NETWORK, uid, gid,
                core_url=CORE_URL if data["requires_core_mcp"] else None)
            run(source / "install_addon.sh", cwd=source, env=script_environment(env), timeout=1800, stream=True)
            check_runtime(name, state, core_required=data["requires_core_mcp"])
            payload = integration(name, selection, data, source, state)
            probe(payload)
            register(payload)
        except Exception:
            # No rollback/downgrade. Leave the exact selected SHA and data.
            # Only positively owned containers may be stopped.
            try:
                stop_rows(owned(name, state))
            except (AddonError, OSError, ValueError):
                print("WARNING: could not safely stop failed deployment; inspect owned project",
                      file=sys.stderr)
            raise
        print(f"{name}: deployed {chosen[:12]} and verified integration")


def installed() -> list[str]:
    directory = core.STATE / "addons"
    if not directory.exists() and not directory.is_symlink():
        return []
    contract.private_directory(directory)
    result = []
    for item in sorted(directory.iterdir()):
        if item.name.startswith("."):
            continue
        # An unselected retained directory is not an installed add-on.
        if (item / "installation.json").exists() or (item / "installation.json").is_symlink():
            name = contract.instance_name(item.name)
            contract.load_selection(contract.instance_directory(core.STATE, name))
            result.append(name)
    return result


def wait_running(name: str, state: Path) -> None:
    deadline = time.monotonic() + 120
    while True:
        rows = owned(name, state)
        if rows and any(row["State"]["Running"] for row in rows) and all(container_ready(row) for row in rows):
            return
        if time.monotonic() >= deadline:
            raise AddonError("Owned project did not become ready; inspect logs or redeploy")
        time.sleep(1)


def operate(name: str, action: str) -> None:
    instance = contract.instance_directory(core.STATE, name)
    contract.load_selection(instance)
    state = contract.state_directory(instance)
    rows = owned(name, state)
    if not rows:
        raise AddonError("No owned containers; redeploy the selected revision")
    if action == "logs":
        for row in rows:
            # Explicit operator log request, unlike normal installer diagnostics.
            result = subprocess.run(["docker", "logs", "--tail", "100", row["Id"]], check=False)
            if result.returncode:
                raise AddonError("Cannot read owned container logs")
        return
    if action in {"stop", "restart"}:
        stop_rows(rows)
    if action in {"start", "restart"}:
        check_namespace(name, state)
        workloads = [row["Id"] for row in rows if not completed_setup(row)]
        if not workloads:
            raise AddonError("No workload containers; redeploy the selected revision")
        run("docker", "start", *workloads, timeout=120)
        wait_running(name, state)


def uninstall(name: str, *, yes=False, purge_data=False, confirm_purge=None, dry_run=False) -> None:
    instance = contract.instance_directory(core.STATE, name)
    contract.load_selection(instance)
    state = contract.state_directory(instance)
    rows = owned(name, state)
    owned_networks(name, state)
    check_registration(name)
    if confirm_purge and not purge_data:
        raise AddonError("--confirm-purge requires --purge-data")
    if purge_data and confirm_purge != name:
        raise AddonError("Permanent deletion requires --confirm-purge NAME")
    if dry_run:
        print(f"Would uninstall {name}, {len(rows)} owned containers; "
              + ("purge data" if purge_data else "archive data"))
        return
    if not yes and input(f"Uninstall {name}? [y/N]: ").strip().lower() not in {"y", "yes"}:
        raise AddonError("Uninstall cancelled")
    # Recheck association and ownership before mutating; atomic Registry retirement.
    rows = owned(name, state)
    manager("import json,sys;from gateway.registry import Registry;"
            "Registry().remove_native_addon(json.load(sys.stdin))", name)
    remove_rows(rows)
    remove_networks(name, state)
    if owned(name, state) or owned_networks(name, state) or check_registration(name):
        raise AddonError("Resources remain; inventory and data retained")
    if purge_data:
        shutil.rmtree(instance)
    else:
        archives = contract.private_directory(core.STATE / "addons" / ".archives", create=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        destination = archives / f"{name}-{stamp}-{uuid4().hex[:8]}"
        instance.rename(destination)
        print(f"Data retained at {destination}")
    print(f"Uninstalled {name}")


def compose_addons(selections=(), *, retained=False, state_root=None) -> None:
    """Core has already been deployed by the caller. No dependency graph."""
    if state_root is not None:
        core.select_state_root(str(state_root))
    with lifecycle_lock(create=True):
        failures = []
        operations = [{"name": name, "exact": True} for name in installed()] if retained else [
            {"repository": repository, "ref": ref, **({"name": name[0]} if name else {})}
            for repository, ref, *name in selections]
        for operation in operations:
            try:
                deploy(**operation)
            except (AddonError, core.InstallError, OSError, ValueError, KeyError) as exc:
                name = operation.get("name") or operation.get("repository")
                failures.append(name)
                print(f"ERROR: {name}: {type(exc).__name__}: {exc}", file=sys.stderr)
        if failures:
            raise AddonError(f"{len(failures)} add-on deployment(s) failed")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Native Switchboard add-on lifecycle")
    parser.add_argument("--state-root", help="Persistent deployment root")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("list")
    install = sub.add_parser("install")
    install.add_argument("repository")
    install.add_argument("--ref")
    install.add_argument("--name")
    install.add_argument("--ui-title")
    for action in ("update", "redeploy"):
        p = sub.add_parser(action)
        p.add_argument("name")
        p.add_argument("--dry-run", action="store_true")
        if action == "update":
            p.add_argument("--ref", help="Switch to this Git branch or tag")
    for action in ("start", "stop", "restart", "logs"):
        sub.add_parser(action).add_argument("name")
    remove = sub.add_parser("uninstall")
    remove.add_argument("name")
    remove.add_argument("--yes", action="store_true")
    remove.add_argument("--purge-data", action="store_true")
    remove.add_argument("--confirm-purge")
    remove.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        core.select_state_root(args.state_root)
        if args.action == "list":
            for name in installed():
                selection = contract.load_selection(contract.instance_directory(core.STATE, name))
                print(f"{name:30} {selection['commit'][:12]} {selection['repository']} ({selection['ref']})")
            return 0
        with lifecycle_lock(create=args.action == "install"):
            if args.action == "install":
                deploy(name=args.name, repository=args.repository, ref=args.ref, ui_title=args.ui_title)
            elif args.action in {"update", "redeploy"}:
                deploy(name=args.name, ref=getattr(args, "ref", None),
                       exact=args.action == "redeploy", dry_run=args.dry_run)
            elif args.action == "uninstall":
                uninstall(args.name, yes=args.yes, purge_data=args.purge_data,
                          confirm_purge=args.confirm_purge, dry_run=args.dry_run)
            else:
                operate(args.name, args.action)
    except (AddonError, core.InstallError, contract.ContractError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, EOFError):
        print("ERROR: invalid or unavailable deployment state", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
