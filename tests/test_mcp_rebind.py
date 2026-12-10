"""Guarded generic MCP endpoint handoff, without touching production Docker."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from installer import mcp_installer as installer
from gateway.registry import Registry, RegistryError


OLD = "http://legacy-weather:8771/mcp"
NEW = "http://switchboard-mcp-weather:8000/mcp"
EXISTING = ["weather_current", "weather_forecast",
            "weather_alerts", "weather_history"]


def descriptor(name):
    return {"name": name, "description": "Existing tool",
            "inputSchema": {"type": "object", "properties": {}}}


class SourceRebindTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, {"GATEWAY_BOOTSTRAP_LEGACY_SOURCES": "0"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.registry = Registry.provision(Path(self.temp.name) / "registry.sqlite3", private_unattended=False)
        self.registry.set_source("weather", url=OLD)
        source = next(x for x in self.registry.sources() if x["id"] == "weather")
        # _store_discovery requires an internal database row, not the redacted API shape.
        with self.registry._connect() as db:
            row = dict(db.execute("SELECT * FROM sources WHERE id='weather'").fetchone())
        self.registry._store_discovery(row, [descriptor(n) for n in EXISTING])
        with self.registry._connect() as db:
            db.execute("UPDATE tools SET status='active' WHERE source_id='weather'")
            db.execute("INSERT INTO grants(tool_id,profile) VALUES(?,?)",
                       ("weather/weather_current", "unattended"))
        self.before = {x["upstream_name"]: (x["public_name"], x["grants"])
                       for x in self.registry.tools() if x["source_id"] == "weather"}

    def source_url(self):
        with self.registry._connect() as db:
            return db.execute("SELECT url FROM sources WHERE id='weather'").fetchone()[0]

    def test_rebind_preserves_contract_identity_and_grants_but_forces_review(self):
        result = self.registry.rebind_source(
            "weather", OLD, NEW, EXISTING + ["weather_export"])
        self.assertEqual(result["preserved_contracts"], 4)
        self.assertTrue(result["review_required"])
        self.assertEqual(self.source_url(), NEW)
        after = {x["upstream_name"]: (x["public_name"], x["grants"])
                 for x in self.registry.tools() if x["source_id"] == "weather"}
        self.assertEqual(self.before, after)
        self.assertTrue(all(x["status"] == "review" for x in self.registry.tools()
                            if x["source_id"] == "weather"))
        self.assertIsNone(self.registry.public_tool("weather_current", "unattended"))

    def test_rebind_new_tools_require_review(self):
        self.registry.rebind_source("weather", OLD, NEW,
                                    EXISTING + ["weather_export"])
        with self.registry._connect() as db:
            row = dict(db.execute(
                "SELECT * FROM sources WHERE id='weather'").fetchone())
        self.registry._store_discovery(row, [
            descriptor(n) for n in EXISTING + ["weather_export"]])
        tool = next(x for x in self.registry.tools()
                    if x["id"] == "weather/weather_export")
        self.assertEqual(tool["status"], "review")
        self.assertEqual(tool["grants"], [])

    def test_stale_url_and_missing_tool_leave_state_unchanged(self):
        for url, tools in [("http://stale:8771/mcp", EXISTING),
                           (OLD, EXISTING[:-1])]:
            with self.subTest(url=url, tools=tools):
                with self.assertRaises(RegistryError):
                    self.registry.rebind_source("weather", url, NEW, tools)
                self.assertEqual(self.source_url(), OLD)
                self.assertIsNotNone(self.registry.public_tool(
                    "weather_current", "unattended"))

    def test_rebind_is_reversible_without_deleting_grants(self):
        self.registry.rebind_source("weather", OLD, NEW, EXISTING)
        self.registry.rebind_source("weather", NEW, OLD, EXISTING)
        self.assertEqual(self.source_url(), OLD)
        after = {x["upstream_name"]: (x["public_name"], x["grants"])
                 for x in self.registry.tools() if x["source_id"] == "weather"}
        self.assertEqual(self.before, after)

    def test_source_requires_anonymous_http_and_existing_catalog(self):
        with self.assertRaisesRegex(RegistryError, "Only an existing HTTP"):
            self.registry.rebind_source("local", OLD, NEW, EXISTING)
        with self.assertRaisesRegex(RegistryError, "unique names"):
            self.registry.rebind_source("weather", OLD, NEW,
                                        ["weather_current"] * 2)


class HostInstallerRebindTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        installs = Path(self.tmp.name)
        folder = installs / "weather"
        folder.mkdir()
        self.path = folder / "metadata.json"
        self.info = {"name": "weather", "source_id": "weather",
                     "isolated_test_only": True, "endpoint": NEW,
                     "network": "gateway_private"}
        self.path.write_text(json.dumps(self.info))
        p = patch.object(installer, "INSTALLS", installs)
        p.start()
        self.addCleanup(p.stop)

    def test_candidate_rebind_sends_guarded_payload_and_records_rollback(self):
        with patch.object(installer, "require_rebind_cli"), \
             patch.object(installer, "mcp_test", return_value=EXISTING + ["weather_export"]), \
             patch.object(installer, "gateway_action", return_value="ok") as action:
            installer.rebind_mcp("weather", OLD, EXISTING, confirmed=True)
        self.assertEqual(action.call_args.args[:2], ("rebind", "weather"))
        data = json.loads(action.call_args.args[2])
        self.assertEqual(data["from_url"], OLD)
        self.assertEqual(data["to_url"], NEW)
        self.assertTrue(set(EXISTING) <= set(data["candidate_tools"]))
        stored = json.loads(self.path.read_text())
        self.assertEqual(stored["rebound_from"], OLD)
        self.assertFalse(stored["isolated_test_only"])

    def test_does_not_switch_on_missing_tools_or_without_confirm(self):
        with patch.object(installer, "require_rebind_cli"), \
             patch.object(installer, "mcp_test", return_value=["not-our-tool"]), \
             patch.object(installer, "gateway_action") as action:
            with self.assertRaisesRegex(ValueError, "--confirm"):
                installer.rebind_mcp("weather", OLD, EXISTING)
            with self.assertRaisesRegex(RuntimeError, "missing required"):
                installer.rebind_mcp("weather", OLD, EXISTING, confirmed=True)
            action.assert_not_called()

    def test_rollback_rechecks_live_original(self):
        self.info["isolated_test_only"] = False
        self.info["rebound_from"] = OLD
        self.path.write_text(json.dumps(self.info))
        with patch.object(installer, "require_rebind_cli"), \
             patch.object(installer, "mcp_test", return_value=EXISTING) as probe, \
             patch.object(installer, "gateway_action", return_value="ok") as action:
            installer.rollback_mcp("weather", confirmed=True)
        self.assertEqual(probe.call_args.kwargs["endpoint"], OLD)
        data = json.loads(action.call_args.args[2])
        self.assertEqual(data["from_url"], NEW)
        self.assertEqual(data["to_url"], OLD)
        self.assertTrue(json.loads(self.path.read_text())["isolated_test_only"])


if __name__ == "__main__":
    unittest.main()
