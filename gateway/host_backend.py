"""Fixed internal Host execution endpoint; never follows backend-provided URLs."""
import asyncio
import json

import httpx


class HostError(RuntimeError):
    pass


class HostBackend:
    async def request(self, path, body=None, *, timeout=10):
        async with asyncio.timeout(timeout):
            async with httpx.AsyncClient(base_url="http://mcp-host:8099", trust_env=False,
                                         follow_redirects=False, timeout=timeout) as client:
                async with client.stream("GET" if body is None else "POST", path,
                                         **({} if body is None else {"json": body})) as response:
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        data.extend(chunk)
                        if len(data) > 1024*1024:
                            raise HostError("Host response exceeds size limit")
                    try:
                        result = json.loads(data)
                    except (ValueError, UnicodeError) as exc:
                        raise HostError("Invalid Host response") from exc
                    if not isinstance(result, dict):
                        raise HostError("Invalid Host response")
                    if response.status_code != 200:
                        raise HostError(str(result.get("error", "Host request failed"))[:512])
                    return result

    async def status(self):
        value = await self.request("/status")
        if (not isinstance(value.get("runtime"), dict) or type(value.get("busy")) is not bool
                or not isinstance(value.get("installations"), list)
                or any(not isinstance(row, dict) for row in value["installations"])):
            raise HostError("Invalid Host status")
        return value
