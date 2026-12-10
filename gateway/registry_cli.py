"""Host-side compatibility CLI for the dynamic Gateway registry."""

import argparse
import json
import sys

from .registry import Registry, RegistryError


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["list", "add", "set-url", "enable", "disable", "remove", "ensure", "managed-disable", "rebind"])
    parser.add_argument("source_id", nargs="?")
    args = parser.parse_args(argv)
    registry = Registry()
    if args.action == "list":
        for row in registry.sources():
            print(f"{row['id']}\t{'enabled' if row['enabled'] else 'disabled'}\t"
                  f"{row['status']}\t{row['url'] or 'local'}")
        return 0
    if not args.source_id:
        parser.error("source_id is required")
    source = next((row for row in registry.sources() if row["id"] == args.source_id), None)
    try:
        if args.action == "rebind":
            # Input stays on stdin: no endpoint details in shell process args.
            raw = sys.stdin.read(16385)
            if len(raw) > 16384:
                raise RegistryError("Rebind request too large")
            try:
                payload = json.loads(raw)
            except ValueError as exc:
                raise RegistryError("Invalid rebind JSON") from exc
            if not isinstance(payload, dict) or set(payload) != {
                    "from_url", "to_url", "candidate_tools"}:
                raise RegistryError("Rebind needs from_url, to_url and candidate_tools")
            registry.rebind_source(args.source_id, payload["from_url"],
                                   payload["to_url"], payload["candidate_tools"],
                                   actor="mcp_installer")
        elif args.action == "managed-disable":
            # Require the exact managed endpoint. A CLI-generated source name must
            # never disable an unrelated source created earlier in Admin.
            url = sys.stdin.readline().rstrip("\r\n")
            if not url:
                raise RegistryError("Managed endpoint URL is required on stdin")
            if source is None:
                print(f"{args.source_id}: not registered in Gateway")
                return 0
            with registry._connect() as db:
                existing = db.execute(
                    "SELECT kind,url FROM sources WHERE id=?", (args.source_id,)
                ).fetchone()
                if existing["kind"] != "http" or existing["url"] != url:
                    raise RegistryError("Managed source ID refers to a different endpoint")
                # Keep public contracts for audit/review but prevent uninstalling
                # a container still exposed through any profile.
                granted = db.execute(
                    "SELECT COUNT(*) FROM grants g JOIN tools t ON g.tool_id=t.id "
                    "WHERE t.source_id=?", (args.source_id,)
                ).fetchone()[0]
            if granted:
                raise RegistryError(
                    f"Unassign {granted} profile grants in Admin before removing this MCP"
                )
            registry.set_source(args.source_id, enabled=False, actor="cli")
        elif args.action in {"add", "set-url", "ensure"}:
            if args.action == "add" and source is not None:
                raise RegistryError("Source already exists")
            if args.action == "set-url" and source is None:
                raise RegistryError("Unknown source")
            url = sys.stdin.readline().rstrip("\r\n")
            if not url:
                raise RegistryError("URL is required on stdin")
            if args.action == "ensure" and source is not None:
                with registry._connect() as db:
                    existing = db.execute("SELECT kind,url FROM sources WHERE id=?",
                                          (args.source_id,)).fetchone()
                if existing["kind"] != "http" or existing["url"] != url:
                    raise RegistryError("Source ID already exists with a different endpoint")
            registry.set_source(args.source_id, url=url,
                                enabled=True if args.action == "ensure" else None,
                                actor="cli")
        else:
            if source is None:
                raise RegistryError("Unknown source")
            registry.set_source(args.source_id, enabled=args.action == "enable", actor="cli")
        if args.action == "ensure":
            registry.request_refresh(args.source_id)
        print(f"{args.source_id}: {args.action} complete")
        return 0
    except RegistryError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
