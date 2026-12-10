import assert from 'node:assert/strict'
import test from 'node:test'
import { isRefreshBlocked, nextExpandedMcp, upstreamEndpoint, upstreamItems, visibleUpstreams } from './upstreamPanelModel.ts'

const source = (id, status = 'online', enabled = true, url = `http://${id}:8000/[hidden]`) => ({
  id, kind: 'http', enabled, status, url, auth_type: 'none', auth_configured: false,
  checked_at: null, error: null,
})
const tool = (sourceId, status = 'active', grants = ['interactive'], eligible = status === 'active' ? grants : []) => ({
  id: `${sourceId}/${status}`, source_id: sourceId, status, grants, executable_profiles: eligible,
})

test('source overview counts approved callable grants regardless of cached health', () => {
  const items = upstreamItems([
    source('ready'), source('down', 'offline'), source('disabled', 'online', false),
  ], [
    tool('ready'), tool('ready', 'review'),
    tool('down'), tool('disabled', 'active', ['interactive'], []),
  ])
  const ready = items.find(item => item.source.id === 'ready')
  assert.equal(ready.total, 2)
  assert.equal(ready.active, 1)
  assert.equal(ready.review, 1)
  assert.equal(ready.available, 1)
  assert.equal(items.find(item => item.source.id === 'down').available, 1)
  assert.equal(items.find(item => item.source.id === 'disabled').available, 0)
  assert.deepEqual(items.map(item => item.source.id), ['down', 'ready', 'disabled'])
})

test('search and filters find attention, online, disabled, and origin', () => {
  const items = upstreamItems([
    source('alpha'), source('beta', 'offline'), source('gamma', 'online', false),
    source('delta', 'pending'),
  ], [])
  assert.deepEqual(visibleUpstreams(items, '', 'attention').map(item => item.source.id), ['beta', 'delta'])
  assert.deepEqual(visibleUpstreams(items, '', 'online').map(item => item.source.id), ['alpha'])
  assert.deepEqual(visibleUpstreams(items, '', 'disabled').map(item => item.source.id), ['gamma'])
  assert.deepEqual(visibleUpstreams(items, 'ALPHA:8000', 'all').map(item => item.source.id), ['alpha'])
})

test('private source paths are never displayed in the card endpoint summary', () => {
  const value = source('private', 'online', true, 'https://private.example:8443/top-secret/path')
  assert.equal(upstreamEndpoint(value), 'private.example:8443')
  assert.equal(upstreamEndpoint(source('local', 'online', true, null)), 'Built-in · local')
  assert.equal(upstreamEndpoint(source('bad', 'offline', true, 'not a url')), 'Endpoint configured')
})

test('source review status is surfaced even when the upstream is online', () => {
  const items = upstreamItems([source('a')], [tool('a', 'review', [])])
  assert.equal(items[0].requiresAttention, true)
  assert.equal(items[0].available, 0)
})

test('Switchboard and registered add-ons stay pinned above upstreams regardless of health', () => {
  const addon = (id, status = 'online', enabled = true) => ({
    ...source(id, status, enabled),
    addon: { instance: id, id, name: id },
  })
  const values = upstreamItems([
    { ...source('switchboard', 'offline', false, null), kind: 'control', label: 'Switchboard Control' },
    source('amazon', 'offline'),
    addon('telegram', 'online', false),
    source('tasks', 'offline'), // Same name as an add-on, but no trusted metadata.
    addon('knowledge', 'online'),
    { ...source('other', 'online'), label: 'Car rental search' },
  ], [])
  assert.deepEqual(values.map(item => item.source.id),
    ['switchboard', 'knowledge', 'telegram', 'amazon', 'tasks', 'other'])
  assert.deepEqual(visibleUpstreams(values, 'car rental', 'all').map(item => item.source.id), ['other'])
  assert.deepEqual(visibleUpstreams(values, '', 'online').map(item => item.source.id), ['knowledge', 'other'])
})

test('rate-limited source retains approved tools and surfaces diagnostic attention', () => {
  const values = upstreamItems(
    [{ ...source('carjet', 'rate_limited'), retry_after: '2026-11-22T00:00:00Z' }],
    [tool('carjet')],
  )
  assert.equal(values[0].available, 1)
  assert.equal(values[0].requiresAttention, true)
  assert.equal(visibleUpstreams(values, '', 'attention')[0].source.id, 'carjet')
})

test('searching tool names finds the parent MCP without a separate tool page', () => {
  const sources = [source('amazon'), source('wallapop')]
  const tools = [{
    ...tool('wallapop'), id: 'wallapop/search',
    public_name: 'wallapop_search', description: 'Search classified listings',
  }]
  const items = upstreamItems(sources, tools)
  assert.deepEqual(visibleUpstreams(items, 'classified', 'all').map(item => item.source.id), ['wallapop'])
  assert.deepEqual(visibleUpstreams(items, 'wallapop_search', 'all').map(item => item.source.id), ['wallapop'])
  assert.deepEqual(visibleUpstreams(items, 'amazon', 'all').map(item => item.source.id), ['amazon'])
})

test('review and ungranted filters are MCP-scoped and never select unrelated tools', () => {
  const items = upstreamItems([source('reviewed'), source('missing'), source('clean')], [
    tool('reviewed', 'review', []),
    tool('missing', 'active', []),
    tool('clean', 'active', ['interactive']),
  ])
  assert.deepEqual(visibleUpstreams(items, '', 'review').map(item => item.source.id), ['reviewed'])
  assert.deepEqual(visibleUpstreams(items, '', 'ungranted').map(item => item.source.id), ['missing'])
})

test('MCP accordion has at most one expanded workspace', () => {
  assert.equal(nextExpandedMcp(null, 'carjet'), 'carjet')
  assert.equal(nextExpandedMcp('carjet', 'wallapop'), 'wallapop')
  assert.equal(nextExpandedMcp('wallapop', 'wallapop'), null)
})

test('header Refresh protects Retry-After but stale offline never blocks manual discovery', () => {
  const now = Date.parse('2026-11-21T20:00:00Z')
  assert.equal(isRefreshBlocked({ enabled: false, status: 'online', retry_after: null }, now), true)
  assert.equal(isRefreshBlocked({ enabled: true, status: 'offline', retry_after: null }, now), false)
  assert.equal(isRefreshBlocked({ enabled: true, status: 'pending', retry_after: null }, now), false)
  assert.equal(isRefreshBlocked({
    enabled: true, status: 'rate_limited', retry_after: '2026-11-22T00:00:00Z',
  }, now), true)
  assert.equal(isRefreshBlocked({
    enabled: true, status: 'rate_limited', retry_after: '2026-11-21T19:00:00Z',
  }, now), false)
  assert.equal(isRefreshBlocked({
    enabled: true, status: 'rate_limited', retry_after: null,
  }, now), false)
})
