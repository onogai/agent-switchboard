"""Manager-only Activity routes: authentication, validation and legacy compatibility."""
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
import httpx
from gateway.registry import Registry
from infrastructure_admin import auth
from infrastructure_admin.app import AdminConfig, create_app


class ActivityAdminTests(unittest.IsolatedAsyncioTestCase):
    async def test_protected_reads_and_legacy_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = AdminConfig(gateway_db_path=root/'gateway.sqlite3', admin_db_path=root/'admin.sqlite3',
                                 session_secret='s'*40, pin_pepper='p'*40, static_dir=root, secure_cookie=False)
            auth.initialize(config.admin_db_path)
            Registry.provision(config.gateway_db_path, private_unattended=False)
            auth.set_pin('123456', config.pin_pepper, config.admin_db_path)
            app = create_app(config)
            base = '/admin/api/gateway/activity'
            tag = 'a'*32
            log = app.state.registry.activity_log
            now = datetime.now(timezone.utc).isoformat()
            log.record_tool_call(now,'unattended','historical/read',30,'error',25,None,'timeout',tag)
            log.record_tool_call(now,'unattended','historical/read',10,'cancelled',25,0,None,tag)
            log.record_tool_call(now,'interactive','historical/read',20,'success',25,100)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                for path in ('/analytics','/executions','/calls'):
                    self.assertEqual(401,(await client.get(base+path)).status_code)
                session=(await client.get('/admin/api/session')).json()
                login=await client.post('/admin/api/login',json={'pin':'123456'},headers={'x-csrf-token':session['csrf_token']})
                self.assertEqual(200,login.status_code)
                legacy=(await client.get(base)).json()
                self.assertEqual(200,legacy['limit'])
                self.assertEqual(2,legacy['summary']['errors'])
                self.assertEqual(100,legacy['summary']['response_bytes'])
                analytics=(await client.get(base+'/analytics',params={'grouping':'tool'})).json()
                self.assertEqual(3,analytics['summary']['observed_calls'])
                self.assertEqual(1,analytics['summary']['error_calls'])
                self.assertEqual(1,analytics['summary']['cancelled_calls'])
                self.assertEqual(2,analytics['summary']['known_response_calls'])
                self.assertEqual({'timeout':1},analytics['error_breakdown'])
                executions=(await client.get(base+'/executions')).json()
                self.assertEqual(2,executions['coverage']['tagged_observed_calls'])
                calls=(await client.get(base+'/calls',params={'correlation_id':tag,'direction':'asc','limit':1})).json()
                self.assertEqual(2,calls['total'])
                self.assertEqual(1,calls['next_offset'])
                self.assertEqual(tag,calls['rows'][0]['correlation_id'])
                self.assertNotIn('task_id',calls['rows'][0])
                self.assertEqual({'id','started_at','source_id','tool_id','profile','duration_ms','status','error_kind','request_bytes','response_bytes','correlation_id'},set(calls['rows'][0]))
                for path,params in (('/analytics',{'grouping':'invalid'}),('/analytics',{'status':'error'}),('/analytics',{'sort':'bad'}),('/calls',{'hours':2}),('/calls',{'limit':201}),('/calls',{'offset':100001}),('/calls',{'correlation_id':'bad'}),('/executions',{'direction':'bad'})):
                    self.assertEqual(400,(await client.get(base+path,params=params)).status_code)
                log.path.unlink()
                unavailable=await client.get(base+'/analytics')
                self.assertEqual(503,unavailable.status_code)
                self.assertEqual({'error':'Activity observations are unavailable'},unavailable.json())
