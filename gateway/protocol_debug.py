"""Opt-in MCP transport diagnostics. Never log message payloads."""
import hashlib
import json
import logging
import re
import time
import uuid

log = logging.getLogger("uvicorn.error")
_LIMIT = 65536
_METHODS = frozenset("""
initialize server/discover subscriptions/listen ping tools/list tools/call resources/list resources/read
resources/templates/list resources/subscribe resources/unsubscribe prompts/list
prompts/get logging/setLevel sampling/createMessage elicitation/create roots/list
completion/complete tasks/get tasks/list tasks/result tasks/cancel
notifications/initialized notifications/cancelled notifications/progress
notifications/message notifications/tools/list_changed notifications/resources/list_changed
notifications/resources/updated notifications/prompts/list_changed
notifications/roots/list_changed notifications/tasks/status
""".split())


def _header(headers, name):
    return next((v for k, v in headers if k.lower() == name), b"")


def _session(headers):
    value = _header(headers, b"mcp-session-id")
    return hashlib.sha256(value).hexdigest()[:12] if value else "-"


class ProtocolDebugMiddleware:
    def __init__(self, app, enabled, refresh=None):
        self.app = app
        self.refresh = refresh
        self.enabled = enabled  # synchronous, cheap predicate

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        match = re.fullmatch(r"/mcp/(interactive|unattended|profiles/[a-zA-Z0-9_-]+)/?", path)
        if scope["type"] != "http" or not match:
            return await self.app(scope, receive, send)
        if self.refresh is not None:
            await self.refresh()
        profile = match.group(1)
        request_id = uuid.uuid4().hex[:12]
        session = _session(scope.get("headers", []))
        started = time.monotonic()
        method = scope.get("method", "")
        status = 0
        streaming = False
        opened = False
        incoming = bytearray()
        outgoing = bytearray()
        in_overflow = out_overflow = False
        event_data = bytearray()
        event_overflow = False

        def active():
            try:
                return bool(self.enabled())
            except Exception:
                return False

        def emit(event, **fields):
            if active():
                log.info("mcp_debug profile=%s request=%s session=%s event=%s %s",
                         profile, request_id, session, event,
                         " ".join(f"{k}={v}" for k, v in fields.items()))

        def inspect(data, direction):
            try:
                value = json.loads(data)
            except (ValueError, UnicodeError, RecursionError):
                return
            for item in value if isinstance(value, list) else [value]:
                if not isinstance(item, dict):
                    continue
                rpc = item.get("method")
                if isinstance(rpc, str):
                    safe = rpc if rpc in _METHODS else "other"
                    emit("notification" if "id" not in item else "rpc",
                         direction=direction, method=safe)
                if direction == "in" and rpc == "initialize":
                    params = item.get("params")
                    version = params.get("protocolVersion") if isinstance(params, dict) else None
                    emit("initialize_request", version=version if isinstance(version, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", version) else "other")
                if direction == "out" and "id" in item and rpc is None:
                    error = item.get("error")
                    if isinstance(error, dict):
                        code = error.get("code")
                        emit("rpc_response", outcome="error", code=code if type(code) is int and -2147483648 <= code <= 2147483647 else "other")
                    elif "result" in item:
                        emit("rpc_response", outcome="result")
                result = item.get("result")
                if direction == "out" and isinstance(result, dict):
                    caps = result.get("capabilities")
                    version = result.get("protocolVersion")
                    if isinstance(caps, dict) and isinstance(version, str):
                        tools = caps.get("tools")
                        emit("initialize_response",
                             version=version if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", version) else "other",
                             list_changed=isinstance(tools, dict) and tools.get("listChanged") is True)

        def append(buf, data):
            if len(buf) + len(data) > _LIMIT:
                buf.clear()
                return False
            buf.extend(data)
            return True

        async def observed_receive():
            nonlocal in_overflow
            message = await receive()
            if message["type"] == "http.request":
                if self.refresh is not None:
                    await self.refresh()
                if active() and not in_overflow:
                    in_overflow = not append(incoming, message.get("body", b""))
                    if not message.get("more_body", False) and not in_overflow:
                        inspect(incoming, "in")
                        incoming.clear()
                else:
                    incoming.clear()
                    in_overflow = True
            return message

        async def observed_send(message):
            nonlocal status, streaming, session, opened, out_overflow, event_overflow
            await send(message)
            if self.refresh is not None:
                await self.refresh()
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = message.get("headers", [])
                new_session = _session(headers)
                if new_session != "-":
                    session = new_session
                streaming = b"text/event-stream" in _header(headers, b"content-type").lower()
                emit("response_start", status=status, sse=streaming)
            elif message["type"] == "http.response.body":
                if not active():
                    outgoing.clear()
                    event_data.clear()
                    event_overflow = True
                    out_overflow = True
                    opened = False
                    return
                if streaming and not opened:
                    emit("sse_observed")
                    opened = True
                data = message.get("body", b"")
                if streaming:
                    # Assemble SSE data fields until the blank event delimiter.
                    # Discard oversized or partially observed events.
                    for part in data.splitlines(keepends=True):
                        if not out_overflow:
                            out_overflow = not append(outgoing, part)
                        if part.endswith(b"\n"):
                            if out_overflow:
                                event_overflow = True
                            else:
                                line = bytes(outgoing).rstrip(b"\r\n")
                                if not line:
                                    if event_data and not event_overflow:
                                        inspect(event_data, "out")
                                    event_data.clear()
                                    event_overflow = False
                                elif line.startswith(b"data:") and not event_overflow:
                                    field = line[5:]
                                    if field.startswith(b" "):
                                        field = field[1:]
                                    event_overflow = not append(event_data, field + b"\n")
                            outgoing.clear()
                            out_overflow = False
                elif not out_overflow:
                    out_overflow = not append(outgoing, data)
                    if not message.get("more_body", False) and not out_overflow:
                        inspect(outgoing, "out")
                        outgoing.clear()

        emit("request", method=method if method in ("GET", "POST", "DELETE") else "other")
        try:
            await self.app(scope, observed_receive, observed_send)
        finally:
            emit("sse_end" if streaming else "response_end", status=status,
                 duration_ms=round((time.monotonic() - started) * 1000))
