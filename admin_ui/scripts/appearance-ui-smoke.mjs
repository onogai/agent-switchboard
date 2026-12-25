// Real shipped first-party panels, pinned by frontend-ci.yml. All HTTP data is synthetic.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { readFileSync, mkdirSync } from 'node:fs'
import { resolve } from 'node:path'
import { setTimeout as sleep } from 'node:timers/promises'
import { chromium, webkit } from 'playwright'

const base = 'http://127.0.0.1:4173'
const tasks = resolve('../appearance-fixtures/tasks/ui')
const telegram = resolve('../appearance-fixtures/telegram/telegram_service/admin_ui.html')
const output = resolve('appearance-screenshots')
mkdirSync(output, { recursive: true })
const server = spawn(process.execPath, ['node_modules/vite/bin/vite.js', 'preview', '--host', '127.0.0.1', '--port', '4173', '--strictPort'], { stdio: 'inherit' })
const key = 'switchboard.admin.theme'
const panels = [{instance:'tasks',title:'Tasks'},{instance:'telegram',title:'Telegram'},{instance:'legacy',title:'Legacy'}]
const metric = {total:42,samples:1,average:42,average_per_completed_job:42,completed_samples:1}
const metrics = Object.fromEntries(['input','cached','uncached','output','reasoning','duration_seconds'].map(k=>[k,metric]))
const quota = [{account:'a',window:'weekly',total:3,samples:1,eligible:2,average:3,average_per_completed_job:3,completed_samples:1}]
const total = {runs:{completed:1,failed:0,cancelled:0},executed_runs:1,unstarted_cancelled:0,executions:1,no_runner_runs:0,jobs_with_telemetry:1,unknown_account_executions:0,metrics,cache_ratio:.4,quota}
const usage = url=>({
  scope:{account:url.searchParams.get('account'),task:null}, accounts:[{id:'a',label:'Codex fixture'}],
  gauges:[{account:'a',window:'weekly',used_percent:30,remaining_percent:70,status:'observed',reset_at:null,fetched_at:null}],
  total, coverage:{uncertain:true,start:null,last_drained:null,retention_days:180,ambiguous_rows:0,missing_job_facts:0,terminal_without_completion:0},
  series:[{start:'2026-12-01T10:00:00Z',...total,utilization:[]},{start:'2026-12-01T11:00:00Z',...total,utilization:[]}],
  tasks:[],task_count:0,next_offset:null,models:[],models_truncated:false,
})
const activityMetrics = {observed_calls:1,success_calls:1,error_calls:0,cancelled_calls:0,unknown_outcome_calls:0,error_rate:0,avg_duration_ms:42,known_response_calls:1,avg_response_bytes:120,total_response_bytes:120}
const activityStart = Date.parse('2026-12-10T10:00:00Z')
const activitySeries = Array.from({length:24},(_,i)=>({
  bucket:(activityStart+i*3600000)/1000,start:new Date(activityStart+i*3600000).toISOString(),
  end:new Date(activityStart+(i+1)*3600000).toISOString(),partial:false,
  observed_calls:i===23?1:0,success_calls:i===23?1:0,error_calls:0,cancelled_calls:0,unknown_outcome_calls:0,
}))
const activityAnalytics = {
  total:1,offset:0,limit:50,next_offset:null,offset_capped:false,
  bounds:{start:activitySeries[0].start,end:activitySeries.at(-1).end},
  filters:{source_id:['appearance'],tool_id:['appearance/read'],profile:['unattended']},
  truncated_filters:[],source_labels:{appearance:'Appearance fixture MCP'},profile_labels:{unattended:'Unattended'},tool_labels:{},
  summary:activityMetrics,error_breakdown:{},series:activitySeries,
  rows:[{...activityMetrics,group_id:'appearance',source_id:'appearance',p95_duration_ms:42}],
}
const managerData = {
  '/addon-ui':{panels},
  '/gateway/profiles':{profiles:[]},'/gateway/sources':{sources:[]},'/gateway/tools':{tools:[]},
  '/gateway/activity/sources':{sources:[]},
  '/gateway/activity/analytics':activityAnalytics,
  '/gateway/oauth':{configured:false,public_origin:'',client_id:'',allowed_email:'',client_secret_configured:false},
  '/security/ingress':{configured:false,policy:{require_https:false,allowed_ips:null,trusted_proxies:[]}},
  '/host/recipes':{recipes:{}},'/host/installed':{installations:[]},'/host/operations':{operations:[]},
  '/host/runtime':{activation_requested:true,physical_execution_permitted:true,observed:{phase:'active',reachable:true,processes:[]},requests:[]},
}
const bot = {id:'bot',label:'Fixture bot',username:'fixture',enabled:true}
const alias = {alias:'fixture',label:'Fixture chat',chat_type:'private',chat_id:'123',enabled:true,bot_enabled:true,inbox_enabled:false,inbox_pending:0}
const telegramData = {bots:{bots:[bot]},chat_aliases:{chat_aliases:[alias]},discovered:{chats:[]},sends:{sends:[]}}
const names = ['page','surface','raised','text','muted','border','control-border','accent','on-accent','hover','success','warning','error']
const palette = {
 light:['#f5f7fb','#ffffff','#ffffff','#17243a','#5f6e84','#e4e9f1','#7c8b9e','#2456a7','#ffffff','#edf2fa','#22734a','#8a5700','#b23737'],
 dark:['#101722','#182231','#202d3f','#edf2f8','#aebbd0','#354459','#8494aa','#8cb8ff','#10213a','#26354a','#83d6aa','#f1c47a','#f0a0a0'],
}
const rgb = hex=> 'rgb('+[1,3,5].map(i=>parseInt(hex.slice(i,i+2),16)).join(', ')+')'
function contrast(a,b) {
  const lum = hex=>[1,3,5].map(i=>parseInt(hex.slice(i,i+2),16)/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4).reduce((s,v,i)=>s+v*[.2126,.7152,.0722][i],0)
  const l=[lum(a),lum(b)].sort((a,b)=>a-b);return (l[1]+.05)/(l[0]+.05)
}
async function ready() {
  for(let i=0;i<80;i++){try{if((await fetch(base+'/admin/')).ok)return}catch{}await sleep(250)}
  throw Error('Manager preview did not start')
}
async function fixtures(page, requests, options={}) {
  await page.route('**/admin/api/**',route=>{
    const p=new URL(route.request().url()).pathname.slice('/admin/api'.length)
    const value=p==='/session'?{authenticated:!options.login,pin_required:!options.noPin,csrf_token:'fixture'}:managerData[p]
    return route.fulfill(value?{json:value}:{status:404,json:{error:'Unexpected fixture: '+p}})
  })
  await page.route(/\/(?:admin\/addon-ui|standalone)\/(?:tasks|telegram|legacy)\//,async route=>{
    const url=new URL(route.request().url()), parts=url.pathname.split('/'), i=parts.indexOf('tasks')>=0?parts.indexOf('tasks'):parts.indexOf('telegram')>=0?parts.indexOf('telegram'):parts.indexOf('legacy')
    const panel=parts[i], path=parts.slice(i+1).join('/')
    if(path.startsWith('api/')){
      requests.push(panel+'/'+path)
      let value
      if(panel==='tasks') value=path==='api/tasks'?{tasks:[],claim_block_reason:null}:path==='api/usage'?usage(url):undefined
      else value=telegramData[path.slice(4)]
      return route.fulfill(value?{json:value}:{status:404,json:{error:'Unexpected fixture: '+path}})
    }
    if(panel==='legacy')return route.fulfill({contentType:'text/html',body:'<!doctype html><h1>Legacy fixture</h1>'})
    if(panel==='telegram') {
      if(options.delayTelegram)await sleep(600)
      return route.fulfill({contentType:'text/html',body:readFileSync(telegram,'utf8')})
    }
    const asset=path||'index.html'
    const scripts=['api.js','app.js','components.js','jobs.js','llm-config.js','tasks.js','usage-helpers.js','usage.js']
    assert.ok(['index.html','style.css',...scripts].includes(asset),asset)
    const contentType=scripts.includes(asset)?'text/javascript':asset==='style.css'?'text/css':'text/html'
    return route.fulfill({contentType,body:readFileSync(resolve(tasks,asset),'utf8')})
  })
}
async function choose(page,mode) {
  await page.getByRole('button',{name:/^Appearance:/}).click()
  await page.getByRole('menuitemradio',{name:mode[0].toUpperCase()+mode.slice(1),exact:true}).click()
}
async function checkTheme(root,mode,isPanel=false) {
  await root.waitForFunction(mode=>getComputedStyle(document.documentElement).colorScheme===mode,mode)
  const result=await root.evaluate(names=>{
    const css=getComputedStyle(document.documentElement),body=getComputedStyle(document.body)
    return {tokens:names.map(n=>css.getPropertyValue('--sb-'+n).trim()),background:body.backgroundColor,text:body.color,attribute:document.documentElement.getAttribute('data-sb-theme'),overflow:document.documentElement.scrollWidth>innerWidth+1}
  },names)
  assert.deepEqual(result.tokens,palette[mode])
  assert.equal(result.background,rgb(palette[mode][0]))
  assert.equal(result.text,rgb(palette[mode][3]))
  assert.equal(result.overflow,false,'horizontal page overflow')
  if(isPanel)assert.equal(result.attribute,mode)
}
async function frameFor(page,name) {
  const handle=await page.locator('iframe[title="'+name+'"]').elementHandle()
  assert.ok(handle)
  const frame=await handle.contentFrame()
  assert.ok(frame)
  await frame.waitForURL(/\/addon-ui\/[^/]+\/$/)
  await frame.locator('h1').waitFor()
  return frame
}
async function sameFrame(page,frame,mode,requests) {
  await frame.evaluate(()=>{window.__appearanceIdentity=123})
  await page.locator('iframe').evaluate(el=>{el.__appearanceIdentity=123})
  const count=requests.length
  await choose(page,mode)
  await checkTheme(page,mode)
  await checkTheme(frame,mode,true)
  assert.equal(await frame.evaluate(()=>window.__appearanceIdentity),123,'document reloaded')
  assert.equal(await page.locator('iframe').evaluate(el=>el.__appearanceIdentity),123,'iframe remounted')
  assert.equal(requests.length,count,'theme triggered add-on fetch')
}
async function capture(page,engine,width,name,mode) {
  await page.screenshot({path:resolve(output,[engine,width,name,mode].join('-')+'.png'),animations:'disabled',fullPage:name==='security'})
}
try {
  await ready()
  for(const mode of ['light','dark']){
    const t=Object.fromEntries(names.map((n,i)=>[n,palette[mode][i]]))
    for(const bg of ['page','surface','raised','hover']) {
      for(const fg of ['text','muted','accent',...(bg==='hover'?[]:['success','warning','error'])])assert.ok(contrast(t[fg],t[bg])>=4.5,mode+' '+fg+'/'+bg)
      assert.ok(contrast(t['control-border'],t[bg])>=3)
    }
    assert.ok(contrast(t['on-accent'],t.accent)>=4.5)
    console.log(mode,'muted/hover',contrast(t.muted,t.hover).toFixed(2),'control/hover',contrast(t['control-border'],t.hover).toFixed(2))
  }
  for(const [engine,browserType] of [['chromium',chromium],['webkit',webkit]]){
    const browser=await browserType.launch()
    try {
      for(const width of [1280,390]){
        const page=await browser.newPage({viewport:{width,height:844},colorScheme:'dark'})
        const requests=[],errors=[]
        page.on('pageerror',e=>errors.push(e.message))
        await fixtures(page,requests,{delayTelegram:true})
        await page.goto(base+'/admin/addons/tasks')
        const frame=await frameFor(page,'Tasks')
        await checkTheme(page,'light');await checkTheme(frame,'light',true)
        await frame.getByRole('button',{name:'Usage',exact:true}).click()
        await frame.getByRole('heading',{name:'Daily economics'}).waitFor()
        await frame.getByRole('button',{name:'Provider quotas',exact:true}).click()
        await frame.getByRole('heading',{name:'Current account quota'}).waitFor()
        await frame.locator('label').filter({hasText:'Period'}).locator('select').selectOption('1h')
        await frame.getByRole('heading',{name:'Current account quota'}).waitFor()
        await frame.getByRole('button',{name:'Tokens',exact:true}).click()
        await frame.locator('.usage-chart').waitFor()
        await frame.locator('label').filter({hasText:'Chart'}).locator('select').selectOption('output')
        await frame.getByRole('img',{name:'Output tokens',exact:true}).waitFor()
        await capture(page,engine,width,'tasks','light')
        await sameFrame(page,frame,'dark',requests)
        assert.equal(await frame.locator('label').filter({hasText:'Period'}).locator('select').inputValue(),'1h')
        assert.equal(await frame.locator('label').filter({hasText:'Chart'}).locator('select').inputValue(),'output')
        assert.equal(await frame.locator('.usage-tabs [aria-current]').textContent(),'Tokens')
        await capture(page,engine,width,'tasks','dark')
        await page.getByRole('tab',{name:'Telegram',exact:true}).click()
        await choose(page,'light') // May occur while delayed document is still loading.
        const tg=await frameFor(page,'Telegram')
        await tg.locator('#aliases .item').waitFor()
        await checkTheme(tg,'light',true)
        await tg.locator('#alias-name').fill('unsaved')
        await tg.getByRole('button',{name:'Test',exact:true}).click()
        await tg.locator('#send-text').fill('fixture draft')
        await capture(page,engine,width,'telegram','light')
        await sameFrame(page,tg,'dark',requests)
        assert.equal(await tg.locator('#alias-name').inputValue(),'unsaved')
        assert.equal(await tg.locator('#send-text').inputValue(),'fixture draft')
        assert.equal(await tg.locator('#send-dialog').evaluate(d=>d.open),true)
        await capture(page,engine,width,'telegram','dark')
        await tg.locator('#send-cancel').click()
        assert.ok(await page.evaluate(()=>document.documentElement.scrollHeight<=innerHeight+1),'outer vertical overflow')
        await page.getByRole('tab',{name:'Tasks',exact:true}).click()
        await checkTheme(await frameFor(page,'Tasks'),'dark',true)
        await page.reload()
        await checkTheme(await frameFor(page,'Tasks'),'dark',true)
        await choose(page,'system');await checkTheme(page,'dark')
        await page.emulateMedia({colorScheme:'light'});await checkTheme(page,'light')
        await checkTheme(await frameFor(page,'Tasks'),'light',true)
        await choose(page,'dark');await page.emulateMedia({colorScheme:'light'});await checkTheme(page,'dark')
        for(const [route,title] of [['gateway','Gateway'],['activity','Activity'],['host','MCP Host'],['security','Security']]){
          await page.getByRole('tab',{name:title,exact:true}).first().click()
          await page.getByRole('heading',{name:title,exact:true}).first().waitFor()
          if(route==='activity')await page.getByRole('button',{name:'Appearance fixture MCP',exact:true}).waitFor()
          if(route==='security'){
            await page.getByRole('heading',{name:'Google OAuth',exact:true}).waitFor()
            await page.getByRole('heading',{name:'MCP access policy',exact:true}).waitFor()
            const pin=page.getByRole('button',{name:'Change PIN',exact:true})
            assert.equal(await pin.isDisabled(),true)
            await page.getByRole('button',{name:'Remove PIN protection',exact:true}).click()
            assert.equal(await page.getByRole('button',{name:'Remove PIN',exact:true}).isDisabled(),true)
            await page.getByRole('checkbox',{name:'I confirm that Manager will be accessible without a PIN.'}).waitFor()
            await page.getByRole('button',{name:'Cancel removal',exact:true}).click()
            await page.getByLabel('Confirm new PIN').waitFor()
            const restrict=page.getByRole('checkbox',{name:'Restrict access by IP address'})
            await restrict.check()
            await page.getByLabel('Allowed client IP addresses / CIDR').waitFor()
            assert.equal(await page.getByRole('button',{name:'Save access policy',exact:true}).isDisabled(),true)
            await restrict.uncheck()
            assert.equal(await page.getByLabel('Google client secret').getAttribute('type'),'password')
            const cards=page.locator('.MuiCard-root')
            assert.equal(await cards.count(),3)
            const a=await cards.nth(0).boundingBox(),b=await cards.nth(1).boundingBox()
            assert.ok(a&&b)
            if(width===390)assert.ok(b.y>=a.y+a.height,'Security forms must stack on mobile')
            else assert.ok(Math.abs(a.y-b.y)<=2&&b.x>a.x,'Security forms must use desktop columns')
            if(width===1280){
              await page.setViewportSize({width:1920,height:844})
              const bounds=await cards.evaluateAll(els=>els.map(el=>{const r=el.getBoundingClientRect();return {x:r.x,y:r.y,right:r.right}}))
              assert.ok(bounds[2].right-bounds[0].x<=1441&&Math.abs(bounds[0].x-(1920-bounds[2].right))<=2,'Security must share centered Manager width')
              assert.ok(bounds.every(r=>Math.abs(r.y-bounds[0].y)<=2),'Wide desktop must fit all three security panels')
              await capture(page,engine,1920,route,'dark')
              await page.setViewportSize({width,height:844})
            }
          }
          await checkTheme(page,'dark');await capture(page,engine,width,route,'dark')
          await choose(page,'light');await checkTheme(page,'light');await capture(page,engine,width,route,'light')
          await choose(page,'dark')
        }
        await page.getByRole('tab',{name:'Legacy',exact:true}).click()
        await (await frameFor(page,'Legacy')).getByRole('heading',{name:'Legacy fixture'}).waitFor()
        await page.goto(base+'/admin/addons/missing')
        await page.getByText('Add-on UI not installed.').waitFor()
        await page.evaluate(key=>localStorage.setItem(key,'invalid'),key);await page.reload();await checkTheme(page,'light')
        assert.deepEqual(errors,[])
        await page.close()
      }
      for(const panel of ['tasks','telegram']){
        const page=await browser.newPage({colorScheme:'dark'})
        await fixtures(page,[])
        await page.goto(base+'/standalone/'+panel+'/')
        await page.locator('h1').waitFor()
        await checkTheme(page,'dark')
        await page.evaluate(()=>document.documentElement.setAttribute('data-sb-theme','invalid'))
        await checkTheme(page,'dark')
        await page.emulateMedia({colorScheme:'light'});await checkTheme(page,'light')
        await page.evaluate(()=>document.documentElement.setAttribute('data-sb-theme','dark'))
        await checkTheme(page,'dark')
        await page.close()
      }
      const login=await browser.newPage({viewport:{width:390,height:844},colorScheme:'dark'})
      await login.addInitScript(()=>{Object.defineProperty(window,'localStorage',{get(){throw Error('Unavailable storage')}})})
      await fixtures(login,[],{login:true})
      await login.goto(base+'/admin/')
      await login.getByRole('button',{name:'Sign in',exact:true}).waitFor()
      await login.locator('input[type="password"]').fill('123456')
      await checkTheme(login,'light');await choose(login,'dark');await checkTheme(login,'dark')
      assert.equal(await login.locator('input[type="password"]').inputValue(),'123456')
      await login.close()
      for (const locale of ['en','uk','es-ES']) {
        for (const noPin of [false,true]) {
          const page=await browser.newPage({viewport:{width:390,height:844},colorScheme:'light'})
          await page.addInitScript(locale=>localStorage.setItem('switchboard.admin.locale',locale),locale)
          await fixtures(page,[],{noPin})
          await page.goto(base+'/admin/addons/tasks')
          await checkTheme(await frameFor(page,'Tasks'),'light',true)
          const appearance=page.getByRole('button',{name:/^(Appearance|Оформлення|Apariencia):/})
          await appearance.focus()
          await appearance.press('Enter')
          const menu=page.getByRole('menuitemradio')
          assert.equal(await menu.count(),3)
          await page.getByRole('menuitemradio',{name:/^(Dark|Темна|Oscuro)$/,exact:true}).click()
          await checkTheme(page,'dark')
          assert.ok(await page.evaluate(()=>document.querySelector('header').scrollWidth<=innerWidth+1),'header overflow: '+locale)
          await page.close()
        }
      }
      console.log('PASS',engine,'appearance fixture checks')
    } finally {await browser.close()}
  }
} finally {server.kill()}
