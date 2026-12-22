"""Network-free tests for external OAuth acceptance probes."""
import importlib.util
import json
from pathlib import Path
from email.message import Message
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check-public-oauth.py"


def load():
    spec = importlib.util.spec_from_file_location("public_acceptance", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def headers(**fields):
    result = Message()
    for key, value in fields.items():
        result[key.replace("_", "-")] = value
    return result


class FakeServer:
    def __init__(self, profile_status=401, leak_admin=False, metadata_status=200,
                 challenge_origin="https://gateway.test", public_unattended=False):
        self.profile_status = profile_status
        self.leak_admin = leak_admin
        self.metadata_status = metadata_status
        self.challenge_origin = challenge_origin
        self.paths = []
        self.public_unattended = public_unattended

    def __call__(self, origin, path, *, method="GET", payload=None):
        self.paths.append((path, method))
        if '/mcp/unattended' in path and not self.public_unattended:
            return 404, headers(), b''
        if path.startswith("/.well-known/oauth-authorization-server/mcp/"):
            profile = path.rsplit("/", 1)[-1]
            resource = origin + "/mcp/" + profile
            body = json.dumps({
                "issuer": resource,
                "authorization_endpoint": resource + "/authorize",
                "token_endpoint": resource + "/token",
            }).encode()
            return self.metadata_status, headers(), body
        if path in ("/mcp/interactive/", "/mcp/unattended/"):
            assert method == "POST" and payload["method"] == "initialize"
            profile = path.split("/")[2]
            challenge = ('Bearer resource_metadata="' + self.challenge_origin +
                         '/.well-known/oauth-protected-resource/mcp/' +
                         profile + '"')
            return self.profile_status, headers(WWW_Authenticate=challenge), b""
        if path.startswith("/.well-known/oauth-protected-resource/"):
            return 200, headers(), json.dumps({
                "authorization_servers": [origin],
            }).encode()
        if path == "/admin/api/session":
            return 200 if self.leak_admin else 404, headers(), b""
        raise AssertionError("Unexpected request " + path)


class PublicAcceptanceTests(unittest.TestCase):
    def test_only_https_origin_is_accepted(self):
        m = load()
        self.assertEqual("https://gateway.test", m.validate_origin("https://gateway.test/"))
        for value in ("http://gateway.test", "https://gateway.test/mcp",
                      "https://user:pass@gateway.test", "https://gateway.test/?token=x"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                m.validate_origin(value)

    def test_correct_unauthenticated_challenge_and_private_manager(self):
        m = load()
        fake = FakeServer()
        self.assertEqual([], m.check("https://gateway.test", fake))
        self.assertEqual(
            ["/mcp/interactive/", "/mcp/unattended/"],
            [path for path, method in fake.paths if method == "POST"],
        )

    def test_unauthenticated_mcp_must_not_allow_tools(self):
        m = load()
        failures = m.check("https://gateway.test", FakeServer(profile_status=200))
        self.assertTrue(any("unauthenticated MCP HTTP 200" in item for item in failures))

    def test_private_unattended_default_and_explicit_public_opt_in(self):
        m = load()
        origin = "https://gateway.test"
        self.assertEqual([], m.check(origin, FakeServer()))
        failures = m.check(origin, FakeServer(public_unattended=True))
        self.assertTrue(any("unattended: public MCP HTTP 401" in item for item in failures))
        self.assertEqual([], m.check(origin, FakeServer(public_unattended=True), public_unattended=True))
        self.assertTrue(m.check(origin, FakeServer(), public_unattended=True))

    def test_manager_must_not_be_public(self):
        m = load()
        failures = m.check("https://gateway.test", FakeServer(leak_admin=True))
        self.assertTrue(any("Manager session API is exposed" in item for item in failures))

    def test_metadata_pointer_must_stay_same_origin(self):
        m = load()
        failures = m.check(
            "https://gateway.test",
            FakeServer(challenge_origin="https://other.example.net"),
        )
        self.assertEqual(1, len([f for f in failures if "outside origin" in f]))

    def test_oauth_issuer_and_status_are_validated(self):
        m = load()
        failures = m.check("https://gateway.test", FakeServer(metadata_status=404))
        self.assertTrue(any("OAuth metadata: HTTP 404" in item for item in failures))


if __name__ == "__main__":
    unittest.main()
