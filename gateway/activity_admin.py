"""Protected Manager HTTP adapters for the independent Activity read side."""
import asyncio
import sqlite3
from contextlib import closing

from infrastructure_admin.http import response
from .activity_reads import ActivityReads, ObservationScope, Page
from .registry_errors import RegistryError

COMMON = {'hours', 'source_id', 'tool_id', 'profile', 'limit', 'offset'}
EXTRA = {'analytics': {'grouping', 'sort', 'direction'}, 'executions': {'sort', 'direction'},
         'calls': {'status', 'correlation_id', 'direction'}}


def _read(registry, view, scope, page, options):
    # Current Registry labels decorate observations, never define historical identity.
    with closing(registry._connect()) as db:
        sources = {r[0]: r[1] or r[0] for r in db.execute('SELECT id,label FROM sources ORDER BY id')}
        profiles = {r[0]: r[1] or r[0] for r in db.execute('SELECT id,label FROM profiles ORDER BY id')}
    reads = ActivityReads(registry.activity_log)
    if view == 'analytics':
        data = reads.analytics(scope, page, registered_sources=sources, **options)
    elif view == 'executions':
        data = reads.executions(scope, page, **options)
    else:
        data = reads.calls(scope, page, **options)
    # Only page-level tool labels; never load full contracts.
    tool_ids = ({row['tool_id'] for row in data['rows']} if view == 'calls' else
                {row['group_id'] for row in data['rows']} if view == 'analytics' and options.get('grouping') == 'tool' else set())
    tool_labels = {}
    if tool_ids:
        placeholders = ','.join('?' for _ in tool_ids)
        with closing(registry._connect()) as db:
            tool_labels = {row[0]: row[1] for row in db.execute(
                f"SELECT id,COALESCE(NULLIF(title,''),public_name) FROM tools WHERE present=1 AND id IN ({placeholders})", sorted(tool_ids))}
    data['source_labels'] = sources
    data['profile_labels'] = profiles
    data['tool_labels'] = tool_labels
    return data


async def _handle(request, view):
    q = request.query_params
    try:
        if set(q) - (COMMON | EXTRA[view]) or len(q.multi_items()) != len(q):
            raise ValueError('Unexpected or repeated activity query parameter')
        scope = ObservationScope(hours=int(q.get('hours', '24')), source_id=q.get('source_id') or None,
                                 tool_id=q.get('tool_id') or None, profile=q.get('profile') or None)
        page = Page(limit=int(q.get('limit', '50')), offset=int(q.get('offset', '0')))
        options = {name: q[name] for name in EXTRA[view] if name in q}
        data = await asyncio.to_thread(_read, request.app.state.registry, view, scope, page, options)
        return response(data)
    except (sqlite3.Error, RegistryError):
        return response({'error': 'Activity observations are unavailable'}, 503)
    except (ValueError, OverflowError):
        return response({'error': 'Invalid activity filters'}, 400)


async def analytics(request):
    return await _handle(request, 'analytics')


async def executions(request):
    return await _handle(request, 'executions')


async def calls(request):
    return await _handle(request, 'calls')
