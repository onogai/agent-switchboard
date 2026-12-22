#!/usr/bin/env python3
"""Host-side stdio MCP installer for the existing FastMCP Switchboard Gateway.

This CLI runs only when invoked. It never gives Gateway or Admin Docker privileges.
"""
import argparse
import json
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse
import hashlib
import os

from installer import install_cli as core

ROOT = Path(__file__).resolve().parents[1]
# Production adapters should live outside an expendable Git checkout.
# Preserve the historic default for installations that did not opt in.
_install_dir = os.environ.get("SWITCHBOARD_MCP_INSTALLS_DIR")
INSTALLS = (Path(_install_dir).expanduser() if _install_dir else ROOT / ".managed-mcps")
if _install_dir and not INSTALLS.is_absolute():
    raise ValueError("SWITCHBOARD_MCP_INSTALLS_DIR must be an absolute path")
UV_IMAGE = "ghcr.io/astral-sh/uv:python3.12-trixie-slim"


def run(*args, cwd=None, capture=False, quiet=False):
    cmd = [str(x) for x in args]
    if not quiet:
        print("$ " + shlex.join(cmd), flush=True)
    proc = subprocess.run(cmd, cwd=cwd, text=True, capture_output=capture, check=False)
    if proc.returncode:
        if capture:
            print((proc.stderr or proc.stdout).strip(), file=sys.stderr)
        raise RuntimeError(f"Command failed ({proc.returncode}): {shlex.join(cmd)}")
    return proc.stdout.strip() if capture else ""


def check_name(name):
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,47}", name) or name.endswith("-"):
        raise ValueError("MCP name must be 1-48 lowercase letters/digits/hyphens, starting with a letter")
    return name


def parse_repo(url):
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Use a credential-free HTTPS Git repository URL")
    if parsed.query or parsed.fragment or parsed.params:
        raise ValueError("Repository URL must not have a query or fragment")
    tail = parsed.path.rstrip("/").split("/")[-1]
    if tail.endswith(".git"):
        tail = tail[:-4]
    if not tail or tail in {".", ".."}:
        raise ValueError("Repository URL has no project name")
    slug = re.sub(r"[^a-z0-9]+", "-", tail.lower()).strip("-")[:48].rstrip("-")
    return check_name(slug)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def detect_command(source):
    if not (source / "package.json").is_file():
        raise ValueError("The installer currently supports Node.js repositories with package.json only")
    pkg = read_json(source / "package.json")
    scripts = pkg.get("scripts", {})
    # Avoid guessing an npm script if the entrypoint is not explicitly provided.
    if isinstance(scripts, dict) and isinstance(scripts.get("start"), str) and scripts["start"].strip():
        return "npm run start"
    candidates = [name for name in ("main.ts", "main.js", "index.js", "index.ts") if (source / name).is_file()]
    if len(candidates) == 1:
        # Node 24 has built-in TypeScript stripping for ordinary .ts modules.
        return "node " + shlex.quote(candidates[0])
    raise ValueError("Could not identify an unambiguous entrypoint; pass --command 'node path/to/server.js'")


def gateway_source_id(name):
    """Stable source ID compatible with the current Registry ID validator."""
    check_name(name)
    if re.fullmatch(r"[a-z][a-z0-9]{0,31}", name):
        return name
    stem = name.replace("-", "")[:23]
    return stem + hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]


def gateway_inspect():
    """Select the running Core owned by the selected state root."""
    details = core.verify_selected_project().get("mcp")
    if details is None or not details["State"]["Running"]:
        raise RuntimeError("Cannot select one running Core container; run ./switchboard up")
    return details


def gateway_container():
    return gateway_inspect()["Id"]


def get_network(requested):
    gateway = gateway_inspect()
    available = set(gateway["NetworkSettings"]["Networks"])
    if requested:
        if requested not in available:
            raise ValueError("Requested network is not connected to Gateway")
        return requested
    # A multi-network deployment must opt into the intended private network;
    # never select a network using a former upstream's container name.
    if len(available) == 1:
        return next(iter(available))
    raise ValueError("Cannot unambiguously select a Gateway MCP network; pass --network")


def require_gateway_cli():
    """Fail before building anything if the running Gateway is too old."""
    help_text = run(
        "docker", "exec", gateway_container(), "python", "-m",
        "gateway.registry_cli", "--help", capture=True, quiet=True,
    )
    commands = set(re.findall(r"[a-z][a-z-]*", help_text))
    missing = {"ensure", "managed-disable"} - commands
    if missing:
        raise RuntimeError(
            "Running Gateway is missing new registry CLI commands "
            + ", ".join(sorted(missing))
            + ". Update the Gateway image before registered installation, "
              "or run the isolated 'smoke' test with --no-register."
        )
    return commands


def gateway_action(action, source_id, url=None):
    """Use the existing registry CLI inside Gateway; never expose a public control API."""
    cmd = ["docker", "exec", "-i", gateway_container(), "python", "-m",
           "gateway.registry_cli", action, source_id]
    proc = subprocess.run(cmd, input=(url + "\n") if url is not None else None,
                          text=True, capture_output=True, check=False)
    if proc.returncode:
        raise RuntimeError(f"Gateway registration failed: {(proc.stderr or proc.stdout).strip()[:500]}")
    return proc.stdout.strip()


def compose_text(name, network, command, env_file=None):
    container = f"switchboard-mcp-{name}"
    flags = ["--stdio", command, "--outputTransport", "streamableHttp", "--host", "0.0.0.0", "--port", "8000", "--healthEndpoint", "/healthz"]
    compose = f'''services:
  mcp:
    build:
      context: .
      dockerfile: Dockerfile
    image: {container}:local
    container_name: {container}
    init: true
    restart: unless-stopped
    labels:
      switchboard.mcp.enabled: "true"
      switchboard.mcp.id: "{gateway_source_id(name)}"
      switchboard.mcp.endpoint: "http://{container}:8000/mcp"
    command: {json.dumps(flags, ensure_ascii=False)}
    networks:
      - switchboard
    read_only: true
    tmpfs:
      - /tmp:rw,nosuid,size=64m
    cap_drop: [ALL]
    security_opt:
      - no-new-privileges:true
    healthcheck:
      test: ["CMD", "node", "-e", "fetch('http://127.0.0.1:8000/healthz').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"]
      interval: 10s
      timeout: 3s
      retries: 10
'''
    if env_file:
        compose = compose.replace("    init: true", f"    env_file:\n      - {json.dumps(env_file)}\n    init: true")
    return compose + f'''
networks:
  switchboard:
    external: true
    name: {json.dumps(network)}
'''


DOCKERFILE = '''FROM node:24-bookworm-slim
RUN npm install --global --no-audit --no-fund supergateway@4.2.2
WORKDIR /opt/mcp
COPY upstream/ ./
RUN if [ -f package-lock.json ]; then npm ci --no-audit --no-fund; else npm install --no-audit --no-fund; fi
# Node/TypeScript MCPs commonly ship sources only; compile when declared.
RUN npm run build --if-present
USER node
EXPOSE 8000
ENTRYPOINT ["supergateway"]
'''
DOCKERIGNORE = '''**/.git
**/.env
**/.env.*
**/node_modules
**/.venv
**/venv
**/__pycache__
'''


def compose_command(name, *arguments):
    return ["docker", "compose", "--project-name", f"switchboard-mcp-{name}", "--file", "compose.yaml", *arguments]


def metadata(name):
    data_path = INSTALLS / name / "metadata.json"
    if not data_path.is_file():
        raise ValueError(f"MCP '{name}' is not installed. See: mcp list")
    return read_json(data_path)


def wait_healthy(name):
    container = f"switchboard-mcp-{name}"
    for _ in range(35):
        try:
            status = run("docker", "inspect", "--format", "{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}", container, capture=True, quiet=True)
        except RuntimeError:
            status = "missing"
        if status == "healthy":
            return
        if status == "unhealthy":
            break
        time.sleep(1)
    raise RuntimeError(f"MCP container {container} did not become healthy; check 'mcp logs {name}'")


def mcp_test(name, expected=None, call=None, call_args=None, contains=None, return_catalog=False, endpoint=None):
    info = metadata(name)
    network = info["network"]
    url = endpoint or info["endpoint"]
    args = [
        "docker", "run", "--rm", "--network", network,
        "--read-only", "--tmpfs", "/tmp:rw,nosuid,size=256m",
        "--mount", f"type=bind,source={ROOT / 'installer/mcp_probe.py'},target=/test.py,readonly",
        "--mount", "type=volume,source=switchboard-uv-cache,target=/root/.cache/uv",
        UV_IMAGE, "uv", "run", "--no-project", "--with", "fastmcp==4.2.0", "python", "/test.py", "--url", url,
    ]
    if expected:
        args += ["--expect-tool", expected]
    if call:
        args += ["--call-tool", call, "--args", call_args or "{}"]
    if contains:
        args += ["--contains", contains]
    if return_catalog:
        args.append("--emit-catalog")
        output = run(*args, capture=True)
        marker = "MCP_CATALOG_JSON="
        catalogs = [line[len(marker):] for line in output.splitlines() if line.startswith(marker)]
        if len(catalogs) != 1:
            raise RuntimeError("MCP discovery did not provide a machine-readable tool catalog")
        tools = json.loads(catalogs[0])
        if not isinstance(tools, list) or not tools or any(not isinstance(t, str) for t in tools):
            raise RuntimeError("Invalid discovered tool catalog")
        print("Discovered:", ", ".join(tools))
        return tools
    run(*args)


def probe_mcp_endpoint(endpoint, network, return_catalog=True, *, bearer_token_file=None):
    """Probe private HTTP MCP tools/list, optionally using a read-only token file.

    Only the *file path* enters Docker argv; the bearer token stays out of
    shell commands, environment variables and logs. The disposable probe
    mounts the token read-only and reads it inside the container.
    """
    args = [
        "docker", "run", "--rm", "--network", network,
        "--read-only", "--tmpfs", "/tmp:rw,nosuid,size=256m",
        "--mount", f"type=bind,source={ROOT / 'installer/mcp_probe.py'},target=/test.py,readonly",
        "--mount", "type=volume,source=switchboard-uv-cache,target=/root/.cache/uv",
    ]
    if bearer_token_file is not None:
        token_path = Path(bearer_token_file)
        if (not token_path.is_absolute() or token_path.is_symlink()
                or token_path.parent.is_symlink() or not token_path.is_file()):
            raise ValueError("Missing or unsafe MCP bearer token file")
        args += [
            "--mount", f"type=bind,source={token_path},target=/tmp/mcp-token,readonly",
        ]
    args += [
        UV_IMAGE, "uv", "run", "--no-project", "--with", "fastmcp==4.2.0",
        "python", "/test.py", "--url", endpoint, "--emit-catalog",
    ]
    if bearer_token_file is not None:
        args += ["--bearer-token-file", "/tmp/mcp-token"]
    output = run(*args, capture=True)
    marker = "MCP_CATALOG_JSON="
    catalogs = [line[len(marker):] for line in output.splitlines() if line.startswith(marker)]
    if len(catalogs) != 1:
        raise RuntimeError("MCP probe did not return one catalog")
    tools = json.loads(catalogs[0])
    if not isinstance(tools, list) or not tools or any(not isinstance(t, str) for t in tools):
        raise RuntimeError("Invalid MCP tools/list catalog")
    return tools


def register_mcp(name):
    require_gateway_cli()
    info = metadata(name)
    tools = mcp_test(name, return_catalog=True)
    source_id = info["source_id"]
    print(gateway_action("ensure", source_id, info["endpoint"]))
    if info.get("isolated_test_only"):
        info["isolated_test_only"] = False
        # Registration turns a disposable MCP into a managed source.
        path = INSTALLS / name / "metadata.json"
        path.write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    print(f"Registered {source_id} in existing Gateway with {len(tools)} discovered tools.")
    print("Review new contracts and grant profiles in Infrastructure Admin.")
    return tools


def require_rebind_cli():
    if "rebind" not in require_gateway_cli():
        raise RuntimeError("Running Gateway lacks guarded rebind support. Deploy the compatible Core image first.")


def rebind_mcp(name, from_url, expected_tools, confirmed=False):
    """Adopt an isolated, already-healthy adapter into an existing Registry source."""
    info = metadata(check_name(name))
    if not confirmed:
        raise ValueError("Explicit --confirm required: existing tools will enter review")
    if not info.get("isolated_test_only") or info.get("rebound_from"):
        raise ValueError("Rebind requires an isolated --no-register installation")
    if info["source_id"] != gateway_source_id(name):
        raise ValueError("Managed MCP metadata has an unexpected source ID")
    if not from_url or from_url == info["endpoint"]:
        raise ValueError("Supply the exact old endpoint using --from-url")
    require_rebind_cli()
    candidate = mcp_test(name, return_catalog=True)
    for tool in expected_tools:
        if tool not in candidate:
            raise RuntimeError(f"Candidate is missing required tool: {tool}")
    payload = json.dumps({"from_url": from_url, "to_url": info["endpoint"],
                          "candidate_tools": candidate})
    print(gateway_action("rebind", info["source_id"], payload))
    info["isolated_test_only"] = False
    info["rebound_from"] = from_url
    (INSTALLS / name / "metadata.json").write_text(
        json.dumps(info, indent=2) + "\n", encoding="utf-8")
    print("Existing source ID, public names and grants preserved; all old tools are now in review.")
    print("Refresh source and review contracts/grants in Manager before using the new endpoint.")
    print(f"Rollback while the original adapter is running: bash switchboard mcp rollback {name} --confirm")


def rollback_mcp(name, confirmed=False):
    """Restore the saved legacy endpoint, never stop either container implicitly."""
    info = metadata(check_name(name))
    previous = info.get("rebound_from")
    if not previous:
        raise ValueError("No recorded previous endpoint; rollback unavailable")
    if not confirmed:
        raise ValueError("Explicit --confirm required: existing tools will enter review")
    require_rebind_cli()
    old_catalog = mcp_test(name, endpoint=previous, return_catalog=True)
    payload = json.dumps({"from_url": info["endpoint"], "to_url": previous,
                          "candidate_tools": old_catalog})
    print(gateway_action("rebind", info["source_id"], payload))
    info["isolated_test_only"] = True
    info.pop("rebound_from", None)
    (INSTALLS / name / "metadata.json").write_text(
        json.dumps(info, indent=2) + "\n", encoding="utf-8")
    print("Previous endpoint restored; contracts must be reviewed again in Manager.")
    print("The managed candidate is still running for diagnosis and can be removed separately.")


def unregister_mcp(name):
    info = metadata(name)
    # The Gateway CLI refuses removal while the source has granted tools.
    print(gateway_action("managed-disable", info["source_id"], info["endpoint"]))


def install(args):
    repo_slug = parse_repo(args.repository)
    name = check_name(args.name or repo_slug)
    if (INSTALLS / name).exists():
        raise ValueError(f"'{name}' is already installed. Reinstall is not automatic: use 'mcp remove {name}' first")
    network = get_network(args.network)
    if not args.no_register:
        require_gateway_cli()
    env_file = None
    if args.env_file:
        secret_path = Path(args.env_file).expanduser().resolve()
        if not secret_path.is_file():
            raise ValueError(f"Environment file not found: {secret_path}")
        env_file = str(secret_path)
    INSTALLS.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".install-{name}-", dir=INSTALLS))
    renamed = False
    try:
        clone = ["git", "clone", "--depth", "1"]
        if args.ref:
            clone += ["--branch", args.ref]
        clone += ["--", args.repository, str(staging / "upstream")]
        run(*clone)
        source = staging / "upstream"
        command = args.command or detect_command(source)
        sha = run("git", "rev-parse", "HEAD", cwd=source, capture=True)
        if args.expect_commit:
            if not re.fullmatch(r"[0-9a-fA-F]{40}", args.expect_commit):
                raise ValueError("--expect-commit must be a complete 40-character SHA")
            if sha.lower() != args.expect_commit.lower():
                raise RuntimeError("Cloned MCP upstream does not match the reviewed commit; aborting")
        (staging / "Dockerfile").write_text(DOCKERFILE, encoding="utf-8")
        (staging / ".dockerignore").write_text(DOCKERIGNORE, encoding="utf-8")
        (staging / "compose.yaml").write_text(compose_text(name, network, command, env_file), encoding="utf-8")
        details = {
            "name": name,
            "source_id": gateway_source_id(name),
            "isolated_test_only": bool(args.no_register),
            "repository": args.repository,
            "ref": args.ref,
            "commit": sha,
            "command": command,
            "network": network,
            "endpoint": f"http://switchboard-mcp-{name}:8000/mcp",
        }
        (staging / "metadata.json").write_text(json.dumps(details, indent=2) + "\n", encoding="utf-8")
        final = INSTALLS / name
        staging.rename(final)
        renamed = True
        print(f"Installing {name} from {sha[:12]} on network {network}")
        run(*compose_command(name, "config", "--quiet"), cwd=final)
        run(*compose_command(name, "up", "-d", "--build"), cwd=final)
        wait_healthy(name)
        mcp_test(name, expected=args.expect_tool)
        if not args.no_register:
            try:
                register_mcp(name)
            except (RuntimeError, ValueError, OSError) as exc:
                raise RuntimeError(
                    f"MCP container is installed, but Gateway registration failed: {exc}. "
                    f"Retry without reinstalling: bash switchboard mcp register {name}"
                ) from exc
        print(f"\nInstalled {name}. Gateway upstream MCP endpoint: {details['endpoint']}")
        print(f"Test: bash switchboard mcp test {name} --expect-tool {args.expect_tool or '<tool-name>'}")
        print("After discovery, review the new tools and assign profiles in the existing Admin UI.")
    finally:
        if not renamed:
            shutil.rmtree(staging, ignore_errors=True)


def cli():
    parser = argparse.ArgumentParser(description="Host-side MCP installer for the existing Switchboard Gateway")
    parser.add_argument("--state-root", help="Persistent Core state directory")
    mcp = parser.add_subparsers(dest="area", required=True).add_parser("mcp", help="Manage standalone MCP containers")
    cmds = mcp.add_subparsers(dest="action", required=True)
    inst = cmds.add_parser("install", help="Clone Node MCP, build container and expose stdio over HTTP")
    inst.add_argument("repository", help="Public HTTPS Git repository URL")
    inst.add_argument("--name", help="Container name suffix (default: Git repository basename)")
    inst.add_argument("--ref", help="Git branch/tag (default: repository default branch)")
    inst.add_argument("--expect-commit", help="Pin the exact reviewed upstream Git commit; abort on mismatch")
    inst.add_argument("--command", help="stdio launch command executed ONLY inside the container")
    inst.add_argument("--network", help="Existing Gateway MCP Docker network (auto-detected when unambiguous)")
    inst.add_argument("--env-file", help="Optional existing file with container environment variables; not baked into image")
    inst.add_argument("--expect-tool", help="Tool expected during initial MCP discovery")
    inst.add_argument("--no-register", action="store_true", help="Install without Gateway registration")
    rb = cmds.add_parser("rebind", help="Guarded adoption of an isolated adapter by an existing HTTP source")
    rb.add_argument("name")
    rb.add_argument("--from-url", required=True, help="Exact currently registered upstream endpoint")
    rb.add_argument("--expect-tool", action="append", default=[], help="Required tool; repeat for several")
    rb.add_argument("--confirm", action="store_true", help="Acknowledge review state and endpoint handoff")
    rollback = cmds.add_parser("rollback", help="Restore the original endpoint after a rebind")
    rollback.add_argument("name")
    rollback.add_argument("--confirm", action="store_true")
    reg = cmds.add_parser("register", help="Discover and register an installed MCP in the existing Gateway")
    reg.add_argument("name")
    discovery = cmds.add_parser("discover", help="Find and optionally register running opt-in Docker MCPs")
    discovery.add_argument("--dry-run", action="store_true", help="Probe candidates but never modify Registry")
    discovery.add_argument("--yes", action="store_true", help="Register new candidates without prompting")
    discovery.add_argument("--network", help="Select a shared Gateway Docker network when ambiguous")

    tst = cmds.add_parser("test", help="MCP tools/list and optionally tool call, inside Docker network")
    tst.add_argument("name")
    tst.add_argument("--expect-tool")
    tst.add_argument("--call-tool")
    tst.add_argument("--args", default="{}", help='JSON object for tool call')
    tst.add_argument("--contains", help="Text expected in tool response")
    logs = cmds.add_parser("logs")
    logs.add_argument("name")
    down = cmds.add_parser("remove")
    down.add_argument("name")
    down.add_argument("--skip-gateway", action="store_true",
                      help="Only remove this container; for disposable --no-register test installs")
    cmds.add_parser("list")
    args = parser.parse_args()
    if os.environ.get("SWITCHBOARD_GATEWAY_CONTAINER"):
        parser.error("SWITCHBOARD_GATEWAY_CONTAINER was removed; use --state-root")
    core.select_state_root(args.state_root)
    if args.area != "mcp":
        parser.error("Only the mcp command is supported in this experiment")
    if args.action == "install":
        install(args)
    elif args.action == "test":
        mcp_test(args.name, args.expect_tool, args.call_tool, args.args, args.contains)
    elif args.action == "rebind":
        rebind_mcp(args.name, args.from_url, args.expect_tool, args.confirm)
    elif args.action == "rollback":
        rollback_mcp(args.name, args.confirm)
    elif args.action == "register":
        check_name(args.name)
        register_mcp(args.name)
    elif args.action == "discover":
        from installer import mcp_discovery
        mcp_discovery.discover_mcp(args, sys.modules[__name__])
    elif args.action == "list":
        if INSTALLS.is_dir():
            for path in sorted(INSTALLS.glob("*/metadata.json")):
                info = read_json(path)
                print(f"{info['name']:30} {info['endpoint']}  {info['commit'][:12]}")
    elif args.action == "logs":
        check_name(args.name)
        metadata(args.name)
        run(*compose_command(args.name, "logs", "--tail=100"), cwd=INSTALLS / args.name)
    elif args.action == "remove":
        check_name(args.name)
        info = metadata(args.name)
        if args.skip_gateway and not info.get("isolated_test_only", False):
            raise ValueError("--skip-gateway is only allowed for installs created with --no-register")
        if not args.skip_gateway:
            unregister_mcp(args.name)
        run(*compose_command(args.name, "down"), cwd=INSTALLS / args.name)
        shutil.rmtree(INSTALLS / args.name)
        print(f"Stopped and removed managed container '{args.name}'. Gateway source remains disabled for contract history.")


if __name__ == "__main__":
    try:
        cli()
    except (ValueError, RuntimeError, OSError, core.InstallError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
