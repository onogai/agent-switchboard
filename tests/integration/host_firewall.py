"""Real directional firewall test on a DISPOSABLE local Linux Docker daemon.

Uses a small public Python image, not the private Host source. It exercises
the exact Installer firewall and bridge contract. No production state.
"""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from installer import host_firewall as fw, host_container as deployment
from installer.host_contract import BRIDGE, DNS, GATEWAY, HOST_IP, NETWORK, OWNER_LABEL, PEERS, SUBNET

IMAGE = "python:3.12-slim"
HOST = "sb-host-firewall-fixture"
CORE = "sb-core-firewall-fixture"
MANAGER = "sb-manager-firewall-fixture"
PRIVATE = "sb-private-firewall-fixture"
PRIVATE_NETWORK = "sb-host-fixture-private"
FOREIGN_CHAIN = "SB-TEST-FOREIGN-FWD"
SERVER = """
import http.server, threading
for port in (8099, 8100, 8766, 8767, 8768, 9001):
    server = http.server.ThreadingHTTPServer(("0.0.0.0", port), http.server.BaseHTTPRequestHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
threading.Event().wait()
"""
CONNECT = """
import socket, sys
try:
    with socket.create_connection((sys.argv[1], int(sys.argv[2])), timeout=2):
        print("connected")
except OSError:
    print("denied")
    sys.exit(3)
"""


def docker(*args, check=True):
    return deployment.docker(*args, check=check)


def require(value, message):
    if not value:
        raise AssertionError(message)


def connect(container, address, port, expected):
    result = docker("exec", container, "python", "-c", CONNECT, address, str(port), check=False)
    require(result.returncode == (0 if expected else 3),
            f"{container} -> {address}:{port}: expected {'allowed' if expected else 'denied'}, "
            f"got {result.returncode} {result.stdout} {result.stderr}")
    print(f"PASS: {container} -> {address}:{port} {'allowed' if expected else 'denied'}", flush=True)


def wait_listening(container, address, port):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if docker("exec", container, "python", "-c", CONNECT, address, str(port),
                  check=False).returncode == 0:
            return
        time.sleep(.25)
    raise AssertionError(f"Fixture listener not ready: {container}:{port}")


def create_host():
    docker("create", "--name", HOST, "--restart=no", "--user", "1000:1000",
           "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
           "--tmpfs", "/tmp:rw,nosuid,size=32m", "--network", NETWORK, "--ip", HOST_IP,
           *[arg for dns in DNS for arg in ("--dns", dns)],
           "--sysctl", "net.ipv6.conf.all.disable_ipv6=1",
           "--sysctl", "net.ipv6.conf.default.disable_ipv6=1",
           IMAGE, "python", "-c", SERVER)
    fw.verify()
    docker("start", HOST)
    wait_listening(HOST, "127.0.0.1", 8099)


def checks(private_ip, published, local_port):
    for peer, address in ((CORE, PEERS["mcp"]), (MANAGER, PEERS["infrastructure_admin"])):
        wait_listening(peer, "127.0.0.1", 8767 if peer == CORE else 8768)
        connect(peer, HOST_IP, 8099, True)
        connect(peer, HOST_IP, 8100, True)
        # 8766 on Host is inside the allowed MCP range; Core:8766 is a
        # different destination and must be denied in the reverse direction.
        connect(peer, HOST_IP, 9001, False)
        for port in (8766, 8767, 8768):
            connect(HOST, address, port, False)
    connect(HOST, private_ip, 8766, False)
    connect(HOST, GATEWAY, published, False)
    connect(HOST, GATEWAY, local_port, False)
    connect(PRIVATE, HOST_IP, 8099, False)
    require(docker("exec", HOST, "cat", "/proc/sys/net/ipv6/conf/all/disable_ipv6").stdout.strip() == "1",
            "IPv6 enabled in Host")
    docker("exec", HOST, "python", "-c",
           "import urllib.request; r=urllib.request.urlopen('https://example.com',timeout=12); assert r.status==200")
    print("PASS: public HTTPS and DNS from Host", flush=True)


def cleanup_firewall():
    for parent, chain in (("FORWARD", fw.FORWARD_CHAIN), ("INPUT", fw.INPUT_CHAIN)):
        if fw.iptables("-S", chain, check=False).returncode:
            continue
        jump = fw._jump(chain)
        while fw.iptables("-C", parent, *jump, check=False).returncode == 0:
            fw.iptables("-D", parent, *jump)
        fw.iptables("-F", chain)
        fw.iptables("-X", chain)


def main():
    require(os.environ.get("SWITCHBOARD_TEST_HOST_FIREWALL_DOCKER") == "1",
            "Explicit disposable Docker test opt-in required")
    require(not docker("ps", "-aq").stdout.strip(), "Docker daemon must have no containers")
    require(not docker("volume", "ls", "-q").stdout.strip(), "Docker daemon must have no volumes")
    deployment.verify_local_daemon()
    for network in (NETWORK, PRIVATE_NETWORK):
        require(docker("network", "inspect", network, check=False).returncode != 0,
                "Fixture network already exists")
    for chain in (fw.FORWARD_CHAIN, fw.INPUT_CHAIN):
        require(fw.iptables("-S", chain, check=False).returncode != 0, "Firewall chain already exists")
    require(fw.iptables("-S", FOREIGN_CHAIN, check=False).returncode != 0,
            "Foreign firewall fixture already exists")
    # Download the fixture image before enforcement; never expose secrets.
    subprocess.run(["docker", "pull", IMAGE], check=True)
    with tempfile.TemporaryDirectory() as root, socket.socket() as listener:
        listener.bind(("0.0.0.0", 0))
        listener.listen()
        local_port = listener.getsockname()[1]
        try:
            docker("network", "create", "--driver", "bridge", "--subnet", SUBNET,
                   "--gateway", GATEWAY, "--opt", "com.docker.network.bridge.name="+BRIDGE,
                   "--label", OWNER_LABEL+"="+root, NETWORK)
            docker("network", "create", PRIVATE_NETWORK)
            docker("run", "-d", "--name", PRIVATE, "--network", PRIVATE_NETWORK,
                   "--publish", "0.0.0.0::8766", IMAGE, "python", "-c", SERVER)
            private = deployment.inspect("container", PRIVATE)
            private_ip = private["NetworkSettings"]["Networks"][PRIVATE_NETWORK]["IPAddress"]
            published = int(private["NetworkSettings"]["Ports"]["8766/tcp"][0]["HostPort"])
            wait_listening(PRIVATE, "127.0.0.1", 8766)
            # Positive controls: these services actually listen, not just
            # unreachable/nonexistent addresses yielding false positives.
            with socket.create_connection((private_ip, 8766), timeout=3):
                pass
            with socket.create_connection(("127.0.0.1", published), timeout=3):
                pass
            with socket.create_connection((GATEWAY, local_port), timeout=3):
                pass
            # Simulate another firewall preceding Docker and accepting traffic
            # that Host isolation must deny. Never edit real foreign chains.
            fw.iptables("-N", FOREIGN_CHAIN)
            fw.iptables("-A", FOREIGN_CHAIN, "-s", HOST_IP+"/32", "-d", private_ip+"/32", "-j", "ACCEPT")
            fw.iptables("-I", "FORWARD", "1", "-j", FOREIGN_CHAIN)
            fw.apply()
            require(fw._listed("FORWARD")[1] == ["-j", FOREIGN_CHAIN],
                    "Foreign firewall jump was removed or reordered")
            for peer, addr in ((CORE, PEERS["mcp"]), (MANAGER, PEERS["infrastructure_admin"])):
                docker("run", "-d", "--name", peer, "--network", NETWORK, "--ip", addr,
                       IMAGE, "python", "-c", SERVER)
            create_host()
            checks(private_ip, published, local_port)
            docker("stop", HOST)
            docker("rm", HOST)
            # Missing enforcement must fail verification before a Host starts.
            fw.iptables("-D", "FORWARD", *fw._jump(fw.FORWARD_CHAIN))
            try:
                fw.verify()
            except fw.InstallError:
                print("PASS: missing owned jump is detected", flush=True)
            else:
                raise AssertionError("Missing firewall jump accepted")
            fw.apply()
            create_host()
            checks(private_ip, published, local_port)
            print("PASS: isolation verified again after recreation and reconciliation", flush=True)
        except BaseException:
            for chain in (fw.FORWARD_CHAIN, fw.INPUT_CHAIN):
                print(fw.iptables("-vnL", chain, check=False).stdout, flush=True)
            raise
        finally:
            for name in (HOST, CORE, MANAGER, PRIVATE):
                docker("rm", "-f", name, check=False)
            cleanup_firewall()
            if fw.iptables("-S", FOREIGN_CHAIN, check=False).returncode == 0:
                fw.iptables("-D", "FORWARD", "-j", FOREIGN_CHAIN, check=False)
                fw.iptables("-F", FOREIGN_CHAIN)
                fw.iptables("-X", FOREIGN_CHAIN)
            for network in (NETWORK, PRIVATE_NETWORK):
                docker("network", "rm", network, check=False)
    require(not docker("ps", "-aq").stdout.strip(), "Fixture containers remain")
    print("PASS: disposable firewall integration", flush=True)


if __name__ == "__main__":
    main()
