import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from gateway import rest_adapter
from gateway.registry import Registry, RegistryError, RegistryAccessDenied


ORIGIN = "https://api.example.test"
TOOLS = [{
    "name": "forecast", "description": "Read forecast", "path": "/v1/forecast",
    "input_schema": {"type": "object", "additionalProperties": False,
                     "properties": {"city": {"type": "string"}}, "required": ["city"]},
    "fixed_query": {"days": 2},
}]


class HTTPGetTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.registry = Registry.provision(Path(self.temp.name) / "registry.sqlite3", private_unattended=False)

    async def test_lifecycle_and_grants(self):
        r = self.registry
        source = r.set_source("weather", kind="http-get", url=ORIGIN, http_get_tools=TOOLS)
        self.assertEqual(source["kind"], "http-get")
        self.assertEqual(source["http_get_tools"], TOOLS)
        with patch("gateway.rest_adapter.httpx.AsyncClient", side_effect=AssertionError("network")):
            await r.refresh({"weather"})
            result = await r.test_connection("weather")
            self.assertFalse(result["network_tested"])
        tool_id = "weather/forecast"
        self.assertEqual(next(t for t in r.tools() if t["id"] == tool_id)["status"], "review")
        with self.assertRaises(RegistryAccessDenied):
            await r.call(tool_id, "interactive", {"city": "Málaga"})
        r.set_tool(tool_id, {"review": True, "grants": ["interactive"]})
        real_client = httpx.AsyncClient
        requests = []
        def handler(request):
            requests.append(request)
            return httpx.Response(200, json={"temperature": 18})
        with patch("gateway.rest_adapter.httpx.AsyncClient", side_effect=lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw)):
            result = await r.call(tool_id, "interactive", {"city": "Málaga & x=1"})
            self.assertEqual(result.structured_content, {"temperature": 18})
            self.assertEqual(requests[0].method, "GET")
            self.assertEqual(requests[0].url.params["city"], "Málaga & x=1")
            self.assertEqual(requests[0].url.params["days"], "2")
            with self.assertRaises(RegistryAccessDenied):
                await r.call(tool_id, "unattended", {"city": "Málaga"})
            self.assertEqual(len(requests), 1)
        changed = copy.deepcopy(TOOLS)
        changed[0]["fixed_query"]["days"] = 3
        r.set_source("weather", http_get_tools=changed)
        await r.refresh({"weather"})
        with self.assertRaises(RegistryAccessDenied):
            await r.call(tool_id, "interactive", {"city": "Málaga"})
        source = next(s for s in r.sources() if s["id"] == "weather")
        r.delete_source("weather", expected_revision=source["revision"], confirm=True)
        self.assertFalse(any(t["source_id"] == "weather" for t in r.tools()))

    async def test_response_and_transport(self):
        real_client = httpx.AsyncClient
        for response, expected in [
            (httpx.Response(200, json=[1, 2]), {"items": [1, 2]}),
            (httpx.Response(302, headers={"Location": "https://evil.test"}), None),
            (httpx.Response(429), None),
            (httpx.Response(200, content=b"invalid"), None),
            (httpx.Response(200, content=b"x" * (rest_adapter.MAX_RESPONSE + 1)), None),
        ]:
            requests = []
            def handler(request):
                requests.append(request)
                return response
            with patch("gateway.rest_adapter.httpx.AsyncClient", side_effect=lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw)):
                if expected is None:
                    with self.assertRaises(rest_adapter.ResponseError):
                        await rest_adapter.invoke(ORIGIN, TOOLS, "forecast", {"city": "x"}, "secret")
                else:
                    result = await rest_adapter.invoke(ORIGIN, TOOLS, "forecast", {"city": "x"}, "secret")
                    self.assertEqual(result.structured_content, expected)
                self.assertEqual(len(requests), 1)
                self.assertEqual(requests[0].headers["Authorization"], "Bearer secret")
                self.assertNotIn("secret", str(requests[0].url))

    def test_invalid_declarations(self):
        for url in ["http://api.example.test", ORIGIN + "/path", ORIGIN + "?key=x"]:
            with self.assertRaises(RegistryError):
                self.registry.set_source("weather", kind="http-get", url=url, http_get_tools=TOOLS)
        for path in ["//evil.test", "/../x", "/x?y=1", "/%2f"]:
            changed = copy.deepcopy(TOOLS)
            changed[0]["path"] = path
            with self.assertRaises(rest_adapter.DefinitionError):
                rest_adapter.validate_definition(ORIGIN, changed)
        changed = copy.deepcopy(TOOLS)
        changed[0]["fixed_query"]["city"] = "x"
        with self.assertRaises(rest_adapter.DefinitionError):
            rest_adapter.validate_definition(ORIGIN, changed)
