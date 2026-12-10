"""Core ingress policy tests: no real network or OAuth provider required."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from gateway.ingress import IngressMiddleware, validate_policy


class IngressTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "gateway.sqlite3"
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TABLE ingress_policy(id INTEGER PRIMARY KEY, policy TEXT)")
        async def endpoint(request):
            return JSONResponse({"scheme": request.url.scheme, "client": request.client.host})
        self.app = Starlette(routes=[Route("/mcp", endpoint), Route("/.well-known/oauth", endpoint)])
        self.app.add_middleware(IngressMiddleware, path=self.path)

    def save(self, https=False, allowed=None, trusted=None):
        value = validate_policy({"require_https": https, "allowed_ips": allowed,
                                 "trusted_proxies": trusted or []})
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT OR REPLACE INTO ingress_policy VALUES(1,?)", (json.dumps(value),))

    def client(self, peer="192.0.2.1", https=False):
        return TestClient(self.app, client=(peer, 12345),
                          base_url="https://testserver" if https else "http://testserver")

    def test_default_and_live_changes(self):
        with self.client() as client:
            self.assertEqual(client.get("/mcp").status_code, 200)
            self.save(https=True)
            response = client.get("/.well-known/oauth")
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.headers["x-switchboard-ingress-policy"], "denied")
            self.save()
            self.assertEqual(client.get("/mcp").status_code, 200)

    def test_untrusted_headers_cannot_bypass(self):
        self.save(https=True, allowed=["203.0.113.0/24"], trusted=["192.0.2.2"])
        headers = {"x-forwarded-proto": "https", "x-forwarded-for": "203.0.113.9"}
        with self.client() as client:
            self.assertEqual(client.get("/mcp", headers=headers).status_code, 403)
        with self.client("192.0.2.1", https=True) as client:
            self.assertEqual(client.get("/mcp", headers=headers).status_code, 403)

    def test_trusted_proxy_and_client_filter(self):
        self.save(https=True, allowed=["203.0.113.0/24"], trusted=["192.0.2.0/28"])
        with self.client() as client:
            headers = {"x-forwarded-proto": "https", "x-forwarded-for": "203.0.113.8"}
            self.assertEqual(client.get("/mcp", headers=headers).status_code, 200)
            headers["x-forwarded-for"] = "203.0.113.8, 198.51.100.4"
            self.assertEqual(client.get("/mcp", headers=headers).status_code, 403)
            self.assertEqual(client.get("/mcp", headers={"x-forwarded-proto": "https"}).status_code, 403)
            self.assertEqual(client.get("/mcp", headers=[("x-forwarded-proto", "http"), ("x-forwarded-proto", "https"), ("x-forwarded-for", "203.0.113.8")]).status_code, 403)

    def test_direct_https_ipv6(self):
        self.save(https=True, allowed=["2001:db8::/32"])
        with self.client("2001:db8::12", https=True) as client:
            self.assertEqual(client.get("/mcp").status_code, 200)

    def test_invalid_and_unavailable_policy_fail_closed(self):
        for value in [
            {"require_https": "false", "allowed_ips": None, "trusted_proxies": []},
            {"require_https": False, "allowed_ips": [], "trusted_proxies": []},
            {"require_https": False, "allowed_ips": None, "trusted_proxies": ["0.0.0.0/0"]},
            {"require_https": False, "allowed_ips": None, "trusted_proxies": ["*"]},
            {"require_https": False, "allowed_ips": ["invalid"], "trusted_proxies": []},
        ]:
            with self.assertRaises(ValueError):
                validate_policy(value)
        self.path.unlink()
        with self.client() as client:
            self.assertEqual(client.get("/mcp").status_code, 503)
