import assert from 'node:assert/strict'
import test from 'node:test'
import { adminApi, clearAdminCsrf } from './adminApi.ts'

test('Host approval sends the exact reviewed digest and CSRF token, not a mutable recipe', async t => {
  clearAdminCsrf()
  t.after(clearAdminCsrf)
  const calls = []
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    calls.push({ url, init })
    if (url.endsWith('/session')) return Response.json({ csrf_token: 'fixture-csrf' })
    return Response.json({ status: 'approved' })
  })
  const operation = { id: 'fixture-op', digest: 'reviewed-digest', snapshot: { recipe: { commit: 'a'.repeat(40) } } }
  assert.deepEqual(await adminApi.hostDecision(operation, true), { status: 'approved' })
  assert.equal(calls.length, 2)
  assert.ok(calls[0].url.endsWith('/session'))
  assert.ok(calls[1].url.endsWith('/host/operations/fixture-op/decision'))
  assert.equal(calls[1].init.method, 'POST')
  assert.equal(calls[1].init.credentials, 'same-origin')
  assert.equal(calls[1].init.headers['X-CSRF-Token'], 'fixture-csrf')
  assert.deepEqual(JSON.parse(calls[1].init.body), { digest: 'reviewed-digest', approve: true })
  await adminApi.hostDecision(operation, false)
  assert.deepEqual(JSON.parse(calls[2].init.body), { digest: 'reviewed-digest', approve: false })
})

test('Host lifecycle sends targeted or global intent without client-side approval', async t => {
  clearAdminCsrf()
  t.after(clearAdminCsrf)
  const calls = []
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    if (url.endsWith('/session')) return Response.json({ csrf_token: 'fixture-csrf' })
    calls.push({ url, init })
    return Response.json({ status: 'queued' })
  })
  await adminApi.hostLifecycle('stop', 'fixture')
  await adminApi.hostLifecycle('enable')
  assert.ok(calls.every(call => call.url.endsWith('/host/lifecycle')))
  assert.deepEqual(calls.map(call => JSON.parse(call.init.body)), [
    { action: 'stop', target: 'fixture' }, { action: 'enable' },
  ])
})
