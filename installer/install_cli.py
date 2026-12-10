"""Safe first-run and routine deployment operations for Switchboard."""
from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import subprocess
import sys
import time
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

from installer import deployment_config as deployment
from installer.deployment_config import InstallError, env_file, PROJECT, operator_identity
from gateway.master_key import resolve_key, MasterKeyError


ROOT = Path(__file__).resolve().parents[1]
USER_ENV = ROOT / ".env"
STATE = ROOT.parent / "switchboard-state"
SECRETS_ENV = STATE / "core" / "secrets.env"
REQUIRED_SECRETS = (
    "ADMIN_PIN_PEPPER", "ADMIN_SESSION_SECRET",
)


def select_state_root(selected: str | None) -> None:
    """Select the same Core state for every host CLI in this process."""
    global STATE, SECRETS_ENV
    STATE = deployment.state_root(ROOT, selected)
    SECRETS_ENV = STATE / "core" / "secrets.env"


def verify_selected_project() -> dict[str, dict]:
    root = deployment.state_root(ROOT, STATE)
    return deployment.verify_project(deployment.core_directory(root))


def atomic_private_file(path: Path, content: str) -> bool:
    """Create a complete private file atomically, without replacing existing state."""
    if path.exists() or path.is_symlink():
        deployment.private_file(path)
        return False
    fd, temporary = tempfile.mkstemp(prefix=".initialize-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temporary, path, follow_symlinks=False)
        except FileExistsError:
            deployment.private_file(path)
            return False
        return True
    finally:
        os.unlink(temporary)


def new_secrets() -> str:
    values = {
        "ADMIN_PIN_PEPPER": secrets.token_urlsafe(48),
        "ADMIN_SESSION_SECRET": secrets.token_urlsafe(48),
    }
    return "# Generated once by ./switchboard init. Never commit or regenerate.\n" + "".join(
        f"{name}={value}\n" for name, value in values.items()
    )


def provision_databases(pin: str | None = None) -> None:
    run("build", "infrastructure_admin")
    run("run", "--rm", "--no-deps", "-T", "infrastructure_admin",
        "python", "-m", "infrastructure_admin.provision", "initialize", input_text=pin or "")


def initialize(*, allow_legacy=False) -> bool:
    """Provision a new root; return False for structurally valid retained state."""
    root = deployment.state_root(ROOT, STATE)
    containers_exist = verify_selected_project()
    data = deployment.core_directory(root)
    fresh = (not root.exists() or not any(root.iterdir())
             or (data.is_dir() and not any(data.iterdir())
                 and set(root.iterdir()) == {data}))
    if fresh and containers_exist:
        raise InstallError("Existing project has missing or empty persistent state; refusing initialization")
    if not fresh:
        state_settings(allow_legacy=allow_legacy)
        return False
    overrides, pin = deployment.read_bootstrap(USER_ENV)
    root.mkdir(mode=0o700, exist_ok=True)
    data.mkdir(mode=0o700, exist_ok=True)
    if overrides:
        atomic_private_file(data / "deployment.env",
                            "".join(f"{key}={value}\n" for key, value in overrides.items()))
    key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii")
    if not atomic_private_file(data / "gateway-master.key", key + "\n"):
        raise InstallError("State changed during initialization")
    if not atomic_private_file(SECRETS_ENV, new_secrets()):
        raise InstallError("State changed during initialization")
    provision_databases(pin)
    if not atomic_private_file(data / ".initialized", "1\n"):
        raise InstallError("State changed during initialization")
    print("Initialization OK")
    return True


def state_settings(*, allow_legacy=False) -> dict[str, str]:
    """Validate host-owned files and resolve deployment settings."""
    root = deployment.state_root(ROOT, STATE)
    data = deployment.core_directory(root)
    if not data.is_dir():
        if root.exists() and any(root.iterdir()):
            raise InstallError("Missing Core state in retained deployment; explicit migration required")
        raise InstallError("Run ./switchboard init first")
    deployment.private_file(SECRETS_ENV)
    try:
        resolve_key(data / "gateway-master.key")
    except MasterKeyError as exc:
        raise InstallError(str(exc)) from None
    stored = env_file(SECRETS_ENV)
    if set(stored) != set(REQUIRED_SECRETS) or any(
            len(stored.get(key, "")) < 32 or stored[key].startswith("CHANGE_ME") for key in REQUIRED_SECRETS):
        raise InstallError("Incomplete secrets.env; refusing to regenerate existing secrets")
    marker = data / ".initialized"
    deployment.private_file(marker)
    if marker.read_text(encoding="ascii") != "1\n":
        raise InstallError("Invalid initialization marker")
    for filename in ("gateway.sqlite3", "admin.sqlite3"):
        deployment.private_file(data / filename)
    for filename in ("activity.sqlite3", "host-operations.sqlite3"):
        path = data / filename
        if not allow_legacy or path.exists() or path.is_symlink():
            deployment.private_file(path)
    return deployment.effective_settings(deployment.read_overrides(data))


def initialized() -> dict[str, str]:
    verify_selected_project()
    return state_settings()


def compose(*args: str) -> list[str]:
    data = deployment.core_directory(deployment.state_root(ROOT, STATE))
    return deployment.compose_command(
        ROOT, data, deployment.read_overrides(data), *args
    )


def run(*args: str, input_text: str | None = None, capture=False):
    try:
        result = subprocess.run(compose(*args), cwd=ROOT, check=False, input=input_text, text=True,
                                **({"stdout": subprocess.PIPE} if capture else {}))
    except FileNotFoundError as exc:
        raise InstallError("Docker Compose v2 is required") from exc
    if result.returncode:
        raise InstallError(f"Docker Compose failed (exit {result.returncode})")
    return result.stdout.strip() if capture else None


def set_pin() -> None:
    initialized()
    run("build", "infrastructure_admin")
    # Interactive getpass happens in the transient Manager image.
    run("run", "--rm", "--no-deps", "infrastructure_admin", "python", "-m",
        "infrastructure_admin.auth")
    print("Manager PIN configured")


def validate_databases() -> None:
    run("run", "--rm", "--no-deps", "-T", "infrastructure_admin",
        "python", "-m", "infrastructure_admin.provision", "validate")


def restart_core() -> None:
    initialized()
    validate_databases()
    run("restart", "mcp")
    doctor()


def up() -> None:
    verify_selected_project()
    state_settings(allow_legacy=True)
    run("build", "mcp", "infrastructure_admin")
    action = ("run", "--rm", "--no-deps", "-T", "infrastructure_admin",
              "python", "-m", "infrastructure_admin.provision")
    state = run(*action, "check-upgrade", capture=True)
    if state == "legacy":
        # Stop only old writers; compose stop waits for them to exit.
        run("stop", "mcp", "infrastructure_admin")
        run(*action, "upgrade")
        state_settings()
        validate_databases()
    elif state != "current":
        raise InstallError("Unexpected retained-state validation result")
    state_settings()
    start_services()


def start_services() -> None:
    from installer import host_deployment
    with host_deployment.lifecycle_lock(STATE):
        host_deployment.stop_for_reconcile(STATE)
        run("up", "-d", "--no-build", "mcp", "infrastructure_admin")
        print("Started Core and Manager")
        try:
            host_deployment.reconcile(STATE, run)
        except (InstallError, OSError, ValueError, subprocess.SubprocessError) as exc:
            print(f"WARNING: MCP Host unavailable (fail closed): {exc}", file=sys.stderr)


class IngressPolicyDenied(InstallError):
    pass


def http_check(url: str, *, expected: int = 200, attempts: int = 12) -> dict:
    # Docker's "running" state does not mean the OAuth ASGI application is ready.
    # Retry startup races, but never hide the final failure behind a PASS result.
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(url, timeout=5) as response:
                if response.status != expected:
                    raise InstallError(f"Unexpected HTTP {response.status} at {url}")
                return json.loads(response.read(20000))
        except (OSError, ValueError, urllib.error.HTTPError) as exc:
            if (isinstance(exc, urllib.error.HTTPError) and exc.code == 403
                    and exc.headers.get("X-Switchboard-Ingress-Policy") == "denied"):
                raise IngressPolicyDenied("Local probe denied by Core ingress policy") from exc
            if attempt + 1 == attempts:
                raise InstallError(
                    f"Cannot verify local endpoint {url}: {type(exc).__name__}"
                ) from exc
            time.sleep(1.5)
    raise AssertionError("Unreachable")


def doctor() -> None:
    config = state_settings()
    deployment.verify_project(deployment.core_directory(STATE), settings=config)
    port = config["MCP_PORT"]
    manager = config["MANAGER_PORT"]
    bind = config["BIND_ADDRESS"]
    # The host may deliberately publish Core only on a private Tailnet IP.
    # Probe that configured listener rather than assuming loopback.
    # A wildcard listener is reachable through loopback.
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(bind, bind)
    if ":" in host:
        host = f"[{host}]"
    try:
        health = http_check(f"http://{host}:{port}/healthz")
    except IngressPolicyDenied:
        print("INFO: Core listener responded; local probe denied by ingress policy. Verify externally.")
    else:
        if health.get("ready") is not True or type(health.get("oauth_configured")) is not bool:
            raise InstallError("Core health response is invalid")
        print("PASS: Core ready; OAuth " + ("configured at startup" if health["oauth_configured"]
                                            else "intentionally unconfigured"))
    manager_bind = config["MANAGER_BIND_ADDRESS"]
    manager_host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(manager_bind, manager_bind)
    if ":" in manager_host:
        manager_host = f"[{manager_host}]"
    session = http_check(f"http://{manager_host}:{manager}/admin/api/session")
    if type(session.get("authenticated")) is not bool or type(session.get("pin_required")) is not bool:
        raise InstallError("Manager session endpoint returned unexpected payload")
    run("exec", "-T", "infrastructure_admin", "python", "-m",
        "infrastructure_admin.provision", "validate")
    print("PASS: Persistent state integrity and effective Docker bindings")
    print("PASS: Manager session; PIN " + ("required" if session["pin_required"] else "intentionally disabled"))
    from installer import host_deployment
    try:
        with host_deployment.lifecycle_lock(STATE):
            host = host_deployment.status(STATE)
        print("MCP Host: " + host["observed"])
    except (InstallError, OSError, ValueError) as exc:
        print(f"WARNING: MCP Host unavailable (fail closed): {exc}", file=sys.stderr)
    print("NOTE: HTTPS reverse proxy, public OAuth login and external MCP access require end-to-end verification")


def install() -> None:
    """Single noninteractive entry point: provision, start and check."""
    if initialize(allow_legacy=True):
        # The new databases and Manager image were already provisioned and validated.
        run("build", "mcp")
        start_services()
    else:
        up()
    doctor()
    print("Switchboard Core + Manager installed successfully")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Switchboard installation commands")
    parser.add_argument("--state-root", help="Persistent deployment root (default: sibling switchboard-state)")
    choices = parser.add_subparsers(dest="action", required=True)
    install_cmd = choices.add_parser("install", help="Noninteractive provisioning, start and checks")
    composition = install_cmd.add_mutually_exclusive_group()
    composition.add_argument("--addon", nargs="+", action="append", metavar="ARG",
                             help="Deploy REPOSITORY REF [NAME] after Core (repeatable)")
    composition.add_argument("--retained-addons", action="store_true",
                             help="Redeploy selected add-ons from persistent inventory")
    choices.add_parser("init", help="Provision new state or validate retained state without starting services")
    admin = choices.add_parser("admin", help="Manager security administration")
    admin.add_argument("command", choices=["set-pin"])
    choices.add_parser("up", help="Reconcile Core, Manager and physical Host intent")
    choices.add_parser("doctor", help="Check deployment readiness")
    choices.add_parser("restart-core", help="Apply saved OAuth configuration by restarting Core")
    args = parser.parse_args(argv)
    if args.action == "install" and args.addon:
        if any(len(selection) not in (2, 3) for selection in args.addon):
            parser.error("--addon requires REPOSITORY REF [NAME]")
    try:
        select_state_root(args.state_root)
        if args.action == "install":
            install()
            if args.addon or args.retained_addons:
                from installer.addon_deployment import compose_addons, AddonError
                try:
                    compose_addons(args.addon or (), retained=args.retained_addons, state_root=STATE)
                except AddonError as exc:
                    raise InstallError(str(exc)) from None
        elif args.action == "init":
            if not initialize():
                run("build", "infrastructure_admin")
                validate_databases()
                print("Retained state validation OK")
        elif args.action == "admin":
            set_pin()
        elif args.action == "up":
            up()
        elif args.action == "doctor":
            doctor()
        elif args.action == "restart-core":
            restart_core()
    except InstallError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError):
        print("ERROR: invalid or unavailable installation state", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
