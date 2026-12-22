"""SQLite read-side contract tests; no network, external MCPs or provider credentials."""
from contextlib import closing
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from gateway.activity_reads import ActivityReads, ObservationScope, Page

# Existing Activity schema; keep the fixture independent of Gateway dependencies.
SCHEMA = '''CREATE TABLE tool_calls (
    id INTEGER PRIMARY KEY, started_at TEXT NOT NULL, profile TEXT NOT NULL,
    tool_id TEXT NOT NULL, source_id TEXT NOT NULL, duration_ms INTEGER NOT NULL,
    status TEXT NOT NULL, error_kind TEXT, request_bytes INTEGER,
    response_bytes INTEGER, task_id TEXT);
CREATE INDEX tool_calls_time ON tool_calls(started_at);
CREATE INDEX tool_calls_source_time ON tool_calls(source_id, started_at);
CREATE INDEX tool_calls_task_time ON tool_calls(task_id, started_at) WHERE task_id IS NOT NULL;'''


class FixtureLog:
    def __init__(self, path):
        self.path = path
        with closing(self._connect()) as db, db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript(SCHEMA)

    def _connect(self, timeout=10):
        db = sqlite3.connect(self.path, timeout=timeout)
        db.row_factory = sqlite3.Row
        return db


class ActivityReadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.log = FixtureLog(Path(self.temp.name) / 'activity.sqlite3')
        self.reads = ActivityReads(self.log)
        self.now = datetime(2026, 12, 11, 12, 3, 10, 123456, tzinfo=timezone.utc)
        self.scope = ObservationScope(1, now=self.now)
        self.tag = 'a' * 32

    def add(self, source='mcp-a', tool='lookup', profile='interactive', duration=1, status='success', size=None, kind=None, tag=None, at=None):
        with closing(self.log._connect()) as db, db:
            db.execute('INSERT INTO tool_calls(started_at,profile,tool_id,source_id,duration_ms,status,error_kind,request_bytes,response_bytes,task_id) VALUES(?,?,?,?,?,?,?,?,?,?)',
                       ((at or self.now - timedelta(minutes=1)).isoformat(), profile, source+'/'+tool, source, duration, status, kind, 20, size, tag))

    def test_metrics_and_p95_with_null_zero_cancelled(self):
        for n in range(1, 21):
            self.add(duration=n if n != 20 else 1000, size=0 if n == 1 else 100 if n == 2 else None,
                     status='error' if n == 2 else 'cancelled' if n == 3 else 'success', kind='timeout' if n == 2 else 'ignored')
        result = self.reads.analytics(self.scope, registered_sources=['mcp-a', 'unused'])
        a, unused = result['rows']
        self.assertEqual((20,18,1,1), tuple(a[k] for k in ('observed_calls','success_calls','error_calls','cancelled_calls')))
        self.assertEqual(0.05, a['error_rate'])
        self.assertEqual(19, a['p95_duration_ms'])
        self.assertEqual(59.5, a['avg_duration_ms'])
        self.assertEqual((2,50,100), tuple(a[k] for k in ('known_response_calls','avg_response_bytes','total_response_bytes')))
        self.assertEqual({'timeout':1}, result['error_breakdown'])
        self.assertIsNone(unused['error_rate'])
        self.assertIsNone(unused['total_response_bytes'])
        self.assertEqual(20, sum(b['observed_calls'] for b in result['series']))
        self.assertTrue(result['series'][0]['partial'])
        self.assertTrue(result['series'][-1]['partial'])
        self.add(duration=2000)
        self.assertEqual(1000, self.reads.analytics(self.scope)['rows'][0]['p95_duration_ms'])

    def test_sorts_pages_historical_and_eligible_sources(self):
        self.add(source='historical', size=0)
        self.add(source='mcp-a', size=None)
        for direction in ('asc','desc'):
            result = self.reads.analytics(self.scope, Page(1), sort='avg_response_bytes', direction=direction, registered_sources=['mcp-a','unused'])
            self.assertEqual('historical', result['rows'][0]['group_id'])
            self.assertEqual(3, result['total'])
            self.assertEqual(1, result['next_offset'])
            self.assertEqual(2, result['summary']['observed_calls'])
        selected = self.reads.analytics(ObservationScope(1, tool_id='mcp-a/unknown', now=self.now), registered_sources=['mcp-a','unused'])
        self.assertEqual(['mcp-a'], [r['group_id'] for r in selected['rows']])
        self.assertEqual(0, selected['rows'][0]['observed_calls'])
        tools = self.reads.analytics(self.scope, grouping='tool', registered_sources=['unused'])
        self.assertEqual(2, tools['total'])
        self.assertIsNone(self.reads.analytics(ObservationScope(1, profile='none', now=self.now))['summary']['total_response_bytes'])

    def test_bounds_and_bucket_exactness(self):
        self.add(at=self.scope.start)
        self.add(at=self.scope.start-timedelta(microseconds=1))
        self.add(at=self.now)
        self.add(at=self.now-timedelta(microseconds=1))
        self.add(at=datetime(2026,12,11,11,59,59,999999,tzinfo=timezone.utc))
        result = self.reads.analytics(self.scope)
        self.assertEqual(3, result['summary']['observed_calls'])
        self.assertEqual(3, sum(b['observed_calls'] for b in result['series']))
        self.assertEqual(1, next(b['observed_calls'] for b in result['series'] if b['start'].startswith('2026-12-11T11:55')))

    def test_correlated_groups_filtered_detail_ties_and_safe_errors(self):
        self.add(tag=self.tag, status='error', kind='unsafe secret', size=0)
        self.add(tag=self.tag, profile='unattended', source='mcp-b', status='cancelled')
        self.add(tag=self.tag, duration=1000, size=30)
        self.add(tag='G'*32)
        self.add()
        groups = self.reads.executions(self.scope)
        self.assertEqual({'observed_calls':5,'tagged_observed_calls':3},groups['coverage'])
        self.assertEqual(1,groups['total'])
        row=groups['rows'][0]
        self.assertEqual((3,2,1,1,30), tuple(row[k] for k in ('observed_calls','distinct_mcps','error_calls','cancelled_calls','total_response_bytes')))
        filtered=ObservationScope(1, profile='interactive', now=self.now)
        self.assertEqual(2,self.reads.executions(filtered)['rows'][0]['observed_calls'])
        first=self.reads.calls(self.scope,Page(1),correlation_id=self.tag,direction='asc')
        second=self.reads.calls(self.scope,Page(1,first['next_offset']),correlation_id=self.tag,direction='asc')
        self.assertLess(first['rows'][0]['id'],second['rows'][0]['id'])
        self.assertEqual('unknown',first['rows'][0]['error_kind'])
        self.assertEqual(3,first['total'])
        self.assertEqual(['mcp-a','mcp-b'],first['correlation_sources'])
        self.assertEqual(1,self.reads.calls(self.scope,status='cancelled')['total'])
        self.assertEqual(2,self.reads.calls(filtered,correlation_id=self.tag)['total'])
        self.assertEqual(2,sum(r['correlation_id'] is None for r in self.reads.calls(self.scope)['rows']))

    def test_all_sorts_and_unknown_outcome(self):
        self.add(source='a', size=None, duration=100, status='unrecognized')
        self.add(source='b', size=0, duration=3)
        self.add(source='b', size=30, duration=7, status='error')
        self.add(source='c', size=80, duration=20, status='cancelled')
        for sort in ('observed_calls','error_rate','avg_duration_ms','p95_duration_ms','avg_response_bytes','total_response_bytes','group_id'):
            for direction in ('asc','desc'):
                rows=self.reads.analytics(self.scope,sort=sort,direction=direction)['rows']
                values=[row[sort] for row in rows if row[sort] is not None]
                self.assertEqual(sorted(values,reverse=direction=='desc'),values)
                self.assertEqual(values+[None]*(len(rows)-len(values)),[row[sort] for row in rows])
        result=self.reads.analytics(self.scope)
        self.assertEqual(1,result['summary']['unknown_outcome_calls'])
        self.assertEqual(1,sum(row['unknown_outcome_calls'] for row in result['series']))
        self.assertEqual(4,sum(result['summary'][key] for key in ('success_calls','error_calls','cancelled_calls','unknown_outcome_calls')))

    def test_validation(self):
        for call in (lambda: ObservationScope(2), lambda: Page(201), lambda: Page(50,100001),
                     lambda: self.reads.analytics(self.scope,sort='DROP TABLE'),
                     lambda: self.reads.analytics(self.scope,grouping='bad'),
                     lambda: self.reads.executions(self.scope,direction='bad'),
                     lambda: self.reads.calls(self.scope,status='bad'),
                     lambda: self.reads.calls(self.scope,correlation_id='bad')):
            with self.assertRaises(ValueError):
                call()


if __name__ == '__main__':
    unittest.main()
