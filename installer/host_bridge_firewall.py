"""Explicit L2 bridge filter for same-bridge traffic.

Docker's routed DOCKER-USER chain alone is not a sufficient L2 boundary.
This dedicated nftables bridge table has no effect on unrelated addresses or
routed traffic. Install only while Host is stopped.
"""
import json

from .deployment_config import InstallError
from .host_contract import HOST_IP, PEERS
from .host_firewall import command

TABLE = "sb_mcp_host"
CHAIN = "forward"
OWNER = "switchboard-mcp-host-v1"


def nft(*args, check=True, input_text=None):
    return command("nft", *args, privileged=True, check=check, input_text=input_text)


def rule_texts():
    result = []
    for peer in PEERS.values():
        for port in ("8099", "8100-8999"):
            result.append(f"ip saddr {peer} ip daddr {HOST_IP} tcp dport {port} "
                          "ct state established,new ct direction original accept")
            result.append(f"ip saddr {HOST_IP} ip daddr {peer} tcp sport {port} "
                          "ct state established ct direction reply accept")
    result.extend((f"ip saddr {HOST_IP} drop", f"ip daddr {HOST_IP} drop"))
    return result


def definition():
    rules = "\n".join("        " + text for text in rule_texts())
    return f"""table bridge {TABLE} {{
    comment "{OWNER}"
    chain {CHAIN} {{
        type filter hook forward priority 10; policy accept;
{rules}
    }}
}}
"""


def _table(*, missing=False):
    result = nft("-j", "list", "table", "bridge", TABLE, check=False)
    if result.returncode:
        if missing and ("No such file" in result.stderr or "does not exist" in result.stderr):
            return None
        raise InstallError("Cannot inspect MCP Host bridge firewall")
    try:
        return json.loads(result.stdout)["nftables"]
    except (ValueError, KeyError, TypeError) as exc:
        raise InstallError("Invalid nftables bridge inspection") from exc


def _owned(rows):
    tables = [r["table"] for r in rows if "table" in r]
    return (len(tables) == 1 and tables[0].get("family") == "bridge"
            and tables[0].get("name") == TABLE and tables[0].get("comment") == OWNER)


def _match(left, right, op="=="):
    return {"match": {"op": op, "left": left, "right": right}}


def _payload(protocol, field):
    return {"payload": {"protocol": protocol, "field": field}}


def _ct(key):
    return {"ct": {"key": key}}


def expected_expressions():
    result = []
    for peer in PEERS.values():
        for port in (8099, {"range": [8100, 8999]}):
            result.append([
                _match(_payload("ip", "saddr"), peer), _match(_payload("ip", "daddr"), HOST_IP),
                _match(_payload("tcp", "dport"), port),
                _match(_ct("state"), {"set": ["established", "new"]}, "in"),
                _match(_ct("direction"), "original"), {"accept": None}])
            result.append([
                _match(_payload("ip", "saddr"), HOST_IP), _match(_payload("ip", "daddr"), peer),
                _match(_payload("tcp", "sport"), port),
                _match(_ct("state"), "established"), _match(_ct("direction"), "reply"), {"accept": None}])
    result.extend(([_match(_payload("ip", "saddr"), HOST_IP), {"drop": None}],
                   [_match(_payload("ip", "daddr"), HOST_IP), {"drop": None}]))
    return result


def _normalized(expr):
    """Normalize state-set ordering and the nft JSON relational spelling."""
    if isinstance(expr, list):
        return [_normalized(value) for value in expr]
    if not isinstance(expr, dict):
        return expr
    if "match" in expr:
        match = dict(expr["match"])
        if match.get("left") == _ct("state") and match.get("op") in ("in", "=="):
            # nft versions render bitmask states as strings, arrays or sets.
            right = match["right"]
            if isinstance(right, dict) and set(right) == {"set"}:
                right = right["set"]
            if isinstance(right, str):
                right = [right]
            if isinstance(right, list) and all(isinstance(v, str) for v in right):
                match["op"] = "in"
                match["right"] = sorted(right)
        return {"match": _normalized(match)}
    return {k: _normalized(v) for k, v in expr.items()}


def verify():
    rows = _table()
    if not _owned(rows):
        raise InstallError("Missing or unowned MCP Host bridge firewall")
    chains = [row["chain"] for row in rows if "chain" in row]
    if (len(chains) != 1 or chains[0].get("name") != CHAIN
            or chains[0].get("type") != "filter" or chains[0].get("hook") != "forward"
            or chains[0].get("prio") != 10 or chains[0].get("policy") != "accept"):
        raise InstallError("Unexpected MCP Host bridge hook")
    rules = [row["rule"] for row in rows if "rule" in row]
    if (any(rule.get("chain") != CHAIN for rule in rules)
            or [_normalized(rule["expr"]) for rule in rules] != _normalized(expected_expressions())
            or any(set(row) - {"metainfo", "table", "chain", "rule"} for row in rows)):
        raise InstallError("MCP Host bridge firewall rules differ from expected")


def apply():
    current = _table(missing=True)
    if current is not None and not _owned(current):
        raise InstallError("Refusing to overwrite an unowned nftables bridge table")
    batch = (f"delete table bridge {TABLE}\n" if current is not None else "") + definition()
    nft("-c", "-f", "-", input_text=batch)
    nft("-f", "-", input_text=batch)
    verify()
