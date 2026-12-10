"""Trusted host-local physical and management commands."""
import argparse
import json
import subprocess
import sys
from . import install_cli, host_deployment, host_container
from .deployment_config import InstallError
from .mcp_installer import gateway_container


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-root")
    parser.add_argument("action", choices=["start", "stop", "status", "build", "manage"])
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    try:
        install_cli.select_state_root(args.state_root)
        if args.action == "manage":
            if not args.command:
                parser.error("Expected management command; use ./switchboard host manage --help")
            return subprocess.run(["docker", "exec", "-i", gateway_container(),
                                   "python", "-m", "gateway.host_cli", *args.command]).returncode
        if args.action == "build":
            if len(args.command) != 1:
                parser.error("Expected exact Host Git checkout path")
            print(host_container.build_image(install_cli.ROOT, args.command[0]))
            return 0
        if args.command:
            parser.error("Unexpected arguments")
        install_cli.initialized()
        root = install_cli.STATE
        with host_deployment.lifecycle_lock(root):
            if args.action == "start":
                host_deployment.set_desired(root, True)
                value = host_deployment.reconcile(root, install_cli.run)
            elif args.action == "stop":
                host_deployment.stop_for_reconcile(root, explicit=True)
                value = host_deployment.status(root)
            else:
                value = host_deployment.status(root)
        print(json.dumps(value, indent=2))
        return 0
    except (InstallError, OSError, ValueError, subprocess.SubprocessError) as exc:
        print("MCP Host: " + str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
