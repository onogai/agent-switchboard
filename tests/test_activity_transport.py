"""Exercise the Manager read adapters on ASGI without a live MCP or credentials."""
from datetime import datetime, timezone
from pathlib import Path
from contextlib import closing
import sqlite3
import tempfile
import unittest
import httpx
from starlette.applications import Starlette
from starlette.routing import Route
from gateway import activity_admin
from gateway.registry_errors import RegistryError
from tests.test_activity_reads import FixtureLog


class FixtureRegistry:
    def __init__(self, path):
        self.path=path/'registry.sqlite3'
        self.activity_log=FixtureLog(path/'activity.sqlite3')
        with closing(self._connect()) as db, db:
            db.executescript("CREATE TABLE sources(id TEXT,label TEXT); INSERT INTO sources VALUES('mcp','MCP fixture'); CREATE TABLE profiles(id TEXT,label TEXT); INSERT INTO profiles VALUES('interactive','Interactive'); CREATE TABLE tools(id TEXT,title TEXT,public_name TEXT,present INTEGER); INSERT INTO tools VALUES('mcp/read','Read','mcp_read',1);")
    def _connect(self):
        return sqlite3.connect(self.path)


class ActivityTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_read_adapters(self):
        with tempfile.TemporaryDirectory() as directory:
            registry=FixtureRegistry(Path(directory))
            with closing(registry.activity_log._connect()) as db, db:
                db.execute('INSERT INTO tool_calls(started_at,profile,tool_id,source_id,duration_ms,status,error_kind,response_bytes,task_id) VALUES(?,?,?,?,?,?,?,?,?)',(datetime.now(timezone.utc).isoformat(),'interactive','mcp/read','mcp',10,'error','secret-raw-exception',None,'a'*32))
            app=Starlette(routes=[Route('/'+view,getattr(activity_admin,view)) for view in ('analytics','calls','executions')])
            app.state.registry=registry
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                result=await client.get('/analytics')
                self.assertEqual(200,result.status_code)
                self.assertEqual({'mcp':'MCP fixture'},result.json()['source_labels'])
                self.assertEqual({'unknown':1},result.json()['error_breakdown'])
                self.assertEqual(1,(await client.get('/executions')).json()['total'])
                calls=await client.get('/calls',params={'limit':1,'correlation_id':'a'*32})
                self.assertEqual(1,calls.json()['total'])
                self.assertEqual({'mcp/read':'Read'},calls.json()['tool_labels'])
                self.assertNotIn('secret-raw-exception',calls.text)
                for path in ('/analytics?status=error','/calls?hours=1&hours=24','/calls?offset=-1','/executions?sort=bad'):
                    self.assertEqual(400,(await client.get(path)).status_code)
                def unavailable(*args,**kwargs):
                    raise RegistryError('secret DB path')
                registry.activity_log._connect=unavailable
                result=await client.get('/calls')
                self.assertEqual(503,result.status_code)
                self.assertNotIn('secret DB path',result.text)
