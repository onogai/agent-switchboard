"""Manager-only reads of observed calls. The recorder and legacy API are independent."""
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import re

PERIOD_BUCKET_SECONDS = {1: 300, 24: 3600, 168: 21600, 720: 86400}
STATUSES = ('success', 'error', 'cancelled')
ERROR_KINDS = ('denied', 'validation', 'timeout', 'transport_error', 'upstream_error', 'internal_error')
VALID_CORRELATION = "task_id IS NOT NULL AND length(task_id)=32 AND task_id NOT GLOB '*[^0-9a-f]*'"
MAX_OFFSET = 100000
OPTION_LIMIT = 1000
METRICS = """COUNT(*) AS observed_calls,
    COUNT(CASE WHEN status='success' THEN 1 END) AS success_calls,
    COUNT(CASE WHEN status='error' THEN 1 END) AS error_calls,
    COUNT(CASE WHEN status='cancelled' THEN 1 END) AS cancelled_calls,
    COUNT(CASE WHEN status NOT IN ('success','error','cancelled') THEN 1 END) AS unknown_outcome_calls,
    CAST(COUNT(CASE WHEN status='error' THEN 1 END) AS REAL)/NULLIF(COUNT(*),0) AS error_rate,
    AVG(duration_ms) AS avg_duration_ms,
    COUNT(response_bytes) AS known_response_calls,
    AVG(response_bytes) AS avg_response_bytes,
    SUM(response_bytes) AS total_response_bytes"""
METRIC_NAMES = ('observed_calls', 'success_calls', 'error_calls', 'cancelled_calls', 'unknown_outcome_calls', 'error_rate',
                'avg_duration_ms', 'known_response_calls', 'avg_response_bytes', 'total_response_bytes')
ANALYTICS_SORTS = ('observed_calls', 'error_rate', 'avg_duration_ms', 'p95_duration_ms',
                   'avg_response_bytes', 'total_response_bytes', 'group_id')
EXECUTION_SORTS = ('last_started_at', 'observed_calls', 'error_calls', 'total_response_bytes')
ERROR_CATEGORY = "CASE WHEN error_kind IN (" + ','.join("'" + k + "'" for k in ERROR_KINDS) + ") THEN error_kind ELSE 'unknown' END"


@dataclass(frozen=True)
class ObservationScope:
    hours: int = 24
    source_id: str | None = None
    tool_id: str | None = None
    profile: str | None = None
    now: datetime | None = None

    def __post_init__(self):
        if type(self.hours) is not int or self.hours not in PERIOD_BUCKET_SECONDS:
            raise ValueError('Invalid activity period')
        now = self.now if self.now is not None else datetime.now(timezone.utc)
        if now.tzinfo is None:
            raise ValueError('UTC time required')
        object.__setattr__(self, 'now', now.astimezone(timezone.utc))
        for value in (self.source_id, self.tool_id, self.profile):
            if value is not None and (not isinstance(value, str) or not value or len(value) > 1024):
                raise ValueError('Invalid activity filter')

    @property
    def start(self):
        return self.now - timedelta(hours=self.hours)

    def predicate(self, *, status=None, correlation_id=None):
        if status is not None and status not in STATUSES:
            raise ValueError('Invalid call status')
        if correlation_id is not None and (not isinstance(correlation_id, str) or not re.fullmatch(r'[0-9a-f]{32}', correlation_id)):
            raise ValueError('Invalid correlation ID')
        clauses, values = ['started_at >= ?', 'started_at < ?'], [self.start.isoformat(), self.now.isoformat()]
        for column, value in (('source_id', self.source_id), ('tool_id', self.tool_id),
                              ('profile', self.profile), ('status', status), ('task_id', correlation_id)):
            if value is not None:
                clauses.append(column + ' = ?')
                values.append(value)
        return ' AND '.join(clauses), values

    def bounds(self):
        return {'start': self.start.isoformat(), 'end': self.now.isoformat()}


@dataclass(frozen=True)
class Page:
    limit: int = 50
    offset: int = 0

    def __post_init__(self):
        if (type(self.limit) is not int or type(self.offset) is not int
                or not 1 <= self.limit <= 200 or not 0 <= self.offset <= MAX_OFFSET):
            raise ValueError('Invalid activity page')

    def result(self, rows, total):
        next_offset = self.offset + len(rows)
        has_more = next_offset < total and bool(rows)
        return {'rows': rows, 'total': total, 'offset': self.offset, 'limit': self.limit,
                'next_offset': next_offset if has_more and next_offset <= MAX_OFFSET else None,
                'offset_capped': has_more and next_offset > MAX_OFFSET}


def sort_clause(sort, direction, allowed, identity):
    if sort not in allowed or direction not in ('asc', 'desc'):
        raise ValueError('Invalid activity sort')
    return f'{sort} IS NULL ASC, {sort} {direction.upper()}, {identity} ASC'


def _rows(db, sql, args=()):
    return [dict(row) for row in db.execute(sql, args)]


def _summary(db, where, args):
    return dict(db.execute('SELECT ' + METRICS + ' FROM tool_calls WHERE ' + where, args).fetchone())


def _breakdown(db, where, args):
    return {row['category']: row['count'] for row in db.execute(
        f"SELECT {ERROR_CATEGORY} AS category, COUNT(*) AS count FROM tool_calls WHERE {where} AND status='error' GROUP BY category", args)}


def _options(db, scope, *, correlation_id=None):
    # Period-wide source/profile choices, tool choices scoped by selected MCP.
    period = ObservationScope(scope.hours, now=scope.now)
    filters, truncated = {}, []
    for key in ('source_id', 'tool_id', 'profile'):
        base = ObservationScope(scope.hours, source_id=scope.source_id, now=scope.now) if key == 'tool_id' else period
        where, args = base.predicate(correlation_id=correlation_id)
        values = [row[0] for row in db.execute(f'SELECT DISTINCT {key} FROM tool_calls WHERE {where} ORDER BY {key} LIMIT ?', [*args, OPTION_LIMIT + 1])]
        if len(values) > OPTION_LIMIT:
            truncated.append(key)
        filters[key] = sorted(set(values[:OPTION_LIMIT]) | ({getattr(scope, key)} if getattr(scope, key) else set()))
    return {'filters': filters, 'truncated_filters': truncated}


def _epoch_second(value):
    delta = value - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return delta.days * 86400 + delta.seconds


def _series(db, scope, where, args):
    step = PERIOD_BUCKET_SECONDS[scope.hours]
    # Strip fractional seconds before SQLite conversion: never round across a bucket.
    bucket = "(CAST(strftime('%s',substr(started_at,1,19)||'+00:00') AS INTEGER)/?)*?"
    counts = {row['bucket']: dict(row) for row in db.execute(
        f"SELECT {bucket} AS bucket, COUNT(*) AS observed_calls, COUNT(CASE WHEN status='success' THEN 1 END) AS success_calls, COUNT(CASE WHEN status='error' THEN 1 END) AS error_calls, COUNT(CASE WHEN status='cancelled' THEN 1 END) AS cancelled_calls, COUNT(CASE WHEN status NOT IN ('success','error','cancelled') THEN 1 END) AS unknown_outcome_calls FROM tool_calls WHERE {where} GROUP BY bucket", [step, step, *args])}
    first = (_epoch_second(scope.start) // step) * step
    result = []
    for start in range(first, _epoch_second(scope.now) + 1, step):
        left = datetime.fromtimestamp(start, timezone.utc)
        right = left + timedelta(seconds=step)
        if left >= scope.now:
            break
        row = counts.get(start, {'observed_calls': 0, 'success_calls': 0, 'error_calls': 0, 'cancelled_calls': 0, 'unknown_outcome_calls': 0})
        result.append({**row, 'bucket': start, 'start': max(left, scope.start).isoformat(),
                       'end': min(right, scope.now).isoformat(),
                       'partial': left < scope.start or right > scope.now})
    return result


class ActivityReads:
    def __init__(self, activity_log):
        self.activity_log = activity_log

    @contextmanager
    def snapshot(self):
        with closing(self.activity_log._connect()) as db, db:
            db.execute('PRAGMA query_only=ON')
            db.execute('BEGIN')
            yield db

    def analytics(self, scope, page=Page(), *, grouping='mcp', sort='observed_calls', direction='desc', registered_sources=()):
        if grouping not in ('mcp', 'tool'):
            raise ValueError('Invalid activity grouping')
        order = sort_clause(sort, direction, ANALYTICS_SORTS, 'group_id')
        where, args = scope.predicate()
        identity = 'source_id' if grouping == 'mcp' else 'tool_id'
        eligible = sorted({s for s in registered_sources if (not scope.source_id or s == scope.source_id)
                           and (not scope.tool_id or s == scope.tool_id.partition('/')[0])}) if grouping == 'mcp' else []
        empty = ', '.join('0 AS ' + name if name in ('observed_calls', 'success_calls', 'error_calls', 'cancelled_calls', 'unknown_outcome_calls', 'known_response_calls') else 'NULL AS ' + name for name in METRIC_NAMES)
        cte = f'''WITH matching AS (
            SELECT {identity} AS group_id, source_id, duration_ms, status, response_bytes
            FROM tool_calls WHERE {where}
        ), ranked AS (
            SELECT *, ROW_NUMBER() OVER (PARTITION BY group_id ORDER BY duration_ms) AS rank,
                COUNT(*) OVER (PARTITION BY group_id) AS n FROM matching
        ), grouped AS (
            SELECT group_id, MIN(source_id) AS source_id, {METRICS},
                MAX(CASE WHEN rank=(95*n+99)/100 THEN duration_ms END) AS p95_duration_ms
            FROM ranked GROUP BY group_id
        ), all_groups AS (
            SELECT * FROM grouped UNION ALL
            SELECT value, value, {empty}, NULL FROM json_each(?)
            WHERE NOT EXISTS (SELECT 1 FROM grouped WHERE group_id=value)
        )'''
        with self.snapshot() as db:
            summary = _summary(db, where, args)
            rows = _rows(db, cte + f' SELECT *, COUNT(*) OVER() AS group_count FROM all_groups ORDER BY {order} LIMIT ? OFFSET ?', [*args, json.dumps(eligible), page.limit, page.offset])
            total = rows[0]['group_count'] if rows else (db.execute(cte + ' SELECT COUNT(*) FROM all_groups', [*args, json.dumps(eligible)]).fetchone()[0] if page.offset else 0)
            for row in rows:
                row.pop('group_count')
            return {**page.result(rows, total), 'bounds': scope.bounds(), 'summary': summary,
                    'error_breakdown': _breakdown(db, where, args), 'series': _series(db, scope, where, args),
                    **_options(db, scope)}

    def executions(self, scope, page=Page(), *, sort='last_started_at', direction='desc'):
        order = sort_clause(sort, direction, EXECUTION_SORTS, 'correlation_id')
        where, args = scope.predicate()
        tagged = where + ' AND ' + VALID_CORRELATION
        grouped = f'''SELECT task_id AS correlation_id, MIN(started_at) AS first_started_at,
            MAX(started_at) AS last_started_at, COUNT(DISTINCT source_id) AS distinct_mcps,
            {METRICS} FROM tool_calls WHERE {tagged} GROUP BY task_id'''
        with self.snapshot() as db:
            coverage = dict(db.execute(f'SELECT COUNT(*) AS observed_calls, COUNT(CASE WHEN {VALID_CORRELATION} THEN 1 END) AS tagged_observed_calls FROM tool_calls WHERE {where}', args).fetchone())
            rows = _rows(db, f'SELECT *, COUNT(*) OVER() AS group_count FROM ({grouped}) ORDER BY {order} LIMIT ? OFFSET ?', [*args, page.limit, page.offset])
            total = rows[0]['group_count'] if rows else (db.execute(f'SELECT COUNT(DISTINCT task_id) FROM tool_calls WHERE {tagged}', args).fetchone()[0] if page.offset else 0)
            for row in rows:
                row.pop('group_count')
            return {**page.result(rows, total), 'bounds': scope.bounds(), 'coverage': coverage, **_options(db, scope)}

    def calls(self, scope, page=Page(), *, status=None, correlation_id=None, direction='desc'):
        if direction not in ('asc', 'desc'):
            raise ValueError('Invalid call order')
        where, args = scope.predicate(status=status, correlation_id=correlation_id)
        order = direction.upper()
        with self.snapshot() as db:
            summary = _summary(db, where, args)
            rows = _rows(db, f'''SELECT id, started_at, source_id, tool_id, profile, duration_ms,
                CASE WHEN status IN ('success','error','cancelled') THEN status ELSE 'unknown' END AS status,
                CASE WHEN status='error' THEN {ERROR_CATEGORY} END AS error_kind,
                request_bytes, response_bytes, CASE WHEN {VALID_CORRELATION} THEN task_id END AS correlation_id
                FROM tool_calls WHERE {where} ORDER BY started_at {order}, id {order} LIMIT ? OFFSET ?''', [*args, page.limit, page.offset])
            data = {**page.result(rows, summary['observed_calls']), 'bounds': scope.bounds(), 'summary': summary,
                    'error_breakdown': _breakdown(db, where, args), **_options(db, scope, correlation_id=correlation_id)}
            if correlation_id is not None:
                sources = [row[0] for row in db.execute(f'SELECT DISTINCT source_id FROM tool_calls WHERE {where} ORDER BY source_id LIMIT ?', [*args, OPTION_LIMIT + 1])]
                data['correlation_sources'] = sources[:OPTION_LIMIT]
                data['correlation_sources_truncated'] = len(sources) > OPTION_LIMIT
            return data
