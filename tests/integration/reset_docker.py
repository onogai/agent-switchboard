#!/usr/bin/env python3
"""Reset Docker resources on the dedicated disposable integration test VM.

Never use this on a retained deployment. Keep images, build cache, host
files, credentials, firewall and AppArmor configuration.
"""
import os
import subprocess
import sys

from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from installer import host_container


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, timeout=180).splitlines()


def main():
    if os.environ.get("SWITCHBOARD_TEST_RESET_DOCKER") != "1":
        sys.exit("Explicit disposable Docker reset opt-in required")
    # Use the same local rootful Docker contract as MCP Host.
    host_container.verify_local_daemon()
    # Do not let a remote Docker context, or a different VM, be wiped.
    if subprocess.check_output(["hostname"], text=True).strip() != "lima-switchboard-test":
        sys.exit("Reset is restricted to lima-switchboard-test")
    for args, remove in (
        (("ps", "-aq"), ("rm", "-f")),
        (("volume", "ls", "-q"), ("volume", "rm")),
        (("network", "ls", "-q", "--filter", "type=custom"), ("network", "rm")),
    ):
        for resource in docker(*args):
            print("Reset:", *remove, resource, flush=True)
            docker(*remove, resource)
    if docker("ps", "-aq") or docker("volume", "ls", "-q") or docker("network", "ls", "-q", "--filter", "type=custom"):
        sys.exit("Disposable Docker reset incomplete")
    print("Disposable Docker reset complete; images and cache retained", flush=True)


if __name__ == "__main__":
    main()
