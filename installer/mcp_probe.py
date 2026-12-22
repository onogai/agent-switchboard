#!/usr/bin/env python3
"""Disposable FastMCP client used by the host installer on the MCP Docker network."""
import argparse
import asyncio
import json
import sys
from pathlib import Path

from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from httpx2 import AsyncClient as HttpxAsyncClient


async def main():
    p = argparse.ArgumentParser()
    p.add_argument('--url', required=True)
    p.add_argument('--expect-tool')
    p.add_argument('--call-tool')
    p.add_argument('--args', default='{}')
    p.add_argument('--contains')
    p.add_argument('--emit-catalog', action='store_true', help='Print discovered tool names for Gateway registration')
    p.add_argument('--bearer-token-file', help='Read bearer token from a read-only mounted file, never argv')
    args = p.parse_args()
    target = args.url
    if args.bearer_token_file:
        token = Path(args.bearer_token_file).read_text(encoding='utf-8').strip()
        if len(token) < 32:
            raise ValueError('Invalid MCP bearer token file')
        # Do not follow redirects while sending an Authorization header.
        target = StreamableHttpTransport(
            args.url,
            headers={'Authorization': 'Bearer ' + token},
            httpx_client_factory=lambda **kwargs: HttpxAsyncClient(
                **{**kwargs, 'follow_redirects': False}),
        )
    async with Client(target) as client:
        tools = await client.list_tools()
        names = {tool.name for tool in tools}
        if not names:
            raise AssertionError('No tools discovered')
        if args.expect_tool and args.expect_tool not in names:
            raise AssertionError(f"Missing expected tool {args.expect_tool}; got {sorted(names)}")
        print('PASS tools/list:', ', '.join(sorted(names)))
        if args.emit_catalog:
            print('MCP_CATALOG_JSON=' + json.dumps(sorted(names)))
        if args.call_tool:
            if args.call_tool not in names:
                raise AssertionError(f"Cannot call undiscovered tool: {args.call_tool}")
            call_args = json.loads(args.args)
            if not isinstance(call_args, dict):
                raise ValueError('--args must be a JSON object')
            result = await client.call_tool(args.call_tool, call_args)
            content = '\n'.join(str(item.text) for item in result.content if hasattr(item, 'text'))
            if result.is_error:
                raise AssertionError(f"Tool returned MCP error: {content[:500]}")
            if args.contains and args.contains not in content:
                raise AssertionError(f"Tool response missing {args.contains!r}: {content[:500]}")
            print(f"PASS tools/call: {args.call_tool} ({len(content)} response chars)")


if __name__ == '__main__':
    try:
        asyncio.run(asyncio.wait_for(main(), timeout=90))
    except Exception as exc:
        # Avoid echoing transport exception strings that may expose headers.
        print(f"FAIL: MCP probe ({type(exc).__name__})", file=sys.stderr)
        sys.exit(1)
