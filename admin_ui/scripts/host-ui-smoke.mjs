// Focused browser interaction check against the built Manager and deterministic HTTP fixtures.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { setTimeout as sleep } from 'node:timers/promises'
import { chromium } from 'playwright'

const base = 'http://127.0.0.1:4173'
const server = spawn(process.execPath, ['node_modules/vite/bin/vite.js', 'preview', '--host', '127.0.0.1', '--port', '4173', '--strictPort'], { stdio: 'inherit' })
const bundled = JSON.parse(readFileSync(new URL('../src/hostBundledRecipes.json', import.meta.url), 'utf8'))
const recipes = {}, installations = [], operations = [], requests = [], processes = []
let serial = 0, decisions = 0
const browser = await chromium.launch({ headless: true })
try {
  let ready = false
  for (let i = 0; i < 80; i++) {
    try { if ((await fetch(base + '/admin/')).ok) { ready = true; break } } catch {}
    await sleep(250)
  }
  assert.ok(ready, 'Manager preview did not start')
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } })
  const errors = []
  page.on('pageerror', error => errors.push(error.message))
  await page.route('**/admin/api/**', async route => {
    const req = route.request()
    const path = new URL(req.url()).pathname.replace('/admin/api', '')
    const method = req.method()
    const body = req.postDataJSON()
    const respond = (json, status = 200) => route.fulfill({ json, status })
    if (path === '/session') return respond({ authenticated: true, pin_required: true, csrf_token: 'fixture-csrf' })
    if (path === '/addon-ui') return respond({ panels: [] })
    if (path === '/host/recipes') return respond({ recipes })
    if (path.startsWith('/host/recipes/') && method === 'PUT') {
      const id = path.split('/').at(-1)
      if (new URL(req.url()).searchParams.get('create_only') === '1' && recipes[id]) return respond({ error: 'Recipe already exists' }, 400)
      recipes[id] = { ...body, id }
      return respond(recipes[id])
    }
    if (path === '/host/installed') return respond({ installations })
    if (path === '/host/runtime') return respond({ activation_requested: true, physical_execution_permitted: true, observed: { phase: 'active', reachable: true, processes }, requests })
    if (path === '/host/operations') {
      if (method === 'GET') return respond({ operations })
      if (body.target === 'youtube') return respond({ error: 'Host identity conflicts with an existing source' }, 400)
      const id = 'op' + ++serial
      const installed = installations.find(row => row.installation.id === body.target)
      const snapshot = { recipe_id: body.recipe_id, recipe: body.action === 'uninstall' ? null : { ...recipes[body.recipe_id], id: body.target }, expected_revision: 0, plan: { warnings: ['Review dependency versions'], ...(body.action === 'uninstall' ? { installed_recipe: installed.recipe } : {}) } }
      const op = { id, target: body.target, action: body.action, status: 'pending', phase: 'approval', digest: 'digest-' + id, outcome: null, snapshot, decision_current: true }
      operations.unshift(op)
      return respond(op, 201)
    }
    if (path.startsWith('/host/operations/')) {
      const op = operations.find(item => item.id === path.split('/')[3])
      assert.ok(op)
      if (method === 'GET') return respond(op)
      assert.equal(req.headers()['x-csrf-token'], 'fixture-csrf')
      assert.equal(body.digest, op.digest)
      assert.equal(typeof body.approve, 'boolean')
      assert.equal(op.status, 'pending')
      decisions++
      op.status = body.approve ? 'approved' : 'rejected'
      op.phase = body.approve ? 'queued' : 'finished'
      return respond(op)
    }
    if (path === '/host/lifecycle') {
      const row = installations.find(item => item.installation.id === body.target)
      const process = processes.find(item => item.id === body.target)
      row.installation.enabled = body.action === 'stop' ? 0 : 1
      row.deployment.gate_closed = body.action === 'stop' ? 1 : 0
      process.status = body.action === 'stop' ? 'stopped' : 'running'
      const request = { id: 'life' + ++serial, ...body, status: 'succeeded', outcome: 'Fixture transition complete' }
      requests.unshift(request)
      return respond({ ...request, status: 'queued' }, 202)
    }
    return respond({ error: 'Unexpected fixture request: ' + method + ' ' + path }, 404)
  })
  const button = (name, root = page) => root.getByRole('button', { name, exact: true })
  const dialog = () => page.getByRole('dialog').last()
  const waitText = async (value, root = page) => root.getByText(value, { exact: true }).first().waitFor({ state: 'visible' })
  const complete = op => {
    op.status = 'succeeded'; op.phase = 'finished'; op.outcome = 'Fixture operation completed'; op.deployment_committed = true
    if (op.action === 'uninstall') {
      installations.splice(installations.findIndex(item => item.installation.id === op.target), 1)
      const process = processes.findIndex(item => item.id === op.target)
      if (process >= 0) processes.splice(process, 1)
      return
    }
    const recipe = op.snapshot.recipe
    installations.push({ installation: { id: op.target, installed: 1, enabled: 1, revision: 1, deferred_operation: null }, deployment: { gate_closed: 0, committed_version: op.id }, recipe, recipe_id: op.snapshot.recipe_id, commit: recipe.commit, endpoint: 'http://mcp-host:8100/mcp', source_enabled: true, source_status: 'online', last_discovery: '2026-12-10' })
    processes.push({ id: op.target, status: 'running', pid: 12 })
  }
  const installFromCatalog = async id => {
    const row = page.getByTestId('host-recipe-' + id)
    await row.getByRole('button', { name: 'Install', exact: true }).click()
  }

  await page.goto(base + '/admin/host')
  await waitText('Runtime active')
  await button('Install MCP').click()
  await waitText('Import or create a recipe first.', dialog())
  await button('Recipes', dialog()).click()
  for (const id of Object.keys(bundled)) {
    await button('Import recipe', page.getByTestId('host-bundled-' + id)).click()
    await page.getByTestId('host-recipe-' + id).waitFor()
    await page.getByTestId('host-bundled-' + id).waitFor({ state: 'detached' })
  }
  await installFromCatalog('youtube')
  await button('Review plan', dialog()).click()
  await dialog().getByText(/This installation ID belongs to an existing MCP or add-on/).waitFor()
  await dialog().getByRole('textbox', { name: 'Installation ID' }).fill('youtube2')
  await button('Review plan', dialog()).click()
  await waitText('Review dependency versions', dialog())
  await button('Review later', dialog()).click()
  assert.equal(decisions, 0, 'Closing a plan must not approve it')
  await button('Review').first().click()
  await button('Reject request', dialog()).click()
  await waitText('Rejected', dialog())
  await button('Close', dialog()).click()

  await installFromCatalog('youtube')
  await dialog().getByRole('textbox', { name: 'Installation ID' }).fill('youtube2')
  await button('Review plan', dialog()).click()
  await dialog().getByText('Technical plan and digest', { exact: true }).click()
  await waitText('Digest: ' + operations[0].digest, dialog())
  await button('Approve exact plan', dialog()).click()
  await dialog().getByRole('progressbar').waitFor()
  complete(operations[0])
  await waitText('Committed', dialog())
  await button('Close', dialog()).click()

  await page.setViewportSize({ width: 390, height: 844 })
  await installFromCatalog('finance')
  await button('Review plan', dialog()).click()
  await button('Approve exact plan', dialog()).click()
  await dialog().getByRole('progressbar').waitFor()
  complete(operations[0])
  await waitText('Committed', dialog())
  await button('Close', dialog()).click()
  await page.getByRole('tab', { name: 'Installed', exact: true }).click()
  await page.getByText('Ready', { exact: true }).first().waitFor()
  for (const width of [390, 1280, 1920]) {
    await page.setViewportSize({ width, height: 844 })
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), 'Page overflows at ' + width)
    const row=page.getByTestId('host-installed-youtube2')
    const bounds=await row.boundingBox()
    assert.ok(bounds && bounds.x>=0 && bounds.x+bounds.width<=width+1)
    if(width===1920) {
      assert.ok(bounds.width<=1441 && Math.abs(bounds.x-(width-bounds.x-bounds.width))<=2,'Host must share centered Gateway width')
      assert.ok(bounds.height<=64,'Installed row must remain compact')
    }
    const header=page.getByText('Installed MCPs',{exact:true})
    if(width>=1280)await header.waitFor()
  }
  await page.setViewportSize({width:1280,height:844})
  const more = () => page.getByRole('button', { name: 'More actions: youtube2', exact: true })
  await more().click()
  await page.getByRole('menuitem', { name: 'Update', exact: true }).click()
  await dialog().getByText(/Current commit:/).waitFor()
  await dialog().getByText(/Pinned commit:/).waitFor()
  await button('Cancel', dialog()).click()
  const youtubeRow = () => page.getByTestId('host-installed-youtube2')
  await youtubeRow().getByRole('button', { name: 'Stop', exact: true }).click()
  await button('Confirm', dialog()).click()
  await youtubeRow().getByText('Stopped', { exact: true }).waitFor()
  await more().click()
  await page.getByRole('menuitem', { name: 'Uninstall', exact: true }).click()
  await dialog().getByText(/retains persistent data/).waitFor()
  await button('Review plan', dialog()).click()
  await button('Approve exact plan', dialog()).click()
  await dialog().getByRole('progressbar').waitFor()
  complete(operations[0])
  await waitText('Uninstalled', dialog())
  await button('Close', dialog()).click()
  await more().waitFor({ state: 'detached' })
  assert.equal(decisions, 4)
  assert.deepEqual(errors, [])
  console.log('PASS: rendered Manager desktop/narrow install, collision, reject, approval, update selection, stop and uninstall')
} finally {
  await browser.close()
  server.kill()
}
