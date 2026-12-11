import assert from 'node:assert/strict'
import test from 'node:test'
import { installationActions, installationStatus, isOpenOperation, pendingOperation, recipeName, runtimeAccepting, validHostId, visibleInstallation } from './hostViewModel.ts'

const row = overrides => ({ installation: { id: 'youtube2', installed: 1, enabled: 1, deferred_operation: null }, deployment: { committed_version: 'version', gate_closed: 0 }, source_enabled: true, source_status: 'online', last_discovery: '2026-12-10', ...overrides })
const runtime = overrides => ({ activation_requested: true, physical_execution_permitted: true, observed: { phase: 'active', reachable: true, processes: [{ id: 'youtube2', status: 'running' }] }, requests: [], ...overrides })
const op = overrides => ({ target: 'youtube2', action: 'update', status: 'pending', ...overrides })

test('Ready requires active runtime, current committed open gate, enabled source and live discovery', () => {
  assert.equal(installationStatus(row(), runtime(), []).label, 'Ready')
  for (const candidate of [
    row({ deployment: { committed_version: 'version', gate_closed: 1 } }),
    row({ deployment: { committed_version: null, gate_closed: 0 } }),
    row({ source_enabled: false }),
    row({ source_status: 'offline' }),
    row({ last_discovery: null }),
  ]) assert.notEqual(installationStatus(candidate, runtime(), []).label, 'Ready')
  for (const state of [
    undefined,
    runtime({ physical_execution_permitted: false }),
    runtime({ activation_requested: false }),
    runtime({ observed: { phase: 'active', reachable: false, processes: [{ id: 'youtube2', status: 'running' }] } }),
    runtime({ observed: { phase: 'active', reachable: true, processes: [{ id: 'youtube2', status: 'failed' }] } }),
  ]) assert.notEqual(installationStatus(row(), state, []).label, 'Ready')
})

test('row lifecycle and deployment actions follow effective intent', () => {
  assert.deepEqual(installationActions(row(), runtime(), []), { start: false, stop: true, restart: true, update: true, uninstall: true })
  const stopped = row({ installation: { ...row().installation, enabled: 0 } })
  assert.equal(installationStatus(stopped, runtime(), []).label, 'Stopped')
  assert.deepEqual(installationActions(stopped, runtime(), []), { start: true, stop: false, restart: false, update: true, uninstall: true })
  const deferred = row({ installation: { ...row().installation, deferred_operation: 'op' } })
  assert.equal(installationStatus(deferred, runtime(), []).label, 'Waiting for activation')
  assert.equal(installationActions(deferred, runtime(), []).uninstall, false)
  assert.equal(installationActions(deferred, runtime(), []).start, true)
  const pending = runtime({ requests: [{ target: 'youtube2', action: 'stop', status: 'queued' }] })
  assert.equal(installationStatus(row(), pending, []).label, 'Stopping')
  assert.deepEqual(installationActions(row(), pending, []), { start: false, stop: false, restart: false, update: false, uninstall: false })
  assert.equal(runtimeAccepting(runtime({ requests: [{ target: null, action: 'disable', status: 'queued' }] })), false)
})

test('deployment progress wins over outstanding approval; stale requests do not block recovery', () => {
  const running = op({ status: 'running' })
  const stale = op({ decision_current: false })
  assert.equal(isOpenOperation(stale), false)
  assert.equal(pendingOperation([op(), running], 'youtube2'), running)
  assert.equal(installationStatus(row(), runtime(), [running]).label, 'Updating')
  assert.equal(installationActions(row(), runtime(), [running]).uninstall, false)
  assert.equal(installationActions(row(), runtime(), [stale]).uninstall, true)
})

test('retained uninstalled rows disappear while committed/deferred rows stay visible', () => {
  const uninstalled = row({ installation: { ...row().installation, installed: 0 }, deployment: { committed_version: null, gate_closed: 1 } })
  assert.equal(visibleInstallation(uninstalled), false)
  assert.equal(visibleInstallation({ ...uninstalled, installation: { ...uninstalled.installation, deferred_operation: 'op' } }), true)
  assert.equal(visibleInstallation(row()), true)
  assert.equal(recipeName(null, 'youtube2'), 'youtube2')
  assert.equal(recipeName({ display_name: 'YouTube' }, 'youtube2'), 'YouTube')
  assert.equal(validHostId('youtube2'), true)
  assert.equal(validHostId('YouTube/2'), false)
})
