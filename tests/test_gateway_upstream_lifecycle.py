"""Upstream display names, safe deletion, and persistence."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from gateway.registry import Registry, RegistryConflict, RegistryError
from infrastructure_admin.app import AdminConfig, create_app
from infrastructure_admin.auth import initialize, set_pin


def forecast_tool():
    return {
        "name": "forecast", "description": "Weather forecast",
        "inputSchema": {
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
        },
    }


class UpstreamLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "gateway.sqlite3"
        self.env = patch.dict(os.environ, {
            "GATEWAY_BOOTSTRAP_LEGACY_SOURCES": "0",
            "GATEWAY_MINIMAL_LOCAL_TOOLS": "1",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.r = Registry.provision(self.db_path, private_unattended=False)

    def make_source(self):
        self.r.set_source("weather", url="http://weather.test/mcp", label="Weather API")
        with self.r._connect() as db:
            source = dict(db.execute("SELECT * FROM sources WHERE id='weather'").fetchone())
        self.r._store_discovery(source, [forecast_tool()])
        return source

    def test_source_enabled_is_a_real_boolean(self):
        self.make_source()
        source = next(s for s in self.r.sources() if s["id"] == "weather")
        self.assertIs(type(source["enabled"]), bool)
        self.assertIs(source["enabled"], True)
        self.assertIs(type(self.r.tools()[0]["source_enabled"]), bool)

        renamed = self.r.set_source(
            "weather", label="Weather renamed", enabled=source["enabled"]
        )
        self.assertEqual("Weather renamed", renamed["label"])
        self.assertIs(renamed["enabled"], True)

        disabled = self.r.set_source("weather", enabled=False)
        self.assertIs(disabled["enabled"], False)
        disabled_source = next(s for s in self.r.sources() if s["id"] == "weather")
        self.assertIs(disabled_source["enabled"], False)
        self.assertIs(type(disabled_source["enabled"]), bool)

    def test_rename_changes_only_display_name_and_not_contracts_or_grants(self):
        self.make_source()
        self.r.set_tool("weather/forecast", {"review": True, "grants": ["interactive"]})
        self.r.take_refresh_requests()
        before = next(s for s in self.r.sources() if s["id"] == "weather")
        changed = self.r.set_source("weather", label="Forecasts")
        self.assertEqual("Forecasts", changed["label"])
        self.assertEqual(before["revision"], changed["revision"])
        self.assertEqual(before["checked_at"], changed["checked_at"])
        self.assertEqual("online", changed["status"])
        self.assertFalse(self.r.take_refresh_requests())
        tool = next(t for t in self.r.tools() if t["id"] == "weather/forecast")
        self.assertEqual("weather_forecast", tool["public_name"])
        self.assertEqual("active", tool["status"])
        self.assertEqual(["interactive"], tool["grants"])
        with self.assertRaisesRegex(RegistryError, "1–100"):
            self.r.set_source("weather", label="   ")
        self.assertEqual("Forecasts", next(s for s in self.r.sources()
                                         if s["id"] == "weather")["label"])

    def test_delete_removes_tools_variants_and_grants_atomically(self):
        self.make_source()
        self.r.set_tool("weather/forecast", {"review": True, "grants": ["interactive"]})
        variant = self.r.create_variant(
            "weather/forecast", public_name="weather_madrid", description="Madrid",
            input_schema={"type": "object", "properties": {}}, fixed_args={"city": "Madrid"},
        )
        self.r.set_tool(variant["id"], {"grants": ["unattended"]})
        saved = next(s for s in self.r.sources() if s["id"] == "weather")
        with self.assertRaises(RegistryConflict):
            self.r.delete_source("weather", expected_revision=saved["revision"] + 1, confirm=True)
        self.assertEqual(2, len([t for t in self.r.tools() if t["source_id"] == "weather"]))
        with self.assertRaises(RegistryError):
            self.r.delete_source("weather", expected_revision=saved["revision"], confirm=False)
        outcome = self.r.delete_source("weather",
                                       expected_revision=saved["revision"], confirm=True)
        self.assertEqual(2, outcome["tools_removed"])
        self.assertEqual(2, outcome["grants_removed"])
        self.assertFalse(any(s["id"] == "weather" for s in self.r.sources()))
        self.assertFalse(any(t["source_id"] == "weather" for t in self.r.tools()))
        with self.r._connect() as db:
            self.assertEqual(0, db.execute(
                "SELECT COUNT(*) FROM grants WHERE tool_id LIKE 'weather/%'"
            ).fetchone()[0])
        self.assertIn(("source_delete", "weather"),
                      [(event["action"], event["target"]) for event in self.r.audit()])

    def test_legacy_grants_without_foreign_key_cascade_are_removed(self):
        self.make_source()
        # Some historic databases have grants tables without a FOREIGN KEY.
        with self.r._connect() as db:
            db.execute("DROP TABLE grants")
            db.execute(
                "CREATE TABLE grants (tool_id TEXT NOT NULL, profile TEXT NOT NULL, "
                "PRIMARY KEY(tool_id, profile))"
            )
            db.execute("INSERT INTO grants VALUES (?, ?)",
                       ("weather/forecast", "interactive"))
        version = next(s for s in self.r.sources() if s["id"] == "weather")["revision"]
        outcome = self.r.delete_source("weather",
                                       expected_revision=version, confirm=True)
        self.assertEqual(1, outcome["grants_removed"])
        with self.r._connect() as db:
            self.assertEqual(0, db.execute("SELECT COUNT(*) FROM grants").fetchone()[0])

    def test_builtins_cannot_be_deleted_or_renamed(self):
        for source in ("switchboard",):
            item = next(s for s in self.r.sources() if s["id"] == source)
            with self.assertRaisesRegex(RegistryError, "Built-in"):
                self.r.delete_source(source, expected_revision=item["revision"], confirm=True)
            with self.assertRaisesRegex(RegistryError, "Built-in"):
                self.r.set_source(source, label="New identity")
        self.assertEqual({"switchboard"}, {s["id"] for s in self.r.sources()})
        self.assertFalse(any(s["id"] == "local" for s in self.r.sources()))

    def test_deleted_source_stays_deleted_until_explicit_registration(self):
        self.make_source()
        row = next(s for s in self.r.sources() if s["id"] == "weather")
        self.r.delete_source("weather", expected_revision=row["revision"], confirm=True)
        restarted = Registry(self.db_path)
        self.assertFalse(any(s["id"] == "weather" for s in restarted.sources()))
        restarted.set_source("weather", url="http://weather.test/mcp")
        self.assertTrue(any(s["id"] == "weather" for s in Registry(self.db_path).sources()))


class UpstreamAdminAPITests(unittest.IsolatedAsyncioTestCase):
    async def test_delete_requires_auth_csrf_revision_and_confirmation(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = AdminConfig(
                gateway_db_path=root / "gateway.sqlite3",
                admin_db_path=root / "admin.sqlite3",
                session_secret="s" * 40, pin_pepper="p" * 40,
                static_dir=root, secure_cookie=False,
            )
            with patch.dict(os.environ, {
                "GATEWAY_BOOTSTRAP_LEGACY_SOURCES": "0",
                "GATEWAY_MINIMAL_LOCAL_TOOLS": "1",
            }):
                initialize(config.admin_db_path)
                Registry.provision(config.gateway_db_path, private_unattended=False)
                set_pin("123456", config.pin_pepper, config.admin_db_path)
                app = create_app(config)
                source = app.state.registry.set_source(
                    "demo", url="http://demo.test/mcp", label="Demo")
                url = "/admin/api/gateway/sources/demo/delete"
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://testserver",
                ) as client:
                    self.assertEqual(401, (await client.post(
                        url, json={"expected_revision": source["revision"],
                                   "confirm": True})).status_code)
                    session = (await client.get("/admin/api/session")).json()
                    login = await client.post(
                        "/admin/api/login",
                        headers={"x-csrf-token": session["csrf_token"]},
                        json={"pin": "123456"},
                    )
                    self.assertEqual(200, login.status_code)
                    self.assertEqual(400, (await client.post(
                        url, json={"expected_revision": source["revision"],
                                   "confirm": True})).status_code)
                    headers = {"x-csrf-token": login.json()["csrf_token"]}
                    rename = await client.put(
                        "/admin/api/gateway/sources/demo",
                        headers=headers, json={"label": "Demo renamed"},
                    )
                    self.assertEqual(200, rename.status_code, rename.text)
                    self.assertEqual("Demo renamed", rename.json()["label"])
                    self.assertIs(rename.json()["enabled"], True)
                    # Exact UI round trip: GET boolean -> configure -> PUT
                    # unchanged enabled + new display name.
                    source_get = (await client.get(
                        "/admin/api/gateway/sources"
                    )).json()["sources"]
                    existing = next(s for s in source_get if s["id"] == "demo")
                    self.assertIs(existing["enabled"], True)
                    roundtrip = await client.put(
                        "/admin/api/gateway/sources/demo", headers=headers,
                        json={"enabled": existing["enabled"], "label": "YouTube"}
                    )
                    self.assertEqual(200, roundtrip.status_code, roundtrip.text)
                    self.assertEqual("YouTube", roundtrip.json()["label"])
                    self.assertIs(roundtrip.json()["enabled"], True)
                    self.assertEqual(source["revision"], rename.json()["revision"])
                    refused = await client.post(
                        url, headers=headers,
                        json={"expected_revision": source["revision"]},
                    )
                    self.assertEqual(400, refused.status_code)
                    conflict = await client.post(
                        url, headers=headers,
                        json={"expected_revision": source["revision"] + 1,
                              "confirm": True},
                    )
                    self.assertEqual(409, conflict.status_code)
                    deleted = await client.post(
                        url, headers=headers,
                        json={"expected_revision": source["revision"],
                              "confirm": True},
                    )
                    self.assertEqual(200, deleted.status_code, deleted.text)
                    self.assertTrue(deleted.json()["deleted"])
                    names = [item["id"] for item in
                             (await client.get("/admin/api/gateway/sources")).json()["sources"]]
                    self.assertNotIn("demo", names)

                    builtins = (await client.get("/admin/api/gateway/sources")).json()["sources"]
                    built_in = next(item for item in builtins if item["id"] == "switchboard")
                    denied = await client.post(
                        "/admin/api/gateway/sources/switchboard/delete",
                        headers=headers,
                        json={"expected_revision": built_in["revision"], "confirm": True},
                    )
                    self.assertEqual(400, denied.status_code)

if __name__ == "__main__":
    unittest.main()
