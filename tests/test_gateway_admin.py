"""Manager auth, Gateway Admin API, modules and PIN revocation."""

import os
import tempfile
from unittest.mock import patch
from tests.key_fixture import key_environment
import unittest
from pathlib import Path
import httpx

from infrastructure_admin import auth
from gateway.registry import Registry
from infrastructure_admin.app import AdminConfig, create_app


class AdminTests(unittest.IsolatedAsyncioTestCase):
    def make_config(self, root, **overrides):
        values = dict(gateway_db_path=root / "gateway.sqlite3",
                      admin_db_path=root / "admin.sqlite3",
                      session_secret="s" * 40, pin_pepper="p" * 40,
                      static_dir=root, secure_cookie=False)
        values.update(overrides)
        return AdminConfig(**values)

    async def test_login_gateway_api_and_session_revocation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self.make_config(root)
            auth.initialize(config.admin_db_path)
            Registry.provision(config.gateway_db_path, private_unattended=False)
            auth.set_pin("123456", config.pin_pepper, config.admin_db_path)
            app = create_app(config)
            await app.state.registry._refresh_source(
                {"id": "switchboard", "kind": "control", "bootstrap": 1})
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                self.assertEqual(401, (await client.get("/admin/api/gateway/settings")).status_code)
                self.assertEqual(401, (await client.get("/admin/api/gateway/activity")).status_code)
                self.assertEqual(401, (await client.get("/admin/api/gateway/activity/sources")).status_code)
                self.assertEqual(401, (await client.get("/admin/api/gateway/sources")).status_code)
                initial = (await client.get("/admin/api/session")).json()
                self.assertNotIn("modules", initial)
                login = await client.post("/admin/api/login", json={"pin": "123456"},
                                          headers={"x-csrf-token": initial["csrf_token"]})
                self.assertEqual(200, login.status_code)
                csrf = login.json()["csrf_token"]
                settings_url = "/admin/api/gateway/settings"
                self.assertEqual({"protocol_debug_enabled": False},
                                 (await client.get(settings_url)).json())
                self.assertEqual(400, (await client.put(settings_url,
                    json={"protocol_debug_enabled": True})).status_code)
                self.assertEqual(400, (await client.put(settings_url,
                    json={"protocol_debug_enabled": 1}, headers={"x-csrf-token": csrf})).status_code)
                changed_settings = await client.put(settings_url,
                    json={"protocol_debug_enabled": True}, headers={"x-csrf-token": csrf})
                self.assertEqual(200, changed_settings.status_code, changed_settings.text)
                self.assertTrue(Registry(config.gateway_db_path).gateway_settings()["protocol_debug_enabled"])
                profile_url = "/admin/api/gateway/profiles/unattended"
                with key_environment():
                    self.assertEqual(400, (await client.put(profile_url,
                        json={"private_token_enabled": True})).status_code)
                    access = await client.put(profile_url, json={"private_token_enabled": True,
                        "public_oauth_enabled": False}, headers={"x-csrf-token": csrf})
                    self.assertEqual(200, access.status_code, access.text)
                    self.assertTrue(access.json()["private_token_enabled"])
                    self.assertFalse(access.json()["public_oauth_enabled"])
                    token = app.state.registry.private_profile_token("unattended")
                    self.assertNotIn(token, access.text)
                    self.assertNotIn(token, (await client.get("/admin/api/gateway/profiles")).text)
                activity = await client.get("/admin/api/gateway/activity?hours=24&source_id=knowledge")
                self.assertEqual(200, activity.status_code)
                self.assertEqual(0, activity.json()["summary"]["calls"])
                from gateway.registry import RegistryError
                with self.assertRaises(RegistryError):
                    await app.state.registry.call("knowledge/read", "unattended", {})
                activity = await client.get("/admin/api/gateway/activity?source_id=knowledge&status=error")
                self.assertEqual(1, activity.json()["summary"]["calls"])
                self.assertEqual("denied", activity.json()["events"][0]["error_kind"])
                self.assertEqual(400, (await client.get("/admin/api/gateway/activity?hours=1000")).status_code)
                from datetime import datetime, timedelta, timezone
                day_start = (datetime.now(timezone.utc) - timedelta(hours=8)).isoformat()
                overview = await client.get("/admin/api/gateway/activity/sources", params={"day_start": day_start})
                self.assertEqual(200, overview.status_code)
                self.assertIn("sources", overview.json())
                self.assertEqual(400, (await client.get("/admin/api/gateway/activity/sources")).status_code)
                sources = await client.get("/admin/api/gateway/sources")
                self.assertEqual(200, sources.status_code)
                changed = await client.put("/admin/api/gateway/sources/weather",
                                           json={"enabled": True, "url": "http://weather.test/mcp"},
                                           headers={"x-csrf-token": csrf})
                self.assertEqual(200, changed.status_code)
                rotated = await client.post("/admin/api/security/pin",
                                            json={"current_pin": "123456", "new_pin": "654321"},
                                            headers={"x-csrf-token": csrf})
                self.assertEqual(200, rotated.status_code)
                self.assertEqual(401, (await client.get("/admin/api/gateway/sources")).status_code)
            self.assertFalse((root / "queue.sqlite3").exists())

    async def test_atomic_grants_preserve_external_changes_and_report_eligibility(self):
        with tempfile.TemporaryDirectory() as directory:
            config = self.make_config(Path(directory))
            auth.initialize(config.admin_db_path)
            Registry.provision(config.gateway_db_path, private_unattended=False)
            auth.set_pin("123456", config.pin_pepper, config.admin_db_path)
            app = create_app(config)
            r = app.state.registry
            r.set_source("weather", url="http://weather.test/mcp")
            r._store_discovery({"id": "weather"}, [{
                "name": "read", "description": "Read weather",
                "inputSchema": {"type": "object"},
                "annotations": {"readOnlyHint": True},
            }])
            tool_id = "weather/read"
            original = r.set_tool(tool_id, {"review": True, "effects": "Custom effects"})
            url = "/admin/api/gateway/tools/grant"
            body = {"tool_id": tool_id, "profile_id": "interactive", "enabled": True}
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://test") as client:
                self.assertEqual(401, (await client.post(url, json=body)).status_code)
                csrf = (await client.get("/admin/api/session")).json()["csrf_token"]
                login = await client.post("/admin/api/login", json={"pin": "123456"},
                                          headers={"x-csrf-token": csrf})
                self.assertEqual(200, login.status_code)
                headers = {"x-csrf-token": login.json()["csrf_token"]}
                self.assertEqual(400, (await client.post(url, json=body)).status_code)
                self.assertEqual(400, (await client.post(url, json=dict(body, enabled="true"),
                                                        headers=headers)).status_code)
                r.set_grant(tool_id, "unattended", True, actor="external")
                self.assertEqual(200, (await client.post(url, json=body, headers=headers)).status_code)
                async def current():
                    response = await client.get("/admin/api/gateway/tools")
                    self.assertEqual(200, response.status_code)
                    return next(t for t in response.json()["tools"] if t["id"] == tool_id)
                record = await current()
                self.assertEqual(["interactive", "unattended"], record["grants"])
                self.assertEqual(record["grants"], record["executable_profiles"])
                r.set_grant(tool_id, "unattended", False, actor="external")
                self.assertEqual(200, (await client.post(url, json=dict(body, enabled=False),
                                                        headers=headers)).status_code)
                record = await current()
                self.assertEqual([], record["grants"])
                for key in ("public_name", "description", "effects", "status", "input_schema", "annotations"):
                    self.assertEqual(original[key], record[key])
                events = [e for e in r.audit() if e["action"] == "tool_grant"]
                self.assertEqual(4, len(events))
                self.assertEqual(events[0]["actor"], events[2]["actor"])
                self.assertNotIn(events[0]["actor"], ("admin", "external", ""))
                self.assertEqual("external", events[1]["actor"])
                r.set_grant(tool_id, "interactive", True)
                source = next(s for s in (await client.get("/admin/api/gateway/sources")).json()["sources"]
                              if s["id"] == "weather")
                self.assertEqual(1, source["catalog_sizes"]["interactive"]["tools"])
                r.set_profile("interactive", enabled=False)
                record = await current()
                self.assertEqual(["interactive"], record["grants"])
                self.assertEqual([], record["executable_profiles"])
                self.assertEqual(r.executable_profiles(tool_id), record["executable_profiles"])

    async def test_oauth_api_requires_auth_and_csrf_and_never_returns_secrets(self):
        with tempfile.TemporaryDirectory() as directory, key_environment():
            config = self.make_config(Path(directory))
            auth.initialize(config.admin_db_path)
            Registry.provision(config.gateway_db_path)
            auth.set_pin("123456", config.pin_pepper, config.admin_db_path)
            app = create_app(config)
            url = "/admin/api/gateway/oauth"
            value = dict(public_origin="https://mcp.fixture.test", client_id="fixture-id",
                         allowed_email="ci@fixture.test", client_secret="fixture-secret")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://test") as client:
                self.assertEqual(401, (await client.get(url)).status_code)
                self.assertEqual(401, (await client.put(url, json=value)).status_code)
                csrf = (await client.get("/admin/api/session")).json()["csrf_token"]
                login = await client.post("/admin/api/login", json={"pin": "123456"},
                                          headers={"x-csrf-token": csrf})
                self.assertEqual(200, login.status_code)
                headers = {"x-csrf-token": login.json()["csrf_token"]}
                self.assertFalse((await client.get(url)).json()["configured"])
                self.assertEqual(400, (await client.put(url, json=value)).status_code)
                saved = await client.put(url, json=value, headers=headers)
                self.assertEqual(200, saved.status_code, saved.text)
                self.assertTrue(saved.json()["configured"])
                original = app.state.registry.oauth_config()
                self.assertNotIn(original.client_secret, saved.text)
                self.assertNotIn(original.signing_key, saved.text)
                self.assertEqual(400, (await client.put(url, json={"client_id": "partial"},
                                                        headers=headers)).status_code)
                self.assertEqual(original, app.state.registry.oauth_config())
                fetched = await client.get(url)
                self.assertEqual(saved.json(), fetched.json())
                self.assertNotIn(original.client_secret, fetched.text)
                self.assertNotIn(original.signing_key, fetched.text)

    async def test_ingress_policy_requires_manager_pin_and_csrf(self):
        with tempfile.TemporaryDirectory() as directory:
            config = self.make_config(Path(directory))
            auth.initialize(config.admin_db_path)
            Registry.provision(config.gateway_db_path, private_unattended=False)
            auth.set_pin("123456", config.pin_pepper, config.admin_db_path)
            app = create_app(config)
            url = "/admin/api/security/ingress"
            policy = {"require_https": True, "allowed_ips": ["203.0.113.0/24"],
                      "trusted_proxies": ["192.0.2.8"]}
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://test") as client:
                self.assertEqual(401, (await client.get(url)).status_code)
                self.assertEqual(401, (await client.put(url, json=policy)).status_code)
                csrf = (await client.get("/admin/api/session")).json()["csrf_token"]
                login = await client.post("/admin/api/login", json={"pin": "123456"},
                                          headers={"x-csrf-token": csrf})
                self.assertEqual(200, login.status_code)
                headers = {"x-csrf-token": login.json()["csrf_token"]}
                self.assertFalse((await client.get(url)).json()["configured"])
                self.assertEqual(400, (await client.put(url, json=policy)).status_code)
                saved = await client.put(url, json=policy, headers=headers)
                self.assertEqual(200, saved.status_code, saved.text)
                self.assertEqual(policy, saved.json()["policy"])
                invalid = dict(policy, trusted_proxies=["*"])
                self.assertEqual(400, (await client.put(url, json=invalid, headers=headers)).status_code)
                self.assertEqual(policy, (await client.get(url)).json()["policy"])
                self.assertTrue((await client.get("/admin/api/session")).json()["authenticated"])
                self.assertEqual(policy, create_app(config).state.registry.ingress_policy()["policy"])

if __name__ == "__main__":
    unittest.main()
