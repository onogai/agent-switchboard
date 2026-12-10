"""Two actual VM boots, with retained state. Run via host_reboot.sh only."""
import argparse
import os
from pathlib import Path
import subprocess

import host_deployment as suite

core, host, containers = suite.core, suite.host, suite.containers
require, command = suite.require, suite.command
HOST_SERVICE = suite.HOST_SERVICE


def boot_id():
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def restore_bridge_filtering():
    # The Installer does not alter system prerequisites. The disposable VM
    # harness may restore them explicitly after proving Host did not boot.
    subprocess.run(["sudo", "-n", "modprobe", "br_netfilter"], check=True)
    subprocess.run(["sudo", "-n", "sysctl", "-w",
                    "net.bridge.bridge-nf-call-iptables=1"], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("prepare", "active-boot", "stopped-boot", "cleanup"))
    parser.add_argument("--workspace", type=Path, required=True)
    args = parser.parse_args()
    require(os.environ.get("SWITCHBOARD_TEST_HOST_DEPLOYMENT_DOCKER") == "1", "Explicit opt-in required")
    require(command("hostname").stdout.strip() == "lima-switchboard-test", "Dedicated Lima VM only")
    workspace = args.workspace.resolve()
    require(workspace.parent == Path.home() and workspace.name.startswith("sb-host-reboot."),
            "Unexpected disposable workspace")
    containers.verify_local_daemon()
    core.select_state_root(str(workspace / "state"))
    core.USER_ENV = workspace / "unused-bootstrap.env"
    marker = workspace / "boot-id"
    if args.phase == "cleanup":
        if core.STATE.exists() and containers.owned(core.STATE):
            suite.physical_stop()
            core.run("--profile", "host-managed", "down", "-v")
        require(not containers.docker("ps", "-aq").stdout.strip(), "Containers remain; retain firewall")
        suite.cleanup_firewall()
        containers.docker("network", "rm", suite.NETWORK, check=False)
        return
    if args.phase == "prepare":
        require(not marker.exists(), "Use a fresh reboot workspace")
        require(not containers.docker("ps", "-aq").stdout.strip(), "Docker must be empty")
        require(not containers.docker("volume", "ls", "-q").stdout.strip(), "Docker volumes must be empty")
        restore_bridge_filtering()
        containers.build_image(core.ROOT, workspace / "host")
        core.install()
        suite.runtime("passive")
        suite.lifecycle("enable")
        suite.git_version("rebootfixture", suite.GIT_FIXTURE_V1, "http", "install")
        suite.grant("rebootfixture")
        suite.call_tool("rebootfixture", "v1:1")
        suite.network_checks()
        marker.write_text(boot_id())
        print("PASS: retained active Host ready for actual VM reboot", flush=True)
        return
    require(marker.read_text() != boot_id(), "VM boot ID did not change")
    row = containers.owned(core.STATE)[HOST_SERVICE]
    require(not row["State"]["Running"], "Host auto-started before trusted reconciliation")
    require(host.desired_running(core.STATE) == (args.phase == "active-boot"), "Physical intent lost")
    restore_bridge_filtering()
    core.start_services()
    if args.phase == "active-boot":
        require(host.status(core.STATE)["observed"] == "running", "Active intent not restored")
        suite.runtime("active")
        suite.wait_gate("rebootfixture")
        suite.call_tool("rebootfixture", "v1:2")
        suite.network_checks()
        suite.physical_stop()
        require(suite.manage("runtime-status")["activation_requested"], "Logical intent lost")
        marker.write_text(boot_id())
        print("PASS: active VM reboot reconciled with firewall, state and grants; ready for stopped boot", flush=True)
    else:
        require(host.status(core.STATE)["observed"] == "stopped", "Stopped intent lost after VM reboot")
        require(suite.manage("runtime-status")["activation_requested"], "Logical intent lost")
        suite.physical_start()
        suite.runtime("active")
        suite.wait_gate("rebootfixture")
        suite.call_tool("rebootfixture", "v1:3")
        suite.network_checks()
        print("PASS: stopped VM reboot preserved intent and explicit start restored state/grants", flush=True)


if __name__ == "__main__":
    main()
