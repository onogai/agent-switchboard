import assert from 'node:assert/strict'
import test from 'node:test'
import {
  approvalChanges, approvalDescription, consumeToolLink, contractChanges, contractDifferences, metadataChanges, observedContract,
  toolContractDraft, toolMetadataDraft,
} from './toolDetailsModel.ts'

const sample = () => ({
  id: 'amazon/deals', source_id: 'amazon', public_name: 'amazon_deals',
  upstream_name: 'deals', title: null, description: 'Search deals',
  effects: 'read only', aliases: ['deals'],
  status: 'review', grants: ['interactive'],
  input_schema: { type: 'object', properties: { q: { type: 'string' } } },
  output_schema: null, annotations: null, meta: null,
  observed: { inputSchema: { type: 'object', properties: { search: { type: 'string' } } },
    outputSchema: null, annotations: null },
})

test('details drafts are idempotent: simply opening and saving changes nothing', () => {
  const tool = sample()
  assert.deepEqual(metadataChanges(tool, toolMetadataDraft(tool)), {})
  assert.deepEqual(contractChanges(tool, toolContractDraft(tool)), {})
})

test('editing description alone does not silently change grants or approve review', () => {
  const tool = sample()
  const draft = { ...toolMetadataDraft(tool), description: 'New description' }
  assert.deepEqual(metadataChanges(tool, draft), { description: 'New description' })
  assert.equal(tool.status, 'review')
  assert.deepEqual(tool.grants, ['interactive'])
})

test('metadata changes are limited to explicit names, effects and aliases', () => {
  const tool = sample()
  const draft = { ...toolMetadataDraft(tool), public_name: 'new_name',
    title: 'Readable title', aliases: 'one, two, one' }
  assert.deepEqual(metadataChanges(tool, draft), {
    public_name: 'new_name', title: 'Readable title', aliases: ['one', 'two'],
  })
})

test('contract editor sends only modified schemas and supports null', () => {
  const tool = sample()
  const draft = { ...toolContractDraft(tool),
    output_schema: '{"type":"object","properties":{"ok":{"type":"boolean"}}}',
    annotations: '{"readOnlyHint":true}' }
  assert.deepEqual(contractChanges(tool, draft), {
    output_schema: { type: 'object', properties: { ok: { type: 'boolean' } } },
    annotations: { readOnlyHint: true },
  })
  assert.deepEqual(tool.grants, ['interactive'])
})

test('contract editor validates JSON shape before sending a request', () => {
  const tool = sample()
  assert.throws(() => contractChanges(tool, { ...toolContractDraft(tool),
    input_schema: '{"type":"string"}' }), /type: object/)
  assert.throws(() => contractChanges(tool, { ...toolContractDraft(tool),
    output_schema: '[1,2]' }), /JSON object/)
  assert.throws(() => contractChanges(tool, { ...toolContractDraft(tool),
    annotations: '{bad-json' }), /invalid JSON/)
})

test('observed-vs-public contract comparison ignores JSON key order', () => {
  const tool = sample()
  assert.deepEqual(contractDifferences(tool), ['input_schema'])
  tool.observed.inputSchema = { properties: { q: { type: 'string' } }, type: 'object' }
  assert.deepEqual(contractDifferences(tool), [])
  assert.deepEqual(Object.keys(observedContract(tool)),
    ['input_schema', 'output_schema', 'annotations'])
})

test('approval summarizes actual parameter and behaviour changes', () => {
  const tool = sample()
  tool.observed.inputSchema = { type: 'object', properties: {
    q: { type: 'number' }, task_id: { type: 'string' }, limit: { type: 'integer' },
  }, required: ['q', 'task_id'] }
  tool.annotations = { readOnlyHint: true }
  tool.observed.annotations = { readOnlyHint: false, destructiveHint: true }
  tool.observed.outputSchema = { type: 'object' }
  assert.deepEqual(approvalChanges(tool), [
    'No longer declares read-only access', 'Now declares potentially destructive actions',
    'Tool behaviour annotations changed', 'Parameter now required: q',
    'Added required parameter: task_id', 'Changed parameter: q',
    'Added optional parameter: limit', 'Response format changed',
  ])
  assert.deepEqual(approvalChanges({ ...tool, parent_id: 'amazon/deals' }), [])
})

test('matching contracts need no update summary and removed parameters are explicit', () => {
  const tool = sample()
  assert.deepEqual(approvalChanges(tool), ['Removed parameter: q', 'Added optional parameter: search'])
  tool.observed.inputSchema = tool.input_schema
  assert.deepEqual(approvalChanges(tool), [])
})

test('review description reflects current upstream without changing public or variant metadata', () => {
  const tool = sample()
  tool.observed.description = 'Search and purchase'
  assert.deepEqual(approvalDescription(tool), { description: 'Search and purchase', differs: true })
  assert.equal(tool.description, 'Search deals')
  assert.deepEqual(approvalDescription({ ...tool, parent_id: tool.id }), { description: 'Search deals', differs: false })
})

test('approval close and registry refresh cannot reopen a consumed URL tool link', () => {
  const link = 'switchboard/activity'
  const opened = consumeToolLink(null, link, true)
  assert.deepEqual(opened, { handled: link, open: true })
  // The dialog has closed, but the router still has the old query parameter.
  assert.deepEqual(consumeToolLink(opened.handled, link, true), { handled: link, open: false })
  // A fresh Registry result before navigation completes must not reopen it.
  assert.deepEqual(consumeToolLink(opened.handled, link, true), { handled: link, open: false })
  const cleared = consumeToolLink(opened.handled, null, false)
  assert.deepEqual(cleared, { handled: null, open: false })
  assert.deepEqual(consumeToolLink(cleared.handled, link, true), opened)
})

test('deep links wait for discovery data; explicit opens preserve the selected profile', () => {
  const link = 'switchboard/activity'
  assert.deepEqual(consumeToolLink(null, link, false), { handled: null, open: false })
  assert.deepEqual(consumeToolLink(null, link, true), { handled: link, open: true })
  assert.deepEqual(consumeToolLink(link, link, true), { handled: link, open: false })
  assert.deepEqual(consumeToolLink(link, 'other/tool', true), { handled: 'other/tool', open: true })
})
