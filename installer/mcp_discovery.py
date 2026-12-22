"""One-shot Docker MCP discovery, invoked explicitly by a host user.

No daemon, Docker socket mount in Core, or background polling. Only running
containers with opt-in labels are inspected. Existing Registry sources are
never rebound or modified.
"""
import re
import sys
from urllib.parse import urlsplit

ENABLED_LABEL = "switchboard.mcp.enabled"
ID_LABEL = "switchboard.mcp.id"
ENDPOINT_LABEL = "switchboard.mcp.endpoint"
SOURCE_ID = re.compile(r"^[a-z][a-z0-9]{0,31}$")


def _endpoint(value):
    if not isinstance(value, str) or not value:
        raise ValueError(f"Missing {ENDPOINT_LABEL} label")
    try:
        url = urlsplit(value)
        # Accessing .port also validates malformed numeric ports.
        port = url.port
    except ValueError as exc:
        raise ValueError("Invalid MCP endpoint URL") from exc
    if (url.scheme not in {"http", "https"} or not url.hostname or
            url.username or url.password or url.query or url.fragment or
            url.path == "" or port == 0):
        raise ValueError("MCP endpoint must be a credential-free http(s) URL with a path")
    return value


def _read_candidates(host):
    ids = host.run("docker", "ps", "-q", "--filter",
                   f"label={ENABLED_LABEL}=true", capture=True, quiet=True).splitlines()
    if not ids:
        return []
    containers = host.run("docker", "inspect", *ids, capture=True, quiet=True)
    import json
    data = json.loads(containers)
    if not isinstance(data, list):
        raise RuntimeError("Unexpected Docker inspect response")
    return sorted(data, key=lambda item: item.get("Name", ""))


def _get_registry_sources(host):
    result = host.run("docker", "exec", host.gateway_container(), "python", "-m",
                      "gateway.registry_cli", "list", capture=True, quiet=True)
    return {line.split("\t", 1)[0] for line in result.splitlines() if "\t" in line}


def _choose_network(container, gateway_networks, requested):
    container_networks = set(container.get("NetworkSettings", {}).get("Networks") or {})
    shared = container_networks & gateway_networks
    if requested:
        if requested not in gateway_networks:
            raise ValueError(f"Network {requested!r} is not connected to Gateway")
        if requested not in shared:
            raise ValueError(f"Container does not share requested network {requested!r}")
        return requested
    if not shared:
        raise ValueError("No Docker network shared with Gateway")
    if len(shared) != 1:
        raise ValueError("Multiple shared networks: " + ", ".join(sorted(shared)) +
                         " (pass --network)")
    return next(iter(shared))


def discover_mcp(args, host):
    """Inspect candidates, probe new ones, and optionally register new sources."""
    containers = _read_candidates(host)
    if not containers:
        print(f"No running MCP containers with {ENABLED_LABEL}=true.")
        print("Add opt-in labels to an MCP service, then run discover again.")
        return

    gateway_networks = set(host.gateway_inspect()["NetworkSettings"]["Networks"])
    registered = _get_registry_sources(host)
    seen = set()
    ready = []
    problems = 0

    print("MCP discovery (running opt-in Docker containers)")
    print(f"{'CONTAINER':30} {'SOURCE':20} {'STATUS':15} DETAILS")
    for container in containers:
        name = container.get("Name", "").lstrip("/") or container.get("Id", "")[:12]
        labels = container.get("Config", {}).get("Labels") or {}
        source_id = labels.get(ID_LABEL, "")
        endpoint = labels.get(ENDPOINT_LABEL, "")
        try:
            if not SOURCE_ID.fullmatch(source_id):
                raise ValueError(f"Missing/invalid {ID_LABEL} (use a-z, 0-9; max 32 chars)")
            _endpoint(endpoint)
            if source_id in seen:
                raise ValueError("Duplicate source ID among discovered containers")
            seen.add(source_id)
            if source_id in registered:
                print(f"{name[:30]:30} {source_id:20} {'registered':15} unchanged")
                continue
            network = _choose_network(container, gateway_networks, args.network)
            tools = host.probe_mcp_endpoint(endpoint, network, return_catalog=True)
            if not tools:
                raise RuntimeError("MCP tools/list returned no tools")
            ready.append((source_id, endpoint, name))
            print(f"{name[:30]:30} {source_id:20} {'new':15} {len(tools)} tools")
        except (ValueError, RuntimeError, KeyError, TypeError) as exc:
            problems += 1
            print(f"{name[:30]:30} {source_id[:20]:20} {'skipped':15} {str(exc)[:150]}")

    if args.dry_run:
        print(f"Dry run: {len(ready)} new sources ready; no Registry changes.")
        return
    if not ready:
        print("Nothing to register.")
        if problems:
            raise RuntimeError(f"{problems} discovered container(s) could not be used")
        return

    if not args.yes:
        if not sys.stdin.isatty():
            print("Non-interactive shell: pass --yes to register these sources.")
            return
        answer = input(f"Register {len(ready)} new MCP source(s)? [y/N] ").strip().lower()
        if answer not in {"y", "yes"}:
            print("No changes made.")
            return

    host.require_gateway_cli()
    failures = 0
    for source_id, endpoint, name in ready:
        try:
            host.gateway_action("ensure", source_id, endpoint)
            print(f"Registered {source_id} ({name}). Tools require review in Manager.")
        except RuntimeError as exc:
            failures += 1
            print(f"Failed to register {source_id}: {str(exc)[:200]}", file=sys.stderr)

    if failures or problems:
        raise RuntimeError(f"Discovery finished with {failures} registration failure(s) "
                           f"and {problems} skipped container(s)")
