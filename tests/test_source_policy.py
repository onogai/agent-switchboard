"""Discovery must treat every registered upstream by the same rules."""
import json
import tempfile
import unittest
from pathlib import Path

from gateway import source_policy
from gateway.registry import Registry


class SourcePolicyTests(unittest.TestCase):
    def test_generic_naming_and_annotation_defaults(self):
        self.assertEqual("weather_search", source_policy.public_name("weather", "search"))
        self.assertEqual("weather_search", source_policy.public_name("weather", "weather_search"))
        self.assertEqual(
            {"readOnlyHint": False, "destructiveHint": True, "openWorldHint": True},
            source_policy.annotations(None),
        )
        hints = {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False}
        self.assertEqual(hints, source_policy.annotations(hints))

    def test_effective_read_only_requires_both_contracts_and_no_destructive_hint(self):
        read = {"readOnlyHint": True}
        contradictory = {"readOnlyHint": True, "destructiveHint": True}
        for public, actual, expected in (
                (read, read, True), (read, {}, False), ({}, read, False),
                (read, contradictory, False), (contradictory, read, False),
                ({"readOnlyHint": False}, read, False)):
            with self.subTest(public=public, actual=actual):
                effective = source_policy.effective_annotations(public, actual) or {}
                self.assertEqual(expected, effective.get("readOnlyHint") is True)
                self.assertEqual(expected, source_policy.explicitly_read_only(public, actual))
                self.assertEqual(expected, source_policy.effects(effective).startswith("Retrieves"))
                row = {"annotations": json.dumps(public),
                       "observed": json.dumps({"annotations": read}),
                       "parent_observed": json.dumps({"annotations": actual})}
                self.assertEqual(expected, source_policy.row_read_only(row))

    def test_discovery_uses_upstream_annotations_and_never_implicitly_grants(self):
        with tempfile.TemporaryDirectory() as temp:
            registry = Registry.provision(Path(temp) / "registry.db", private_unattended=False)
            self.assertEqual(["switchboard"], [s["id"] for s in registry.sources()])
            for source_id in ("fixture", "wallapop", "amazon", "coches", "chollometro", "ytdlp", "telegramhub"):
                with self.subTest(source_id=source_id):
                    registry.set_source(source_id, url=f"http://{source_id}.test/mcp")
                    descriptors = [
                        {"name": "unexpected_new_tool", "inputSchema": {"type": "object"}},
                        {"name": "read_value", "inputSchema": {"type": "object"},
                         "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}},
                        {"name": "write_value", "inputSchema": {"type": "object"},
                         "annotations": {"readOnlyHint": False, "destructiveHint": True, "openWorldHint": True}},
                    ]
                    registry._store_discovery({"id": source_id}, descriptors)
                    rows = {t["upstream_name"]: t for t in registry.tools() if t["source_id"] == source_id}
                    self.assertEqual(set(rows), {d["name"] for d in descriptors})
                    for d in descriptors:
                        row = rows[d["name"]]
                        self.assertEqual("review", row["status"])
                        self.assertEqual([], row["grants"])
                        self.assertEqual(f'{source_id}_{d["name"]}', row["public_name"])
                        self.assertEqual(source_policy.annotations(d.get("annotations")), row["annotations"])
                    registry.set_tool(f"{source_id}/read_value", {"review": True, "grants": ["interactive"]})
                    # A formerly read-only operation that stops declaring its effects
                    # must not remain executable merely because of its provider name.
                    descriptors[1].pop("annotations")
                    registry._store_discovery({"id": source_id}, descriptors)
                    row = next(t for t in registry.tools() if t["id"] == f"{source_id}/read_value")
                    self.assertEqual("review", row["status"])
                    self.assertEqual(["interactive"], row["grants"])
                    self.assertIsNone(registry.public_tool(row["public_name"], "interactive"))
