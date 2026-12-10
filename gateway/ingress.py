"""Optional Core request policy. Docker binding and TLS termination stay external."""
from __future__ import annotations

import asyncio
from contextlib import closing
import ipaddress
import json
import os
from pathlib import Path
import sqlite3

from starlette.responses import PlainTextResponse
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware


DEFAULT_POLICY = {"require_https": False, "allowed_ips": None, "trusted_proxies": []}
DENIAL_HEADER = "X-Switchboard-Ingress-Policy"


def _networks(values, *, trusted=False):
    if not isinstance(values, list) or len(values) > 128:
        raise ValueError("Expected a list of up to 128 IP addresses or CIDR ranges")
    result = []
    for value in values:
        if not isinstance(value, str) or len(value) > 128 or "%" in value:
            raise ValueError("Invalid IP address or CIDR range")
        try:
            network = ipaddress.ip_network(value.strip(), strict=True)
        except ValueError:
            raise ValueError("Invalid IP address or CIDR range") from None
        if trusted and network.prefixlen == 0:
            raise ValueError("Trusted proxies cannot include an entire address family")
        canonical = str(network.network_address) if network.prefixlen == network.max_prefixlen else str(network)
        if canonical not in result:
            result.append(canonical)
    return result


def validate_policy(value):
    if not isinstance(value, dict) or set(value) != set(DEFAULT_POLICY):
        raise ValueError("Expected require_https, allowed_ips and trusted_proxies")
    if type(value["require_https"]) is not bool:
        raise ValueError("require_https must be a boolean")
    allowed = None if value["allowed_ips"] is None else _networks(value["allowed_ips"])
    if allowed == []:
        raise ValueError("Enter at least one allowed IP or disable IP restriction")
    return {"require_https": value["require_https"], "allowed_ips": allowed,
            "trusted_proxies": _networks(value["trusted_proxies"], trusted=True)}


def read_policy(path: Path):
    # A missing row preserves pre-existing Uvicorn proxy configuration.
    # A failed or invalid read must never silently disable configured restrictions.
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        row = db.execute("SELECT policy FROM ingress_policy WHERE id=1").fetchone()
    return validate_policy(json.loads(row[0])) if row else None


def _matches(host, networks):
    try:
        ip = ipaddress.ip_address(host)
    except (ValueError, TypeError):
        return False
    return any(ip in ipaddress.ip_network(value) for value in networks)


def _header_count(scope, name):
    return sum(key == name for key, _ in scope.get("headers", []))


async def _deny(scope, receive, send, status=403):
    if scope["type"] == "websocket":
        await send({"type": "websocket.close", "code": 1008})
    else:
        await PlainTextResponse("Ingress access denied" if status == 403 else "Ingress policy unavailable",
                                status_code=status,
                                headers={DENIAL_HEADER: "denied" if status == 403 else "unavailable"})(scope, receive, send)


class IngressMiddleware:
    """Read the shared Registry policy per request; never trust arbitrary forwarded headers.

    Only this layer applies proxy headers. Uvicorn's outer proxy handling is
    disabled so the original TCP peer is available for the trust decision.
    """
    def __init__(self, app, path):
        self.app = app
        self.path = path
        self.legacy = ProxyHeadersMiddleware(app, trusted_hosts=os.getenv("FORWARDED_ALLOW_IPS", "127.0.0.1"))

    async def __call__(self, scope, receive, send):
        if scope["type"] not in {"http", "websocket"}:
            return await self.app(scope, receive, send)
        try:
            policy = await asyncio.to_thread(read_policy, self.path)
        except (sqlite3.Error, ValueError, OSError):
            return await _deny(scope, receive, send, 503)
        if policy is None:
            return await self.legacy(scope, receive, send)

        scope = dict(scope)
        peer = (scope.get("client") or (None, 0))[0]
        trusted = _matches(peer, policy["trusted_proxies"])
        if not trusted:
            # Prevent downstream components from interpreting spoofed forwarding data.
            scope["headers"] = [(key, value) for key, value in scope.get("headers", [])
                                if key != b"forwarded" and not key.startswith(b"x-forwarded-")]
        elif ((_header_count(scope, b"x-forwarded-for") != 1 and policy["allowed_ips"] is not None)
              or (_header_count(scope, b"x-forwarded-proto") > 1)
              or (_header_count(scope, b"x-forwarded-for") > 1)):
            return await _deny(scope, receive, send)

        async def checked(effective, receive, send):
            client = (effective.get("client") or (None, 0))[0]
            if policy["require_https"] and effective.get("scheme") not in {"https", "wss"}:
                return await _deny(effective, receive, send)
            if policy["allowed_ips"] is not None:
                # A trusted proxy must supply a usable client address, not
                # silently fall back to its own address for an allowlist check.
                if trusted and client == peer:
                    return await _deny(effective, receive, send)
                if not _matches(client, policy["allowed_ips"]):
                    return await _deny(effective, receive, send)
            return await self.app(effective, receive, send)

        return await ProxyHeadersMiddleware(checked, trusted_hosts=policy["trusted_proxies"])(scope, receive, send)
