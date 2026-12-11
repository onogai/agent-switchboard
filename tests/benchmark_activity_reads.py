"""Opt-in N4 benchmark: python -m tests.benchmark_activity_reads (or PYTHONPATH=. python tests/benchmark_activity_reads.py)."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from threading import Event
import json
import platform
import random
import sqlite3
import tempfile
import time

from gateway.activity import Activity
from gateway.activity_reads import ActivityReads, ObservationScope, Page


def timing(samples):
    ordered = sorted(samples)
    return {'median_ms': round(median(ordered), 2), 'max_ms': round(max(ordered), 2),
            'p95_ms': round(ordered[(95*len(ordered)+99)//100-1], 2)}


def timed(fn, repeats=5):
    samples = []
    for _ in range(repeats):
        start = time.perf_counter()
        fn()
        samples.append((time.perf_counter()-start)*1000)
    return timing(samples)


def fixture(activity, now):
    rng = random.Random(42)
    def rows():
        for i in range(100000):
            source = f'mcp-{rng.randrange(30):02}'
            tool = source + f'/tool-{rng.randrange(20):02}'
            timestamp = now - timedelta(seconds=rng.randrange(60,29*86400))
            status = rng.choices(['success','error','cancelled'], [90,8,2])[0]
            response = rng.choices([None, 0, rng.randrange(1,65536)], [22,3,75])[0]
            tag = f'{rng.randrange(2000):032x}' if rng.random()<.6 else None
            yield (timestamp.isoformat(),rng.choice(['interactive','unattended','family']),tool,source,
                   min(100000,int(rng.lognormvariate(5.5,1.3))),status,'timeout' if status=='error' else None,64,response,tag)
    with closing(activity._connect()) as db, db:
        db.executemany('INSERT INTO tool_calls(started_at,profile,tool_id,source_id,duration_ms,status,error_kind,request_bytes,response_bytes,task_id) VALUES(?,?,?,?,?,?,?,?,?,?)', rows())


class TraceActivity(Activity):
    def __init__(self,path):
        super().__init__(path)
        self.statements=[]
    def _connect(self,timeout=10):
        db=super()._connect(timeout)
        db.set_trace_callback(self.statements.append)
        return db


def explain(activity, scope):
    traced=TraceActivity(activity.path)
    ActivityReads(traced).analytics(scope, grouping='tool')
    sql=next(q for q in traced.statements if q.startswith('WITH matching'))
    with closing(activity._connect()) as db:
        return [r[3] for r in db.execute('EXPLAIN QUERY PLAN '+sql)]


def record(activity, n):
    def count():
        with closing(activity._connect()) as db:
            return db.execute("SELECT COUNT(*) FROM tool_calls WHERE tool_id='bench/writer'").fetchone()[0]
    before=count()
    samples=[]
    for _ in range(n):
        start=time.perf_counter()
        activity.record_tool_call(datetime.now(timezone.utc).isoformat(),'interactive','bench/writer',7,'success',10,20)
        samples.append((time.perf_counter()-start)*1000)
    saved=count()-before
    return {**timing(samples),'attempted':n,'saved':saved,'dropped':n-saved}


def main():
    now=datetime.now(timezone.utc)
    with tempfile.TemporaryDirectory() as directory:
        activity=Activity(Path(directory)/'activity.sqlite3')
        activity.provision()
        fixture(activity,now)
        reads=ActivityReads(activity)
        broad=ObservationScope(720,now=now)
        selective=ObservationScope(24,source_id='mcp-03',profile='interactive',now=now)
        tag='00000000000000000000000000000001'
        jobs={
            'analytics_mcp_30d':lambda:reads.analytics(broad,registered_sources=[f'mcp-{i:02}' for i in range(32)]),
            'analytics_tool_p95_30d':lambda:reads.analytics(broad,grouping='tool',sort='p95_duration_ms',direction='desc'),
            'analytics_tool_selective_24h':lambda:reads.analytics(selective,grouping='tool',sort='p95_duration_ms'),
            'executions_30d':lambda:reads.executions(broad,sort='total_response_bytes'),
            'calls_30d':lambda:reads.calls(broad,Page(50,500)),
            'correlation_detail_30d':lambda:reads.calls(broad,correlation_id=tag,direction='asc'),
        }
        result={'environment':{'python':platform.python_version(),'sqlite':sqlite3.sqlite_version,'machine':platform.machine(),'platform':platform.platform()},
                'rows':100000,'queries':{name:timed(fn) for name,fn in jobs.items()},
                'query_plan_broad':explain(activity,broad),'query_plan_selective':explain(activity,selective)}
        result['writer_baseline']=record(activity,100)
        start, stop=Event(), Event()
        def reader():
            durations=[]
            start.set()
            while not stop.is_set():
                t=time.perf_counter()
                jobs['analytics_tool_p95_30d']()
                durations.append((time.perf_counter()-t)*1000)
            return durations
        with ThreadPoolExecutor(max_workers=1) as pool:
            future=pool.submit(reader)
            start.wait()
            try:
                result['writer_concurrent']=record(activity,100)
            finally:
                stop.set()
            samples=future.result()
        result['concurrent_reader']={**timing(samples),'completed_queries':len(samples)}
        print(json.dumps(result,indent=2))


if __name__=='__main__':
    main()
