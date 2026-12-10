"""Directional Host firewall on a local rootful Linux Docker daemon.

No flush of built-in/Docker chains. Only fixed owned chains and their jumps
are managed. Call apply() only while the managed Host is stopped.
"""
import ipaddress
import json
import os
import shlex
import subprocess
import sys

from .deployment_config import InstallError
from .host_contract import BRIDGE, HOST_IP, PEERS, DNS

FORWARD_CHAIN = "SB-MCP-HOST-FWD"
INPUT_CHAIN = "SB-MCP-HOST-IN"
OWNER = "switchboard-mcp-host-v1"
PRIVATE = (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
    "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24",
    "192.88.99.0/24", "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24",
    "203.0.113.0/24", "224.0.0.0/3",
)


def command(*args, privileged=False, check=True):
    prefix = ["sudo", "-n", "--"] if privileged and os.geteuid() != 0 else []
    try:
        result = subprocess.run([*prefix, *args], text=True, capture_output=True,
                                timeout=20, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise InstallError("Cannot execute local firewall/network command: " + args[0]) from exc
    if check and result.returncode:
        raise InstallError("Firewall/network command failed: " + " ".join(args[:4])
                           + "; verify local rootful Docker and sudo -n firewall privileges")
    return result


def iptables(*args, check=True):
    return command("iptables", "-w", "5", *args, privileged=True, check=check)


def local_routes(*, include_covered=False):
    """Block host-connected/routed destinations, even public-numbered LANs."""
    try:
        rows = json.loads(command("ip", "-j", "-4", "route", "show", "table", "all").stdout)
        covered = tuple(ipaddress.IPv4Network(value) for value in PRIVATE)
        routes = {ipaddress.IPv4Network(r["dst"], strict=False)
                  for r in rows if r.get("dst") not in (None, "default", "0.0.0.0/0")}
        return tuple(sorted(str(route) for route in routes
                            if include_covered or not any(route.subnet_of(network) for network in covered)))
    except (ValueError, KeyError, TypeError) as exc:
        raise InstallError("Cannot verify IPv4 host routes") from exc


def rules(routes):
    """Match both directions by the reserved Host IP, including bridge traffic."""
    src, dst = ["-s", HOST_IP+"/32"], ["-d", HOST_IP+"/32"]
    reply = ["-m", "conntrack", "--ctstate", "ESTABLISHED", "--ctdir", "REPLY"]
    original = ["-m", "conntrack", "--ctstate", "NEW,ESTABLISHED", "--ctdir", "ORIGINAL"]
    tcp = ["-p", "tcp", "-m", "tcp"]
    result = []
    for peer in PEERS.values():
        for port in ("8099", "8100:8999"):
            result.append(["-s", peer+"/32", *dst, *tcp, "--dport", port, *original, "-j", "ACCEPT"])
            result.append([*src, "-d", peer+"/32", *tcp, "--sport", port, *reply, "-j", "ACCEPT"])
    # Private/local destinations and Docker-published DNAT must not become
    # reachable via public-numbered addresses or an existing conntrack entry.
    result.append([*src, "-m", "conntrack", "--ctstate", "DNAT", "-j", "DROP"])
    for network in sorted(set(PRIVATE) | set(routes)):
        result.append([*src, "-d", network, "-j", "DROP"])
    for dns in DNS:
        for proto in ("udp", "tcp"):
            result.append([*src, "-d", dns+"/32", "-p", proto, "-m", proto, "--dport", "53",
                           *original, "-j", "ACCEPT"])
    for port in ("80", "443"):
        result.append([*src, *tcp, "--dport", port, *original, "-j", "ACCEPT"])
    # Only replies to permitted Host-originated flows. Unsolicited inbound
    # traffic and any other Host-originated forwarding are rejected.
    result.extend([[*dst, *reply, "-j", "ACCEPT"], [*src, "-j", "DROP"], [*dst, "-j", "DROP"]])
    marker = ["-m", "comment", "--comment", OWNER, "-j", "RETURN"]
    return {FORWARD_CHAIN: result + [marker],
            INPUT_CHAIN: [[*src, "-j", "DROP"], marker]}


def _canonical(rule):
    """iptables -S canonicalizes option order, protocol modules and CIDRs."""
    groups = []
    for token in rule:
        if token.startswith("-"):
            groups.append([token])
        elif not groups:
            raise InstallError("Unexpected firewall rule syntax")
        else:
            groups[-1].append(token)
    normalized = []
    for group in groups:
        if group[0] in ("-s", "-d") and len(group) == 2:
            group[1] = str(ipaddress.IPv4Network(group[1], strict=False))
        if group[0] == "--ctstate" and len(group) == 2:
            group[1] = ",".join(sorted(group[1].split(",")))
        normalized.append(tuple(group))
    return sorted(normalized)


def _listed(chain):
    return [shlex.split(line)[2:] for line in iptables("-S", chain).stdout.splitlines()
            if line.startswith("-A " + chain + " ")]


def _jump(chain):
    return ["-m", "comment", "--comment", OWNER, "-j", chain]


def prerequisites():
    if sys.platform != "linux":
        raise InstallError("MCP Host requires local Linux firewall enforcement")
    command("ip", "link", "show", "dev", BRIDGE)
    value = command("sysctl", "-n", "net.bridge.bridge-nf-call-iptables").stdout.strip()
    if value != "1":
        raise InstallError("Enable br_netfilter and net.bridge.bridge-nf-call-iptables=1 before Host start")
    forward = _listed("FORWARD")
    if not forward or forward[0] != ["-j", "DOCKER-USER"]:
        raise InstallError("Unsupported Docker firewall: DOCKER-USER must be the first FORWARD rule")
    _listed("DOCKER-USER")
    _listed("INPUT")


def verify():
    prerequisites()
    expected = rules(local_routes())
    for parent, chain in (("DOCKER-USER", FORWARD_CHAIN), ("INPUT", INPUT_CHAIN)):
        parent_rules = _listed(parent)
        if not parent_rules or _canonical(parent_rules[0]) != _canonical(_jump(chain)):
            raise InstallError("Missing or displaced MCP Host firewall jump: " + parent)
        actual = _listed(chain)
        if [_canonical(r) for r in actual] != [_canonical(r) for r in expected[chain]]:
            raise InstallError("MCP Host firewall rules differ from expected: " + chain)


def apply():
    prerequisites()
    expected = rules(local_routes())
    for parent, chain in (("DOCKER-USER", FORWARD_CHAIN), ("INPUT", INPUT_CHAIN)):
        exists = iptables("-S", chain, check=False).returncode == 0
        if exists:
            existing = _listed(chain)
            if not existing or _canonical(existing[-1]) != _canonical(expected[chain][-1]):
                raise InstallError("Refusing to overwrite an unowned firewall chain: " + chain)
        else:
            iptables("-N", chain)
            iptables("-A", chain, *expected[chain][-1])
        # Do not touch unrelated jumps or rules. Host is stopped during edits.
        jump = _jump(chain)
        for rule in _listed(parent):
            if "-j" in rule and rule[rule.index("-j")+1] == chain and _canonical(rule) != _canonical(jump):
                raise InstallError("Unexpected external reference to owned firewall chain")
        while iptables("-C", parent, *jump, check=False).returncode == 0:
            iptables("-D", parent, *jump)
        iptables("-F", chain)
        for rule in expected[chain]:
            iptables("-A", chain, *rule)
        iptables("-I", parent, "1", *jump)
    verify()
