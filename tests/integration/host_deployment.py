"""Real pinned Host + Core deployment integration in a disposable local Linux VM.

Requires a trusted local checkout containing the pinned private Host source.
Never run this harness on a retained/production daemon. Fixture app artifacts
are pre-seeded only for deterministic tests; live recipe dependency builds,
VM reboot, crash injection and performance acceptance are separate checks.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from installer import install_cli as core, host_deployment as host, host_firewall as fw, host_container as containers
from installer.host_contract import GATEWAY, HOST_SERVICE, HOST_IP, NETWORK, PEERS
from host_firewall import cleanup_firewall, connect, require

FIXTURE = """
import os
from pathlib import Path
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("fixture", host="0.0.0.0", port=int(os.environ["MCP_PORT"]),
              stateless_http=True)
counter = Path(os.environ["STATE_DIR"]) / "counter"

@mcp.tool()
def increment() -> str:
    n = int(counter.read_text()) + 1 if counter.exists() else 1
    counter.write_text(str(n))
    return os.environ["FIXTURE_VERSION"] + ":" + str(n)

mcp.run(transport=os.environ["FIXTURE_TRANSPORT"])
"""
SEED = """
import json, sys
from pathlib import Path
from host import state, installations, recipes
value = json.load(sys.stdin)
recipe = recipes.validate_recipe(value["recipe"])
app = state.ROOT / "apps" / (recipe["id"] + "-" + value["version"])
app.mkdir()
(app / "fixture.py").write_text(value["fixture"])
state.write_json_atomic(installations.prepared_path(recipe["id"], value["version"]),
    {**recipe, "app": str(app), "port": value["port"], "version": value["version"]})
"""
CALL = """
import asyncio, json, sys
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from gateway.registry import Registry

async def main():
    headers = {"Authorization": "Bearer " + Registry().private_profile_token("unattended")}
    async with Client(StreamableHttpTransport("http://127.0.0.1:8767/mcp", headers=headers), timeout=15) as client:
        result = await client.call_tool(sys.argv[1] + "_increment", {})
        print(json.dumps(result.content[0].text))

asyncio.run(main())
"""
GRANT = """
import sys
from gateway.registry import Registry
Registry().set_tool(sys.argv[1]+"/increment", {"review":True,"grants":["unattended"]})
"""


def command(*args, input_text=None, check=True):
    return subprocess.run([str(x) for x in args], text=True, input=input_text,
                          capture_output=True, check=check, timeout=180)


def container(service):
    return containers.owned(core.STATE)[service]["Id"]


def manage(*args, body=None):
    result = command("docker", "exec", "-i", container("mcp"), "python", "-m",
                     "gateway.host_cli", *args,
                     input_text=json.dumps(body) if body is not None else None)
    return json.loads(result.stdout)


def wait_for(predicate, seconds=100):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(.5)
    raise AssertionError("Trusted operation or runtime transition did not complete")


def wait_operation(id):
    def done():
        op = manage("inspect", id)
        if op["status"] in ("failed", "cancelled", "rejected"):
            raise AssertionError(op["outcome"])
        return op if op["status"] == "succeeded" else None
    return wait_for(done)


def runtime(phase):
    return wait_for(lambda: (s if (s := manage("runtime-status"))["observed"]["phase"] == phase else None))


def request_version(target, label, transport, action):
    recipe = {"repository": "https://github.com/example/fixture.git",
              "commit": ("a" if label == "v1" else "b")*40,
              "recipe": "python-project", "transport": transport,
              "command": ["python", "${APP_DIR}/fixture.py"],
              "env": {"FIXTURE_TRANSPORT": "stdio" if transport == "stdio" else "streamable-http",
                      "FIXTURE_VERSION": label}}
    manage("recipe-put", target, body=recipe)
    request = manage("request", action, target, "--recipe", target)
    require(request["status"] == "pending", "Expected independent approval")
    snapshot = request["snapshot"]
    port = int(snapshot["plan"]["endpoint"].split(":")[-1].split("/")[0])
    # Fixture-only pre-seeding uses the exact immutable recipe and version.
    # No public provider network/build is substituted for acceptance evidence.
    command("docker", "exec", "-i", container(HOST_SERVICE), "python", "-c", SEED,
            input_text=json.dumps({"recipe": snapshot["recipe"], "version": request["id"],
                                   "port": port, "fixture": FIXTURE}))
    manage("approve", request["id"], "--digest", request["digest"])
    return wait_operation(request["id"])


def grant(target):
    command("docker", "exec", container("mcp"), "python", "-c", GRANT, target)


def call_tool(target, expected):
    value = command("docker", "exec", container("mcp"), "python", "-c", CALL, target)
    require(json.loads(value.stdout) == expected, "Unexpected actual Gateway MCP result")
    print("PASS: real Gateway dispatch " + target + " -> " + expected, flush=True)


def network_checks():
    row = containers.owned(core.STATE)[HOST_SERVICE]
    containers.verify_container(row, containers.image(), core.STATE, running=True)
    fw.verify()
    for service, addr in PEERS.items():
        peer = container(service)
        connect(peer, HOST_IP, 8099, True)
        connect(row["Id"], addr, 8766 if service == "mcp" else 8768, False)
    connect(row["Id"], PEERS["mcp"], 8767, False)
    command("docker", "exec", row["Id"], "python", "-c",
            "import urllib.request; assert urllib.request.urlopen('https://example.com',timeout=12).status==200")
    print("PASS: actual Host image isolation, trusted inbound and public HTTPS", flush=True)


def physical_stop():
    with host.lifecycle_lock(core.STATE):
        host.stop_for_reconcile(core.STATE, explicit=True)
    require(host.status(core.STATE)["observed"] == "stopped", "Physical stop not confirmed")


def physical_start():
    with host.lifecycle_lock(core.STATE):
        host.set_desired(core.STATE, True)
        require(host.reconcile(core.STATE, core.run)["observed"] == "running", "Physical start failed")


def wait_gate(target):
    return wait_for(lambda: (row if (row := manage("inspect-installation", target))
                             ["deployment"]["gate_closed"] == 0 else None))


def daemon_restart():
    # Only explicit opt-in, in the dedicated disposable VM.
    subprocess.run(["sudo", "-n", "systemctl", "restart", "docker"], check=True, timeout=120)
    wait_for(lambda: containers.docker("info", check=False).returncode == 0)
    require(not containers.owned(core.STATE)[HOST_SERVICE]["State"]["Running"],
            "Host restarted autonomously")
    print("PASS: Host did not auto-start after Docker daemon restart", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host-checkout", required=True, type=Path)
    parser.add_argument("--restart-docker", action="store_true")
    args = parser.parse_args()
    require(os.environ.get("SWITCHBOARD_TEST_HOST_DEPLOYMENT_DOCKER") == "1",
            "Explicit disposable daemon opt-in required")
    require(not containers.docker("ps", "-aq").stdout.strip(), "Docker daemon must have no containers")
    require(not containers.docker("volume", "ls", "-q").stdout.strip(), "Docker daemon must have no volumes")
    require(containers.inspect("network", NETWORK, missing=True) is None, "Host network already exists")
    for chain in (fw.FORWARD_CHAIN, fw.INPUT_CHAIN):
        require(fw.iptables("-S", chain, check=False).returncode != 0, "Firewall chain already exists")
    containers.verify_local_daemon()
    with tempfile.TemporaryDirectory(prefix="sb-host-integration-") as root:
        core.select_state_root(root)
        core.USER_ENV = Path(root) / "unused-bootstrap.env"
        try:
            image_id = containers.build_image(core.ROOT, args.host_checkout)
            print("Pinned image ID: " + image_id, flush=True)
            core.install()
            require(host.status(core.STATE)["observed"] == "running", "Pinned Host not started")
            passive = runtime("passive")
            require(not passive["activation_requested"], "Fresh Host must be passive")
            network_checks()
            manage("lifecycle", "enable")
            runtime("active")
            for target, transport in (("httpfixture", "http"), ("stdiofixture", "stdio")):
                request_version(target, "v1", transport, "install")
                grant(target)
                call_tool(target, "v1:1")
            old = manage("inspect-installation", "httpfixture")
            request_version("httpfixture", "v2", "http", "update")
            new = manage("inspect-installation", "httpfixture")
            require(old["endpoint"] == new["endpoint"], "Stable endpoint changed")
            call_tool("httpfixture", "v2:2")  # unchanged contract, no grant reapproval
            call_tool("stdiofixture", "v1:2")
            physical_stop()
            core.start_services()
            require(host.status(core.STATE)["observed"] == "stopped", "Reconciliation ignored stop intent")
            require(manage("runtime-status")["activation_requested"], "Physical stop altered runtime intent")
            physical_start()
            runtime("active")
            wait_gate("httpfixture")
            wait_gate("stdiofixture")
            call_tool("httpfixture", "v2:3")
            call_tool("stdiofixture", "v1:3")
            network_checks()
            if args.restart_docker:
                daemon_restart()
                core.start_services()
                runtime("active")
                wait_gate("httpfixture")
                call_tool("httpfixture", "v2:4")
                physical_stop()
                daemon_restart()
                core.start_services()
                require(host.status(core.STATE)["observed"] == "stopped", "Daemon restart lost stop intent")
            print("PASS: real pinned Host + Core/Manager deployment and physical lifecycle", flush=True)
        finally:
            # Remove only the explicitly disposable owned project, including
            # profile-scoped Host, before dropping its dedicated firewall.
            try:
                if core.STATE.exists() and containers.owned(core.STATE):
                    physical_stop()
                    core.run("--profile", "host-managed", "down", "-v")
            finally:
                # Do not remove enforcement while a fixture container survives.
                require(not containers.docker("ps", "-aq").stdout.strip(), "Containers remain; retain firewall")
                cleanup_firewall()
                containers.docker("network", "rm", NETWORK, check=False)


if __name__ == "__main__":
    main()
