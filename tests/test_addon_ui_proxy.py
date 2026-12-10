"""Managed UI ingress uses Manager PIN/CSRF and does not disclose add-on secrets."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from cryptography.fernet import Fernet
from starlette.testclient import TestClient

from gateway.registry import Registry
from infrastructure_admin import auth, addon_ui_adapter
from infrastructure_admin.app import AdminConfig, create_app


class ManagedUiIngressTests(unittest.TestCase):
    SECRET = "test-addon-admin-secret-" + "a" * 40
    PEPPER = "test-manager-pin-pepper-" + "p" * 40

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        key = root / "master.key"
        key.write_bytes(Fernet.generate_key())
        key.chmod(0o600)
        env = patch.dict(os.environ, {"GATEWAY_MASTER_KEY_FILE": str(key)})
        env.start()
        self.addCleanup(env.stop)
        self.db = root / "registry.sqlite3"
        admin_db = self.admin_db = root / "admin.sqlite3"
        auth.initialize(admin_db)
        auth.set_pin("123456", self.PEPPER, admin_db)
        Registry.provision(self.db, private_unattended=False).set_ui_panel(
            "telegram", "Telegram", "http://addon-telegram:8781/internal/ui", self.SECRET)
        config = AdminConfig(
            gateway_db_path=self.db, admin_db_path=admin_db,
            session_secret="s" * 40, pin_pepper=self.PEPPER,
            secure_cookie=False,
            static_dir=root,
        )
        self.client = TestClient(create_app(config))
        self.addCleanup(self.client.close)

    def login(self):
        csrf = self.client.get("/admin/api/session").json()["csrf_token"]
        response = self.client.post("/admin/api/login", json={"pin": "123456"},
                                    headers={"x-csrf-token": csrf})
        self.assertEqual(200, response.status_code)
        return self.client.get("/admin/api/session").json()["csrf_token"]

    def mock_upstream(self, handler):
        original = httpx.AsyncClient
        def client(*args, **kwargs):
            return original(*args, transport=httpx.MockTransport(handler), **kwargs)
        return patch.object(addon_ui_adapter.httpx, "AsyncClient", side_effect=client)

    def test_catalog_and_ingress_require_session(self):
        self.assertEqual(401, self.client.get("/admin/api/addon-ui").status_code)
        self.assertEqual(401, self.client.get("/admin/addon-ui/telegram/").status_code)
        self.login()
        catalog = self.client.get("/admin/api/addon-ui")
        self.assertEqual([{"instance": "telegram", "title": "Telegram"}],
                         catalog.json()["panels"])
        seen = []
        def upstream(request):
            seen.append(request)
            return httpx.Response(200, text="<h1>Telegram UI</h1>",
                                  headers={"content-type": "text/html"})
        with self.mock_upstream(upstream):
            response = self.client.get("/admin/addon-ui/telegram/")
        self.assertEqual(200, response.status_code)
        self.assertIn("Telegram UI", response.text)
        self.assertNotIn(self.SECRET, response.text)
        self.assertEqual("/internal/ui/", seen[0].url.path)
        self.assertEqual("Bearer " + self.SECRET, seen[0].headers["authorization"])
        self.assertEqual(404, self.client.get("/admin/addon-ui/unknown/").status_code)

    def test_generic_ingress_relays_manager_identity_and_query_filters(self):
        self.login()
        Registry(self.db).set_ui_panel(
            "tasks", "Queue", "http://addon-tasks:8767/internal/queue/ui", self.SECRET)
        seen = []
        def upstream(request):
            seen.append(request)
            return httpx.Response(200, json={"instances": []})
        with self.mock_upstream(upstream):
            answer = self.client.get("/admin/addon-ui/tasks/api/instances?status=ready")
            self.assertEqual(200, answer.status_code, answer.text)
        self.assertEqual("/internal/queue/ui/api/instances", seen[0].url.path)
        self.assertEqual("status=ready", seen[0].url.query.decode())
        self.assertEqual("Bearer " + self.SECRET, seen[0].headers["authorization"])
        self.assertGreaterEqual(len(seen[0].headers["x-switchboard-session-id"]), 20)
        self.assertEqual("1", seen[0].headers["x-switchboard-pin-version"])

    def test_no_pin_direct_panel_visit_and_mutation(self):
        auth.set_pin(None, self.PEPPER, self.admin_db, expected=(True, 1))
        seen = []
        def upstream(request):
            seen.append(request)
            return httpx.Response(200, json={"ok": True})
        path = "/admin/addon-ui/telegram/api/test"
        with self.mock_upstream(upstream):
            self.assertEqual(200, self.client.get(path, headers={
                "X-Switchboard-Session-ID": "spoofed", "X-Switchboard-Pin-Version": "999"}).status_code)
            session = self.client.get("/admin/api/session").json()
            self.assertFalse(session["pin_required"])
            self.assertFalse(session["authenticated"])
            self.assertEqual(400, self.client.post(path, json={}).status_code)
            headers = {"x-csrf-token": session["csrf_token"]}
            self.assertEqual(400, self.client.post(path, json={}, headers={
                **headers, "origin": "http://other.test"}).status_code)
            self.assertEqual(200, self.client.post(path, json={}, headers=headers).status_code)
            self.assertEqual(seen[0].headers["x-switchboard-session-id"],
                             seen[1].headers["x-switchboard-session-id"])
            self.assertNotEqual("spoofed", seen[0].headers["x-switchboard-session-id"])
            self.assertEqual("2", seen[0].headers["x-switchboard-pin-version"])
            auth.set_pin("654321", self.PEPPER, self.admin_db, expected=(False, 2))
            self.assertEqual(401, self.client.get(path).status_code)
            self.assertEqual(401, self.client.post(path, json={}, headers=headers).status_code)

    def test_rejects_oversized_query(self):
        self.login()
        reply = self.client.get("/admin/addon-ui/telegram/api/test?" + "a" * 2049)
        self.assertEqual(404, reply.status_code)

    def test_writes_require_manager_csrf(self):
        csrf = self.login()
        seen = []
        def upstream(request):
            seen.append(request)
            return httpx.Response(200, json={"ok": True})
        with self.mock_upstream(upstream):
            denied = self.client.post("/admin/addon-ui/telegram/api/test",
                                      json={"confirm": True})
            self.assertEqual(400, denied.status_code)
            accepted = self.client.post(
                "/admin/addon-ui/telegram/api/test",
                json={"confirm": True}, headers={"x-csrf-token": csrf})
        self.assertEqual(200, accepted.status_code)
        self.assertEqual({"confirm": True}, __import__("json").loads(seen[0].content))
        self.assertEqual("/internal/ui/api/test", seen[0].url.path)
