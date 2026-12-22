import assert from 'node:assert/strict'
import test from 'node:test'
import { createBulkPreviewGuard, groupGatewayTools, isGroupExpanded, isToolAvailable, grantLabel, toggleGroupExpanded, toggleSelectedIds, toolAccessCounts, updatedGrants, visibleSelectionIds } from './gatewayMatrixModel.ts'

const tool = (source, name, grants = [], status = 'active') => ({
  id: `${source}/${name}`, source_id: source, public_name: name, title: null,
  description: 'A tool', effects: 'none', status, grants,
  executable_profiles: status === 'active' ? [...grants] : [],
  source_enabled: true, source_status: 'online',
})
const sources = [
  { id: 'zeta', enabled: true, status: 'online' },
  { id: 'alpha', enabled: false, status: 'offline' },
]
const tools = [
  tool('zeta', 'weather', ['interactive']),
  tool('alpha', 'inspect', ['unattended', 'interactive'], 'review'),
  tool('alpha', 'analyze'),
  tool('zeta', 'fetch', ['interactive']),
]
const all = { query: '', sourceId: 'all', profile: 'all', access: 'all' }

test('source grouping is stable and sorted and retains source status', () => {
  const grouped = groupGatewayTools(tools, sources, all)
  assert.deepEqual(grouped.map(g => g.id), ['alpha', 'zeta'])
  assert.deepEqual(grouped[0].tools.map(t => t.public_name), ['analyze', 'inspect'])
  assert.equal(grouped[0].enabled, false)
  assert.equal(grouped[0].status, 'offline')
  assert.equal(tools[0].public_name, 'weather') // input order not mutated
})

test('quick filters combine query, upstream and profile', () => {
  const grouped = groupGatewayTools(tools, sources, {
    query: 'INS', sourceId: 'alpha', profile: 'interactive', access: 'granted',
  })
  assert.deepEqual(grouped.map(g => g.tools.map(t => t.public_name)), [['inspect']])
  assert.deepEqual(groupGatewayTools(tools, sources, { ...all, profile: 'unattended' })
    .flatMap(g => g.tools.map(t => t.public_name)), ['inspect'])
})

test('ungranted and needs-review selections are separate', () => {
  assert.deepEqual(groupGatewayTools(tools, sources, { ...all, access: 'ungranted' })
    .flatMap(g => g.tools.map(t => t.public_name)), ['analyze'])
  assert.deepEqual(groupGatewayTools(tools, sources, { ...all, access: 'review' })
    .flatMap(g => g.tools.map(t => t.public_name)), ['inspect'])
})

test('grant changes are immutable, idempotent and preserve other profiles', () => {
  const old = ['interactive', 'future-profile']
  assert.deepEqual(updatedGrants(old, 'unattended', true), ['future-profile', 'interactive', 'unattended'])
  assert.deepEqual(updatedGrants(old, 'interactive', false), ['future-profile'])
  assert.deepEqual(updatedGrants(old, 'interactive', true), ['future-profile', 'interactive'])
  assert.deepEqual(old, ['interactive', 'future-profile'])
})

test('unknown source in tools does not disappear', () => {
  const groups = groupGatewayTools([tool('new', 'hello')], sources, all)
  assert.equal(groups.length, 1)
  assert.equal(groups[0].id, 'new')
})

test('late preview response is rejected when the filtered selection changes', async () => {
  const guard = createBulkPreviewGuard()
  const issued = guard.begin()
  let resolveRequest
  const request = new Promise(resolve => { resolveRequest = resolve })
  let shownPreview = null
  const onResponse = request.then(result => {
    if (guard.accepts(issued)) shownPreview = result
  })
  guard.invalidate() // user changed the upstream/search/status filter
  resolveRequest({ ids: ['alpha/inspect'] })
  await onResponse
  assert.equal(shownPreview, null)

  const newer = guard.begin()
  assert.equal(guard.accepts(issued), false)
  assert.equal(guard.accepts(newer), true)
  guard.invalidate() // reset filters must invalidate as well
  assert.equal(guard.accepts(newer), false)
})

test('grants support arbitrary user-defined profile names', () => {
  assert.deepEqual(updatedGrants([], 'maintenance', true), ['maintenance'])
})

test('catalog filters show approved and review tools without missing records', () => {
  const sample = [
    tool('zeta', 'approved', ['interactive']),
    tool('zeta', 'review_item', [], 'review'),
    tool('zeta', 'no_grant'),
    { ...tool('zeta', 'offline_item', ['unattended']), source_status: 'offline' },
  ]
  const names = access => groupGatewayTools(sample, sources, { ...all, access })
    .flatMap(group => group.tools.map(item => item.public_name))
  assert.deepEqual(names('review'), ['review_item'])
  assert.deepEqual(names('ungranted'), ['no_grant', 'review_item'])
  assert.equal(isToolAvailable(sample[0]), true)
  assert.equal(isToolAvailable(sample[3]), true)
  assert.deepEqual(toolAccessCounts(sample), { review: 1, ungranted: 2 })
})

test('bulk selection is explicit and immutable across row/group actions', () => {
  const groups = groupGatewayTools(tools, sources, all)
  const ids = visibleSelectionIds(groups)
  assert.equal(ids.length, 4)
  let chosen = []
  assert.deepEqual(chosen, []) // Filtered rows are not implicitly selected.
  chosen = toggleSelectedIds(chosen, [ids[0]], true)
  assert.deepEqual(chosen, [ids[0]])
  chosen = toggleSelectedIds(chosen, ids.slice(0, 2), true)
  assert.deepEqual(chosen, ids.slice(0, 2).sort())
  chosen = toggleSelectedIds(chosen, [ids[0]], false)
  assert.deepEqual(chosen, [ids[1]])
  chosen = toggleSelectedIds(chosen, ids, false)
  assert.deepEqual(chosen, [])
  assert.equal(ids.length, 4) // Input not mutated.
})

test('explicit selection and a late preview cannot accidentally expand to filtered tools', async () => {
  const guard = createBulkPreviewGuard()
  const groups = groupGatewayTools(tools, sources, all)
  const ids = visibleSelectionIds(groups)
  const chosen = toggleSelectedIds([], [ids[0]], true)
  assert.equal(chosen.length, 1)
  const previewIssue = guard.begin()
  guard.invalidate() // A filter change or group selection change happened.
  assert.equal(guard.accepts(previewIssue), false)
  const next = guard.begin()
  assert.equal(guard.accepts(next), true)
  assert.notDeepEqual(chosen, ids)
})

test('all MCP groups start collapsed, can expand individually, and collapse again', () => {
  const groups = groupGatewayTools(tools, sources, all)
  const initial = []
  assert.ok(groups.every(group => !isGroupExpanded(initial, group.id)))
  const first = toggleGroupExpanded(initial, groups[0].id)
  assert.deepEqual(first, [groups[0].id])
  assert.ok(isGroupExpanded(first, groups[0].id))
  assert.ok(!isGroupExpanded(first, groups[1].id))
  assert.deepEqual(toggleGroupExpanded(first, groups[0].id), [])
  assert.deepEqual(initial, []) // Input remains unchanged.
})

test('expand all and collapse all change visibility, not selected bulk IDs', () => {
  const groups = groupGatewayTools(tools, sources, all)
  const selected = toggleSelectedIds([], [groups[0].tools[0].id], true)
  const expanded = groups.map(group => group.id)
  assert.ok(groups.every(group => isGroupExpanded(expanded, group.id)))
  assert.ok(groups.every(group => !isGroupExpanded([], group.id)))
  assert.deepEqual(selected, [groups[0].tools[0].id])
})

test('source-scoped matrix cannot select tools from another MCP', () => {
  const rows = [
    tool('carjet', 'faq', ['interactive']),
    tool('amazon', 'search', ['interactive']),
    tool('carjet', 'details', [], 'review'),
  ]
  const scoped = groupGatewayTools(rows,
    [{ id: 'carjet', enabled: true, status: 'online' }],
    { query: '', sourceId: 'carjet', profile: 'all', access: 'all' })
  assert.deepEqual(scoped.map(group => group.id), ['carjet'])
  assert.deepEqual(visibleSelectionIds(scoped), ['carjet/details', 'carjet/faq'])
  assert.ok(visibleSelectionIds(scoped).every(id => id.startsWith('carjet/')))
})


test('blocked stored grants remain distinct from executable profiles', () => {
  const blocked = { ...tool('zeta', 'blocked', ['interactive']), executable_profiles: [] }
  assert.equal(isToolAvailable(blocked), false)
  assert.equal(grantLabel(blocked, 'interactive'), 'On · Blocked')
  assert.equal(grantLabel(blocked, 'unattended'), 'Off')
  assert.equal(grantLabel(tools[0], 'interactive'), 'On')
  assert.equal(toolAccessCounts([blocked]).ungranted, 0)
})
