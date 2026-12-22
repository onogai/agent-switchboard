import assert from 'node:assert/strict'
import test from 'node:test'
import { initialApprovalProfiles, quickApprovalRequest, quickApprovalWillExposeTool } from './quickApprovalModel.ts'

const profiles = ['interactive', 'unattended', 'maintenance']

const tool = ({
  id: 'chollometro/clean_url', grants: [], source_enabled: true,
  source_status: 'online', status: 'review',
})

test('quick row approval never grants a profile or adopts schemas implicitly', () => {
  assert.deepEqual(quickApprovalRequest(tool, [], profiles), {
    ids: ['chollometro/clean_url'],
    operation: 'approve',
    profiles: [],
    adopt_observed: false,
  })
  assert.equal(quickApprovalWillExposeTool(tool, [], profiles), false)
})

test('explicit requested grants approve and assign through a single atomic preview', () => {
  assert.deepEqual(quickApprovalRequest(tool, ['interactive', 'interactive'], profiles), {
    ids: ['chollometro/clean_url'],
    operation: 'approve_assign',
    profiles: ['interactive'],
    adopt_observed: false,
  })
  assert.equal(quickApprovalWillExposeTool(tool, ['interactive'], profiles), true)
})

test('already granted profiles are preserved, not resubmitted as additions', () => {
  const existing = { ...tool, grants: ['interactive'] }
  assert.deepEqual(quickApprovalRequest(existing, ['interactive'], profiles), {
    ids: ['chollometro/clean_url'],
    operation: 'approve',
    profiles: [],
    adopt_observed: false,
  })
  assert.equal(quickApprovalWillExposeTool(existing, [], profiles), true)
})

test('stale offline health does not block approved tool grants', () => {
  assert.equal(quickApprovalWillExposeTool({
    ...tool, source_status: 'offline',
  }, ['unattended'], profiles), true)
  assert.deepEqual(quickApprovalRequest(tool, ['unattended', 'not-a-profile'], profiles).profiles, ['unattended'])
})

test('only the selected enabled profile is preselected', () => {
  assert.deepEqual(initialApprovalProfiles('unattended', profiles), ['unattended'])
  assert.deepEqual(initialApprovalProfiles(null, profiles), [])
  assert.deepEqual(initialApprovalProfiles('disabled', profiles), [])
})

test('update approval preserves grants and restricted variants cannot adopt upstream', () => {
  const existing = { ...tool, grants: ['interactive'] }
  assert.deepEqual(quickApprovalRequest(existing, ['maintenance'], profiles, true), {
    ids: [tool.id], operation: 'approve_assign', profiles: ['maintenance'], adopt_observed: true,
  })
  assert.equal(quickApprovalRequest({ ...existing, parent_id: tool.id }, [], profiles, true).adopt_observed, false)
})

test('stored grants to disabled profiles do not imply prospective access', () => {
  assert.equal(quickApprovalWillExposeTool({ ...tool, grants: ['disabled'] }, [], profiles), false)
})
