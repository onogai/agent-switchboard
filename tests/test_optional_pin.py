"""Optional PIN, session revocation and deterministic transition races."""
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from starlette.testclient import TestClient

from gateway.registry import Registry
from infrastructure_admin import auth
from infrastructure_admin.app import AdminConfig, create_app


class OptionalPinTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root / "admin.sqlite3"
        self.pepper = "p" * 40
        auth.initialize(self.path)
        gateway = root / "gateway.sqlite3"
        Registry.provision(gateway, private_unattended=False)
        self.app = create_app(AdminConfig(
            gateway_db_path=gateway, admin_db_path=self.path,
            session_secret="s" * 40, pin_pepper=self.pepper, secure_cookie=False))
        self.client = self.enterContext(TestClient(self.app))
        self.url = "/admin/api/security/pin"
        self.protected = "/admin/api/gateway/profiles"

    def session(self, client=None):
        return (client or self.client).get("/admin/api/session").json()

    def post(self, url, data, client=None, **extra):
        client = client or self.client
        return client.post(url, json=data, headers={
            "x-csrf-token": self.session(client)["csrf_token"], **extra})

    def login(self, pin="123456"):
        return self.post("/admin/api/login", {"pin": pin})

    def test_set_change_remove_and_reenable(self):
        second = self.enterContext(TestClient(self.app))
        self.assertEqual(200, second.get(self.protected).status_code)
        initial = self.session()
        self.assertFalse(initial["pin_required"])
        self.assertFalse(initial["authenticated"])
        self.assertEqual(400, self.client.post(self.url, json={"new_pin": "123456"}).status_code)
        self.assertEqual(400, self.post(self.url, {"new_pin": "123456"}, origin="http://other.test").status_code)
        self.assertEqual(200, self.post(self.url, {"new_pin": "123456"}).status_code)
        self.assertEqual((True, 1), auth.security_state(self.path))
        self.assertEqual(401, second.get(self.protected).status_code)
        self.assertEqual(401, self.login("000000").status_code)
        self.assertEqual(200, self.login().status_code)
        old_cookie = self.client.cookies.get("infrastructure_admin_session")
        self.assertEqual(401, self.post(self.url, {"current_pin": "000000", "new_pin": "654321"}).status_code)
        self.assertEqual(200, self.post(self.url, {"current_pin": "123456", "new_pin": "654321"}).status_code)
        self.assertEqual(401, self.client.get(self.protected).status_code)
        self.assertEqual(200, self.login("654321").status_code)
        self.assertEqual(400, self.post(self.url, {"current_pin": "654321", "new_pin": None}).status_code)
        self.assertEqual(200, self.post(self.url, {"current_pin": "654321", "new_pin": None,
                                                   "confirm": True}).status_code)
        self.assertEqual((False, 3), auth.security_state(self.path))
        self.assertEqual(200, self.client.get(self.protected).status_code)
        self.assertFalse(self.session()["authenticated"])
        self.assertEqual(200, self.post(self.url, {"new_pin": "123456"}).status_code)
        self.client.cookies.clear()
        self.client.cookies.set("infrastructure_admin_session", old_cookie)
        self.assertEqual(401, self.client.get(self.protected).status_code)
        self.assertEqual((True, 4), auth.security_state(self.path))

    def test_login_does_not_adopt_new_version_after_verification(self):
        auth.set_pin("123456", self.pepper, self.path)
        verify = auth.verify_pin
        def interleave(*args, **kwargs):
            result = verify(*args, **kwargs)
            auth.set_pin("654321", self.pepper, self.path)
            return result
        with patch.object(auth, "verify_pin", side_effect=interleave):
            self.assertEqual(200, self.login().status_code)
        self.assertEqual(401, self.client.get(self.protected).status_code)

    def test_first_set_and_change_remove_reject_stale_state(self):
        set_pin = auth.set_pin
        def interleave(*args, **kwargs):
            set_pin("654321", self.pepper, self.path)
            return set_pin(*args, **kwargs)
        with patch.object(auth, "set_pin", side_effect=interleave):
            self.assertEqual(409, self.post(self.url, {"new_pin": "123456"}).status_code)
        self.assertEqual(200, self.login("654321").status_code)
        with patch.object(auth, "set_pin", side_effect=interleave):
            self.assertEqual(409, self.post(self.url, {"current_pin": "654321",
                                                       "new_pin": None, "confirm": True}).status_code)
        self.assertTrue(auth.security_state(self.path)[0])
        self.assertEqual(401, self.client.get(self.protected).status_code)

    def test_lockout_retained(self):
        auth.set_pin("123456", self.pepper, self.path)
        now = datetime.now(timezone.utc)
        for _ in range(5):
            self.assertIsNone(auth.verify_pin("000000", self.pepper, self.path, now))
        self.assertIsNone(auth.verify_pin("123456", self.pepper, self.path, now))
        self.assertEqual(1, auth.verify_pin("123456", self.pepper, self.path,
                                            now + timedelta(minutes=16)))


if __name__ == "__main__":
    unittest.main()
