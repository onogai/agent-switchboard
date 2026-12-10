"""Trusted host-local CLI. Invoke only through Docker exec into selected Core.

No network listener, no separate Host installation path. Human decisions
require the exact digest from a separately inspected immutable plan.
"""
import argparse
import asyncio
import json
import sys

from .host_management import HostManagement
from .host_backend import HostError, HostBackend
from . import host_deployments as hd
from httpx import HTTPError
from .registry import Registry, RegistryError


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("recipes")
    commands.add_parser("installed")
    commands.add_parser("operations")
    commands.add_parser("runtime-status")
    commands.add_parser("physical-fence", help="Installer-only: close hosted deployment gates")
    commands.add_parser("physical-ready", help="Installer-only: check passive boot hold")
    lifecycle = commands.add_parser("lifecycle")
    lifecycle.add_argument("transition", choices=["enable", "disable", "start", "stop", "restart"])
    lifecycle.add_argument("target", nargs="?")
    for action in ("logs", "inspect-installation"):
        command = commands.add_parser(action)
        command.add_argument("target")
    put = commands.add_parser("recipe-put")
    put.add_argument("recipe_id")
    delete = commands.add_parser("recipe-delete")
    delete.add_argument("recipe_id")
    request = commands.add_parser("request")
    request.add_argument("operation", choices=["install", "update", "uninstall"])
    request.add_argument("target")
    request.add_argument("--recipe")
    inspect = commands.add_parser("inspect")
    inspect.add_argument("operation_id")
    for action in ("approve", "reject"):
        decision = commands.add_parser(action)
        decision.add_argument("operation_id")
        decision.add_argument("--digest", required=True)
    args = parser.parse_args(argv)
    service = HostManagement(Registry())
    try:
        if args.action == "recipe-put":
            raw = sys.stdin.read(150001)
            if len(raw) > 150000:
                raise ValueError("Recipe too large")
            result = service.put_recipe(args.recipe_id, json.loads(raw))
        elif args.action == "recipe-delete":
            result = service.delete_recipe(args.recipe_id)
        elif args.action == "request":
            result = service.create_request(args.operation, args.target, args.recipe)
        elif args.action == "inspect":
            result = service.operation(args.operation_id)
        elif args.action in ("approve", "reject"):
            result = service.decide_human(args.operation_id, args.digest,
                                          approve=args.action == "approve", actor="local-operator")
        elif args.action == "physical-fence":
            for row in hd.list_deployments(service.registry._connect):
                hd.close_gate(service.registry._connect, row["source_id"])
            result = {"gated": True}
        elif args.action == "physical-ready":
            value = asyncio.run(HostBackend().status())
            if (value["runtime"].get("phase") != "passive" or value["busy"]
                    or any(row.get("process", {}).get("status") != "stopped" for row in value["installations"])):
                raise HostError("Managed Host has not reached passive boot hold")
            result = {"passive": True}
        elif args.action == "runtime-status":
            result = asyncio.run(service.runtime_status())
        elif args.action == "lifecycle":
            result = service.request_lifecycle(args.transition, args.target)
        elif args.action == "logs":
            result = asyncio.run(service.logs(args.target))
        elif args.action == "inspect-installation":
            result = service.inspect_installation(args.target)
        elif args.action == "recipes":
            result = service.list_recipes()
        elif args.action == "operations":
            result = service.operations()
        else:
            result = service.installed()
        print(json.dumps(result, indent=2))
        return 0
    except (ValueError, RegistryError, OSError, HostError, HTTPError, TimeoutError) as exc:
        print(f"Host management: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
