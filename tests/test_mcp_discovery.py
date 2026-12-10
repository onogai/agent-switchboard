"""Unit tests for explicit host-side Docker MCP discovery (no Docker required)."""
import argparse
import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from installer import mcp_discovery as d
from installer import mcp_installer as m


def container(name, source, endpoint, networks=("addons",)):
    return {
        "Id": name,
        "Name": "/" + name,
        "Config": {"Labels": {
            d.ENABLED_LABEL: "true",
            d.ID_LABEL: source,
            d.ENDPOINT_LABEL: endpoint,
        }},
        "NetworkSettings": {"Networks": {key: {} for key in networks}},
    }


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.gateway = {
            "NetworkSettings": {"Networks": {"addons": {}, "default": {}}}
        }
        self.url = "http://switchboard-logging-mcp:8081/mcp"
        self.item = container("logging-mcp", "logging", self.url)

    def args(self, **kw):
        return argparse.Namespace(dry_run=False, yes=False, network=None, **kw)

    def test_no_containers_no_registration(self):
        with patch.object(d, "_read_candidates", return_value=[]),              patch.object(m, "gateway_action") as action:
            with redirect_stdout(io.StringIO()):
                d.discover_mcp(self.args(), m)
        action.assert_not_called()

    def test_dry_run_probes_but_never_registers(self):
        args = argparse.Namespace(dry_run=True, yes=False, network=None)
        with patch.object(d, "_read_candidates", return_value=[self.item]),              patch.object(d, "_get_registry_sources", return_value=set()),              patch.object(m, "gateway_inspect", return_value=self.gateway),              patch.object(m, "probe_mcp_endpoint", return_value=["tool_a"]),              patch.object(m, "gateway_action") as action:
            out = io.StringIO()
            with redirect_stdout(out):
                d.discover_mcp(args, m)
        action.assert_not_called()
        self.assertIn("Dry run: 1 new", out.getvalue())

    def test_yes_registers_new_source_once(self):
        args = argparse.Namespace(dry_run=False, yes=True, network=None)
        with patch.object(d, "_read_candidates", return_value=[self.item]),              patch.object(d, "_get_registry_sources", return_value=set()),              patch.object(m, "gateway_inspect", return_value=self.gateway),              patch.object(m, "probe_mcp_endpoint", return_value=["tool_a"]),              patch.object(m, "require_gateway_cli") as preflight,              patch.object(m, "gateway_action") as action:
            with redirect_stdout(io.StringIO()):
                d.discover_mcp(args, m)
        preflight.assert_called_once()
        action.assert_called_once_with("ensure", "logging", self.url)

    def test_registered_source_is_unchanged_and_not_probed(self):
        with patch.object(d, "_read_candidates", return_value=[self.item]),              patch.object(d, "_get_registry_sources", return_value={"logging"}),              patch.object(m, "gateway_inspect", return_value=self.gateway),              patch.object(m, "probe_mcp_endpoint") as probe,              patch.object(m, "gateway_action") as action:
            with redirect_stdout(io.StringIO()):
                d.discover_mcp(self.args(), m)
        probe.assert_not_called()
        action.assert_not_called()

    def test_duplicate_ids_are_skipped_not_overwritten(self):
        args = argparse.Namespace(dry_run=True, yes=False, network=None)
        duplicate = container("another", "logging", "http://another:8000/mcp")
        with patch.object(d, "_read_candidates", return_value=[self.item, duplicate]),              patch.object(d, "_get_registry_sources", return_value=set()),              patch.object(m, "gateway_inspect", return_value=self.gateway),              patch.object(m, "probe_mcp_endpoint", return_value=["tool_a"]),              patch.object(m, "gateway_action") as action:
            out = io.StringIO()
            with redirect_stdout(out):
                d.discover_mcp(args, m)
        self.assertIn("Duplicate source ID", out.getvalue())
        action.assert_not_called()

    def test_ambiguous_network_requires_explicit_network(self):
        item = container("logging-mcp", "logging", self.url, ("addons", "default"))
        with self.assertRaisesRegex(ValueError, "Multiple shared networks"):
            d._choose_network(item, {"addons", "default"}, None)
        self.assertEqual(d._choose_network(item, {"addons", "default"}, "addons"), "addons")

    def test_invalid_endpoint_and_source(self):
        for url in ["", "file:///socket", "http://secret@server/mcp", "http://host:bad/mcp"]:
            with self.assertRaises(ValueError, msg=url):
                d._endpoint(url)
        self.assertFalse(d.SOURCE_ID.fullmatch("bad-source"))

    def test_noninteractive_without_yes_keeps_registry_intact(self):
        args = argparse.Namespace(dry_run=False, yes=False, network=None)
        with patch.object(d, "_read_candidates", return_value=[self.item]),              patch.object(d, "_get_registry_sources", return_value=set()),              patch.object(m, "gateway_inspect", return_value=self.gateway),              patch.object(m, "probe_mcp_endpoint", return_value=["tool_a"]),              patch.object(d.sys.stdin, "isatty", return_value=False),              patch.object(m, "gateway_action") as action:
            with redirect_stdout(io.StringIO()):
                d.discover_mcp(args, m)
        action.assert_not_called()

    def test_managed_compose_advertises_source(self):
        compose = m.compose_text("my-mcp", "addons", "node server.js")
        self.assertIn("switchboard.mcp.enabled", compose)
        self.assertIn("switchboard.mcp.id", compose)
        self.assertIn("http://switchboard-mcp-my-mcp:8000/mcp", compose)


if __name__ == "__main__":
    unittest.main()
