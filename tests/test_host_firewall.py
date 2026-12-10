"""Offline security contract tests, not evidence of live enforcement."""
import unittest
from unittest.mock import patch
from installer import host_firewall as fw
from installer.host_contract import HOST_IP, PEERS


class HostFirewallTests(unittest.TestCase):
    def test_directional_rules_and_local_routes(self):
        rules = fw.rules(("8.8.8.0/24",))
        forward = rules[fw.FORWARD_CHAIN]
        self.assertIn(["-s", HOST_IP+"/32", "-d", "8.8.8.0/24", "-j", "DROP"], forward)
        self.assertIn(["-s", HOST_IP+"/32", "-j", "DROP"], rules[fw.INPUT_CHAIN])
        self.assertEqual(["-s", HOST_IP+"/32", "-j", "DROP"], forward[-3])
        self.assertEqual(["-d", HOST_IP+"/32", "-j", "DROP"], forward[-2])
        for peer in PEERS.values():
            allowed = [r for r in forward if peer+"/32" in r and r[-1] == "ACCEPT"]
            self.assertEqual(4, len(allowed))
            for r in allowed:
                if r[:2] == ["-s", HOST_IP+"/32"]:
                    self.assertIn("REPLY", r)
                else:
                    self.assertIn("ORIGINAL", r)
        drop = next(i for i, r in enumerate(forward) if "DNAT" in r)
        self.assertTrue(all(i > drop for i, r in enumerate(forward)
                            if "--dport" in r and r[r.index("--dport")+1] in ("53", "80", "443")))

    def test_exact_verification_rejects_reordered_or_missing_rule(self):
        expected = fw.rules(())
        listed = {"FORWARD": [fw._jump(fw.FORWARD_CHAIN), ["-j", "ts-forward"], ["-j", "DOCKER-USER"]],
                  "INPUT": [fw._jump(fw.INPUT_CHAIN)], **expected}
        with patch.object(fw, "prerequisites"), patch.object(fw, "local_routes", return_value=()), \
             patch.object(fw, "_listed", side_effect=lambda name: listed[name]):
            fw.verify()
            listed["FORWARD"][0], listed["FORWARD"][1] = listed["FORWARD"][1], listed["FORWARD"][0]
            with self.assertRaises(fw.InstallError):
                fw.verify()
            listed["FORWARD"][0], listed["FORWARD"][1] = listed["FORWARD"][1], listed["FORWARD"][0]
            listed[fw.FORWARD_CHAIN] = list(reversed(expected[fw.FORWARD_CHAIN]))
            with self.assertRaises(fw.InstallError):
                fw.verify()
            listed[fw.FORWARD_CHAIN] = expected[fw.FORWARD_CHAIN]
            listed["INPUT"] = [["-j", "ACCEPT"], fw._jump(fw.INPUT_CHAIN)]
            with self.assertRaises(fw.InstallError):
                fw.verify()

    def test_canonical_iptables_output(self):
        self.assertEqual(fw._canonical(["-s", HOST_IP, "-p", "tcp", "-m", "tcp",
                                       "--ctstate", "NEW,ESTABLISHED", "-j", "ACCEPT"]),
                         fw._canonical(["-s", HOST_IP+"/32", "-m", "tcp", "-p", "tcp",
                                       "--ctstate", "ESTABLISHED,NEW", "-j", "ACCEPT"]))


    def test_private_addon_network_changes_do_not_invalidate_equivalent_rules(self):
        from types import SimpleNamespace
        import json
        rows = [{"dst": "default"}, {"dst": "172.20.0.0/16"},
                {"dst": "10.253.240.0/28"}, {"dst": "8.8.8.0/24"}]
        with patch.object(fw, "command", return_value=SimpleNamespace(stdout=json.dumps(rows))):
            self.assertEqual(fw.local_routes(), ("8.8.8.0/24",))
            self.assertIn("10.253.240.0/28", fw.local_routes(include_covered=True))
