"""Physical deployment contract: no Docker daemon or application secrets."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, call
from subprocess import CompletedProcess

from installer import host_deployment as host, host_container as container
from installer.host_contract import HOST_SERVICE, HOST_IP, NETWORK, PEERS


class PhysicalDeploymentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root/"core").mkdir(mode=0o700)

    def test_inspect_distinguishes_absence_from_daemon_error(self):
        for kind, name, message in (
            ("network", NETWORK, f"Error response from daemon: network {NETWORK} not found"),
            ("network", NETWORK, f"Error response from daemon: No such network: {NETWORK}"),
            ("image", "fixture:pin", "Error response from daemon: No such image: fixture:pin"),
        ):
            with self.subTest(message=message), patch.object(
                    container, "docker", return_value=CompletedProcess([], 1, "[]", message)):
                self.assertIsNone(container.inspect(kind, name, missing=True))
                with self.assertRaises(host.InstallError):
                    container.inspect(kind, name)
        for message in ("Cannot connect to the Docker daemon",
                        "Error response from daemon: network other not found",
                        "permission denied"):
            with self.subTest(message=message), patch.object(
                    container, "docker", return_value=CompletedProcess([], 1, "", message)):
                with self.assertRaises(host.InstallError):
                    container.inspect("network", NETWORK, missing=True)

    def test_persistent_stop_intent_and_separate_state(self):
        self.assertTrue(host.desired_running(self.root))
        host.set_desired(self.root, False)
        self.assertFalse(host.desired_running(self.root))
        self.assertEqual(host.host_directory(self.root), self.root/"mcp-host")
        self.assertEqual((self.root/"host-container.json").stat().st_mode & 0o777, 0o600)
        observed = host.observe(self.root, "stopped")
        self.assertEqual(json.loads((self.root/"core"/"host-physical.json").read_text()), observed)
        self.assertFalse(observed["desired_running"])
        self.assertFalse((self.root/"mcp-host"/"host-container.json").exists())
        with patch.object(host, "stop_for_reconcile"), patch.object(container, "image") as image, \
                patch.object(container, "docker") as docker:
            self.assertEqual(host.reconcile(self.root, None)["observed"], "stopped")
            image.assert_not_called()
            docker.assert_not_called()

    def test_no_start_without_firewall(self):
        peers = {service: {"Id": service, "State": {"Running": True}}
                 for service in PEERS}
        with patch.object(container, "owned", return_value=peers), patch.object(container, "image"), \
                patch.object(container, "verify_local_daemon"), patch.object(container, "ensure_network"), \
                patch.object(host.firewall, "apply", side_effect=host.InstallError("no firewall privilege")), \
                patch.object(container, "attach_peers") as attach, patch.object(container, "docker") as docker:
            with self.assertRaises(host.InstallError):
                host.reconcile(self.root, None)
            attach.assert_not_called()
            docker.assert_not_called()
        self.assertEqual(json.loads((self.root/"core"/"host-physical.json").read_text())["observed"],
                         "unavailable")

    def test_start_requires_final_verification(self):
        peers = {service: {"Id": service, "State": {"Running": True}}
                 for service in PEERS}
        stopped = {**peers, HOST_SERVICE: {"Id": "host", "State": {"Running": False}}}
        with patch.object(container, "owned", side_effect=[peers, stopped]), patch.object(container, "image"), \
                patch.object(container, "verify_local_daemon"), patch.object(container, "ensure_network"), \
                patch.object(host.firewall, "apply"), patch.object(container, "attach_peers"), \
                patch.object(container, "verify_container"), patch.object(container, "verify_network"), \
                patch.object(container, "inspect"), patch.object(container, "verify_peer_addresses"), \
                patch.object(host, "fence"), patch.object(host.firewall, "verify", side_effect=host.InstallError("missing rule")), \
                patch.object(container, "docker") as docker:
            with self.assertRaises(host.InstallError):
                host.reconcile(self.root, lambda *args: None)
            docker.assert_not_called()

    def test_explicit_start_is_idempotent_for_verified_current_boot(self):
        row = {"Id": "host", "State": {"Running": True, "StartedAt": "boot-time"}}
        observed = host.observe(self.root, "running", boot_id="boot", started=row)
        with patch.object(container, "owned", return_value={HOST_SERVICE: row}), \
                patch.object(container, "verify_local_daemon"), patch.object(container, "image"), \
                patch.object(container, "verify_container"), patch.object(container, "verify_peer_addresses"), \
                patch.object(container, "verify_network"), patch.object(container, "inspect"), \
                patch.object(host.firewall, "verify"), patch.object(host, "reconcile") as reconcile:
            self.assertEqual("boot", host.start(self.root, None)["boot_id"])
            self.assertEqual(observed, host.last_observation(self.root))
            reconcile.assert_not_called()
            row["State"]["StartedAt"] = "different-boot"
            host.start(self.root, None)
            reconcile.assert_called_once_with(self.root, None)

    def test_network_avoids_standard_docker_pools_and_rejects_real_overlap(self):
        from installer.host_contract import SUBNET
        routes = [f"172.{n}.0.0/16" for n in range(17, 32)]
        routes += ["192.168.1.0/24", "100.64.0.0/10"]
        with patch.object(container, "inspect", side_effect=[None, {}]), \
                patch.object(container, "local_routes", return_value=routes), \
                patch.object(container, "verify_network"), patch.object(container, "docker") as docker:
            container.ensure_network(self.root, {})
            self.assertIn(SUBNET, docker.call_args.args)
        with patch.object(container, "inspect", return_value=None), \
                patch.object(container, "local_routes", return_value=routes + [SUBNET]), \
                patch.object(container, "docker") as docker:
            with self.assertRaisesRegex(host.InstallError, "conflicts"):
                container.ensure_network(self.root, {})
            docker.assert_not_called()

    def test_network_must_not_include_untrusted_peer(self):
        from installer.host_contract import SUBNET, GATEWAY, BRIDGE, OWNER_LABEL
        value = {"Driver": "bridge", "Scope": "local", "EnableIPv6": False, "Internal": False,
                 "IPAM": {"Config": [{"Subnet": SUBNET, "Gateway": GATEWAY}]},
                 "Options": {"com.docker.network.bridge.name": BRIDGE},
                 "Labels": {OWNER_LABEL: str(self.root)}, "Containers": {"trusted": {}}}
        container.verify_network(self.root, value, {"trusted"})
        value["Containers"]["intruder"] = {}
        with self.assertRaises(host.InstallError):
            container.verify_network(self.root, value, {"trusted"})
