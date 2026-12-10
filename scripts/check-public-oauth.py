#!/usr/bin/env python3
"""Read-only external OAuth/MCP transport acceptance probe.

Run from outside the new server: python3 scripts/check-public-oauth.py https://mcp.example.net
No access token, cookies, secret, Google account or production state required.
This checks public TLS/discovery and unauthenticated challenge handling only.
A real Google login and authenticated MCP invocation remain manual tests.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler


INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-11-25",
        "capabilities": {},
        "clientInfo": {"name": "switchboard-acceptance", "version": "1"},
    },
}


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def validate_origin(value: str) -> str:
    parsed = urlsplit(value)
    if (parsed.scheme != "https" or not parsed.hostname
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path not in ("", "/") or parsed.port == 0):
        raise ValueError("Supply only a public HTTPS origin, without path or credentials")
    return urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))


def request(origin: str, path: str, *, method="GET", payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"Accept": "application/json, text/event-stream",
               "User-Agent": "switchboard-acceptance/1"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = Request(origin + path, data=data, headers=headers, method=method)
    opener = build_opener(NoRedirects())
    try:
        with opener.open(req, timeout=10) as response:
            return response.status, response.headers, response.read(32768)
    except HTTPError as error:
        try:
            return error.code, error.headers, error.read(32768)
        finally:
            error.close()


def check(origin: str, probe=request, *, public_unattended=False) -> list[str]:
    """Return failure messages; do not print returned URLs or HTTP bodies."""
    failures = []
    for profile in ("interactive", "unattended"):
        path = f"/mcp/{profile}/"
        try:
            if profile == "unattended" and not public_unattended:
                for metadata_kind in ("oauth-authorization-server", "oauth-protected-resource"):
                    status, _, _ = probe(origin, "/.well-known/" + metadata_kind + "/mcp/" + profile)
                    if status != 404:
                        failures.append(f"{profile}: public {metadata_kind}: HTTP {status}, expected 404")
                status, _, _ = probe(origin, path, method="POST", payload=INIT)
                if status != 404:
                    failures.append(f"{profile}: public MCP HTTP {status}, expected 404")
                else:
                    print("PASS: unattended public MCP disabled")
                continue
            status, _, raw = probe(origin, "/.well-known/oauth-authorization-server/mcp/" + profile)
            if status != 200:
                failures.append(f"{profile}: OAuth metadata: HTTP {status}, expected 200")
            else:
                metadata = json.loads(raw)
                if metadata.get("issuer", "").rstrip("/") != origin + "/mcp/" + profile:
                    failures.append(f"{profile}: OAuth issuer does not match profile origin")
                elif not metadata.get("authorization_endpoint") or not metadata.get("token_endpoint"):
                    failures.append(f"{profile}: OAuth metadata missing authorization or token endpoint")
                else:
                    print(f"PASS: {profile} public HTTPS and OAuth metadata")
            status, headers, _ = probe(origin, path, method="POST", payload=INIT)
            if status != 401:
                failures.append(f"{profile}: unauthenticated MCP HTTP {status} (expected 401)")
                continue
            challenge = headers.get("WWW-Authenticate", "")
            if not challenge.lower().startswith("bearer"):
                failures.append(f"{profile}: missing Bearer WWW-Authenticate challenge")
                continue
            # RFC 9728 recommends a resource_metadata pointer. If the
            # provider omits it, clients may discover the standard fallback.
            pointers = re.findall(r'resource_metadata="([^"]+)"', challenge, re.I)
            if pointers:
                pointer = urlsplit(pointers[0])
                if (pointer.scheme != "https" or
                        urlunsplit((pointer.scheme, pointer.netloc, "", "", "")) != origin):
                    failures.append(f"{profile}: resource metadata points outside origin")
                    continue
                metadata_path = pointer.path + ("?" + pointer.query if pointer.query else "")
                meta_status, _, meta_body = probe(origin, metadata_path)
                if meta_status != 200:
                    failures.append(f"{profile}: protected-resource metadata HTTP {meta_status}")
                    continue
                resource_metadata = json.loads(meta_body)
                if not resource_metadata.get("authorization_servers"):
                    failures.append(f"{profile}: protected-resource metadata lacks authorization_servers")
                    continue
            else:
                print(f"WARN: {profile} challenge lacks resource_metadata pointer; client fallback required")
            print(f"PASS: {profile} MCP enforces OAuth Bearer challenge")
        except (URLError, ValueError, OSError, json.JSONDecodeError) as exc:
            failures.append(f"{profile}: {type(exc).__name__}")

    try:
        status, headers, _ = probe(origin, "/admin/api/session")
        # A Manager JSON response of 200 would mean the private API is
        # unexpectedly exposed through the public MCP reverse proxy.
        if status == 200:
            failures.append("Manager session API is exposed on public MCP origin")
        elif status in (301, 302, 303, 307, 308):
            print("WARN: public Manager path redirects; verify its destination is private")
        else:
            print("PASS: public MCP origin does not expose Manager session API")
    except (URLError, ValueError, OSError) as exc:
        failures.append(f"Manager exposure: {type(exc).__name__}")

    return failures


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("origin", help="Public HTTPS origin, e.g. https://mcp.example.net")
    parser.add_argument("--public-unattended", action="store_true",
                        help="Expect explicitly enabled public OAuth on unattended (legacy/opt-in deployments)")
    args = parser.parse_args()
    try:
        origin = validate_origin(args.origin)
        failures = check(origin, public_unattended=args.public_unattended)
    except ValueError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 2
    for failure in failures:
        print("FAIL: " + failure)
    if failures:
        print("FAIL: external unauthenticated transport acceptance")
        return 1
    print("PASS: external unauthenticated transport acceptance")
    print("NEXT: Test real Google browser login and authenticated tools/list + tools/call")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
