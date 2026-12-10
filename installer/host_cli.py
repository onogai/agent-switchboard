"""Host-local management command; selects the owned Core container."""
import argparse
import subprocess
from . import install_cli
from .mcp_installer import gateway_container


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-root")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if not args.command:
        parser.error("Expected management command; use ./switchboard host manage --help")
    install_cli.select_state_root(args.state_root)
    return subprocess.run(["docker", "exec", "-i", gateway_container(),
                           "python", "-m", "gateway.host_cli", *args.command]).returncode


if __name__ == "__main__":
    raise SystemExit(main())
