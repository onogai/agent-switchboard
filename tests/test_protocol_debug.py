import asyncio
import json
import unittest

from gateway.protocol_debug import ProtocolDebugMiddleware


class ProtocolDebugTests(unittest.TestCase):
    def run_request(self, enabled, streaming=False, rpc="tools/call"):
        request = {"type": "http.request", "body": json.dumps({
            "jsonrpc": "2.0", "id": 1, "method": rpc,
            "params": {"secret": "PRIVATE_PAYLOAD"}
        }).encode()}
        response = {"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"text/event-stream" if streaming else b"application/json")]}
        body = {"type": "http.response.body", "body":
                b'data: {"jsonrpc":"2.0","method":"notifications/tools/list_changed"}\n\n'
                if streaming else b'{"jsonrpc":"2.0","id":1,"result":{"secret":"PRIVATE_RESULT"}}'}
        sent = []

        async def receive():
            return request

        async def send(message):
            sent.append(message)

        async def app(scope, recv, transmit):
            self.assertEqual(await recv(), request)
            await transmit(response)
            await transmit(body)

        scope = {"type": "http", "path": "/mcp/unattended/", "method": "POST",
                 "headers": [(b"authorization", b"PRIVATE_TOKEN"),
                             (b"mcp-session-id", b"PRIVATE_SESSION")]}
        asyncio.run(ProtocolDebugMiddleware(app, lambda: enabled)(scope, receive, send))
        self.assertEqual(sent, [response, body])

    def test_disabled(self):
        with self.assertNoLogs("uvicorn.error", level="INFO"):
            self.run_request(False)

    def test_enabled_and_redacted(self):
        with self.assertLogs("uvicorn.error", level="INFO") as logs:
            self.run_request(True, streaming=True)
        output = "\n".join(logs.output)
        self.assertIn("tools/call", output)
        self.assertIn("notifications/tools/list_changed", output)
        self.assertIn("sse_end", output)
        self.assertNotIn("PRIVATE_", output)

    def test_unknown_method_not_logged(self):
        with self.assertLogs("uvicorn.error", level="INFO") as logs:
            self.run_request(True, rpc="tools/PRIVATE_SECRET")
        output = "\n".join(logs.output)
        self.assertIn("method=other", output)
        self.assertNotIn("PRIVATE_SECRET", output)

    def test_discovery_method_logged(self):
        with self.assertLogs("uvicorn.error", level="INFO") as logs:
            self.run_request(True, rpc="server/discover")
        self.assertIn("method=server/discover", "\n".join(logs.output))

    def test_json_result_not_logged(self):
        with self.assertLogs("uvicorn.error", level="INFO") as logs:
            self.run_request(True)
        self.assertNotIn("PRIVATE_RESULT", "\n".join(logs.output))
        self.assertIn("outcome=result", "\n".join(logs.output))

    def test_enable_during_open_stream(self):
        enabled = False
        sent = []

        async def receive():
            return {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)

        async def app(scope, recv, transmit):
            nonlocal enabled
            await transmit({"type": "http.response.start", "status": 200,
                            "headers": [(b"content-type", b"text/event-stream")]})
            enabled = True
            await transmit({"type": "http.response.body", "more_body": True,
                            "body": b": heartbeat\n\n"})
            await transmit({"type": "http.response.body", "more_body": True,
                            "body": b'data: {"method":\ndata: "notifications/tools/list_changed"}\n\n'})
            enabled = False
            await transmit({"type": "http.response.body",
                            "body": b'data: {"method":"notifications/resources/list_changed"}\n\n'})

        scope = {"type": "http", "path": "/mcp/unattended/", "method": "GET"}
        with self.assertLogs("uvicorn.error", level="INFO") as logs:
            asyncio.run(ProtocolDebugMiddleware(app, lambda: enabled)(scope, receive, send))
        output = "\n".join(logs.output)
        self.assertIn("sse_observed", output)
        self.assertIn("notifications/tools/list_changed", output)
        self.assertNotIn("notifications/resources/list_changed", output)
        self.assertEqual(len(sent), 4)
