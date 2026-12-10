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
        listed = {"DOCKER-USER": [fw._jump(fw.FORWARD_CHAIN)],
                  "INPUT": [fw._jump(fw.INPUT_CHAIN)], **expected}
        with patch.object(fw, "prerequisites"), patch.object(fw, "local_routes", return_value=()), \
             patch.object(fw, "_listed", side_effect=lambda name: listed[name]), \
             patch("installer.host_bridge_firewall.verify"):
            fw.verify()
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


    def test_nft_state_json_variants_are_equivalent_but_not_weaker(self):
        from installer import host_bridge_firewall as bridge
        actual = bridge._match(bridge._ct("state"), ["new", "established"], "in")
        expected = bridge._match(bridge._ct("state"), {"set": ["established", "new"]})
        self.assertEqual(bridge._normalized(actual), bridge._normalized(expected))
        reply = bridge._match(bridge._ct("state"), "established", "in")
        self.assertNotEqual(bridge._normalized(actual), bridge._normalized(reply))
