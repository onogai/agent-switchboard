// Focused fixture browser smoke. Run after the existing Manager build and Playwright install.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { mkdirSync } from 'node:fs'
import { setTimeout as sleep } from 'node:timers/promises'
import { chromium } from 'playwright'
const base='http://127.0.0.1:4173'
const server=spawn(process.execPath,['node_modules/vite/bin/vite.js','preview','--host','127.0.0.1','--port','4173','--strictPort'],{stdio:'inherit'})
const tag='a'.repeat(32), tool='fixture/search_with_a_long_tool_name_for_horizontal_table_scroll', at='2026-12-11T09:00:00+00:00'
const metrics={observed_calls:4,success_calls:2,error_calls:1,cancelled_calls:1,unknown_outcome_calls:0,error_rate:.25,avg_duration_ms:125,known_response_calls:3,avg_response_bytes:100,total_response_bytes:300}
const empty={observed_calls:0,success_calls:0,error_calls:0,cancelled_calls:0,unknown_outcome_calls:0,error_rate:null,avg_duration_ms:null,known_response_calls:0,avg_response_bytes:null,total_response_bytes:null}
const call={id:1,started_at:at,source_id:'fixture',tool_id:tool,profile:'unattended',duration_ms:125,status:'error',error_kind:'timeout',request_bytes:12,response_bytes:0,correlation_id:tag}
const source={id:'fixture',label:'Fixture MCP',revision:1,kind:'external',url:'http://fixture/mcp',enabled:true,status:'online',checked_at:at,error:null,retry_after:null,auth_type:'none',auth_configured:false,discovery_mode:'direct'}
const profile={id:'unattended',label:'Unattended',enabled:true,public_oauth_enabled:false,private_token_enabled:true}
const gatewayTool={id:tool,source_id:'fixture',upstream_name:tool.split('/')[1],parent_id:null,public_name:'fixture_search',title:null,description:'Fixture only',description_override:null,effects:'read_only',status:'approved',approval_status:'approved',present:true,aliases:[],grants:['unattended'],executable_profiles:['unattended'],input_schema:{type:'object',properties:{}},output_schema:null,annotations:{readOnlyHint:true},meta:null,observed:{},fixed_args:{},source_enabled:true,source_status:'online'}
const browser=await chromium.launch({headless:true})
try {
  let ready=false
  for(let i=0;i<80;i++){try{if((await fetch(base+'/admin/')).ok){ready=true;break}}catch{}await sleep(250)}
  assert.ok(ready,'Manager preview unavailable')
  mkdirSync('activity-screenshots',{recursive:true})
  for(const mode of ['light','dark']){
    const page=await browser.newPage({viewport:{width:1280,height:900}})
    const seen=[],errors=[]
    let fixtureMode='normal'
    page.on('pageerror',err=>errors.push(err.message))
    await page.addInitScript(theme=>{localStorage.setItem('switchboard.admin.theme',theme);localStorage.setItem('switchboard.admin.locale','en')},mode)
    await page.route('**/admin/api/**',async route=>{
      const url=new URL(route.request().url()),path=url.pathname.replace('/admin/api',''),q=Object.fromEntries(url.searchParams)
      const respond=(json,status=200)=>route.fulfill({json,status})
      if(path==='/session')return respond({authenticated:true,pin_required:true,csrf_token:'fixture'})
      if(path==='/addon-ui')return respond({panels:[]})
      if(path==='/gateway/sources')return respond({sources:[source]})
      if(path==='/gateway/profiles')return respond({profiles:[profile]})
      if(path==='/gateway/tools')return respond({tools:[gatewayTool]})
      if(path==='/gateway/activity/sources')return respond({sources:[{source_id:'fixture',calls_today:4,errors_today:2,request_bytes_today:48,response_bytes_today:300,last_call_at:at,last_status:'error',last_error_kind:'timeout'}]})
      if(path==='/gateway/audit')return respond({events:[]})
      if(!path.startsWith('/gateway/activity/'))return respond({error:'Unexpected fixture request '+path},404)
      seen.push({path,q})
      if(fixtureMode==='error')return respond({error:'Activity observations are unavailable'},503)
      if(fixtureMode==='loading')await sleep(500)
      const isEmpty=fixtureMode==='empty',m=isEmpty?empty:metrics,offset=Number(q.offset||0)
      const common={total:isEmpty?0:offset?51:51,offset,limit:50,next_offset:!isEmpty&&!offset?50:null,offset_capped:false,bounds:{start:'2026-12-10T10:00:00+00:00',end:'2026-12-11T10:00:00+00:00'},filters:{source_id:['fixture'],tool_id:[tool],profile:['unattended']},truncated_filters:[],source_labels:{fixture:'Fixture MCP',unused:'Unused MCP'},profile_labels:{unattended:'Unattended'},tool_labels:{[tool]:'Fixture search'}}
      if(path.endsWith('/analytics'))return respond({...common,summary:m,error_breakdown:isEmpty?{}:{timeout:1},series:[{bucket:1,start:at,end:'2026-12-11T10:00:00+00:00',partial:true,...m}],rows:isEmpty?[]:[{...m,group_id:q.grouping==='tool'?tool:'fixture',source_id:'fixture',p95_duration_ms:300},{...empty,group_id:'unused',source_id:'unused',p95_duration_ms:null}]})
      if(path.endsWith('/executions'))return respond({...common,coverage:{observed_calls:4,tagged_observed_calls:2},rows:isEmpty?[]:[{...m,correlation_id:tag,first_started_at:at,last_started_at:at,distinct_mcps:1}]})
      if(path.endsWith('/calls'))return respond({...common,total:isEmpty?0:1,next_offset:null,summary:isEmpty?empty:{...metrics,observed_calls:1,success_calls:0,error_calls:1,cancelled_calls:0,error_rate:1,known_response_calls:1,avg_response_bytes:0,total_response_bytes:0},error_breakdown:isEmpty?{}:{timeout:1},rows:isEmpty?[]:[call],correlation_sources:[source.id]})
      return respond({error:'Unexpected Activity fixture route'},404)
    })
    const tab=name=>page.getByRole('tab',{name,exact:true})
    const button=(name,root=page)=>root.getByRole('button',{name,exact:true})
    const waitRequest=(suffix,check)=>page.waitForRequest(req=>{const url=new URL(req.url());return url.pathname.endsWith(suffix)&&check(Object.fromEntries(url.searchParams))})
    await page.goto(base+'/admin/activity')
    await button('Fixture MCP').waitFor()
    assert.equal(await tab('Analytics').getAttribute('aria-selected'),'true')
    const sortRequest=waitRequest('/activity/analytics',q=>q.sort==='error_rate'&&q.direction==='desc')
    await button('Error rate').focus();await page.keyboard.press('Enter');await sortRequest
    await button('Fixture MCP').waitFor()
    const nextRequest=waitRequest('/activity/analytics',q=>q.offset==='50');await button('Next').click();await nextRequest
    await button('Fixture MCP').waitFor()
    const callsRequest=waitRequest('/activity/calls',q=>q.source_id==='fixture'&&q.status==='error')
    await button('25%').click();await callsRequest
    await button(tool).click();const dialog=page.getByRole('dialog').last()
    await dialog.getByText(tag,{exact:true}).waitFor()
    const groupRequest=waitRequest('/activity/calls',q=>q.correlation_id===tag&&q.direction==='asc'&&!q.status)
    await button('Open correlated execution',dialog).click();await groupRequest
    await page.getByText('Ordered by call start, not execution sequence',{exact:false}).waitFor()
    await button('Open in Calls').click();await button(tool).waitFor()
    await button('Back').click();await button('Open in Calls').waitFor()
    await button('Back').click();await button(tool).waitFor()
    await button('Back').click();await button('Fixture MCP').waitFor()
    assert.equal(await tab('Analytics').getAttribute('aria-selected'),'true')
    // Check restored sort/page by the visible accessible state and page count.
    assert.equal(await page.getByRole('columnheader',{name:'Error rate'}).getAttribute('aria-sort'),'descending')
    assert.equal(await button('Previous').isEnabled(),true)
    for(const width of [1280,390]){
      await page.setViewportSize({width,height:900})
      for(const name of ['Analytics','Executions','Calls']){
        await tab(name).click()
        await page.locator('table').first().waitFor()
        assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),`${name} ${mode} overflows at ${width}`)
        const period=page.getByRole('combobox',{name:'Period'});const box=await period.boundingBox();assert.ok(box&&box.x>=0&&box.x+box.width<=width+1)
        await page.screenshot({path:`activity-screenshots/fixture-${name.toLowerCase()}-${mode}-${width}.png`,fullPage:true})
      }
    }
    await tab('Analytics').click();await button('Fixture MCP').waitFor()
    fixtureMode='empty';await button('Refresh').click();await page.getByText('No matching recorded calls in period.',{exact:true}).waitFor()
    fixtureMode='error';await button('Refresh').click();await page.getByText('Activity observations are unavailable',{exact:true}).waitFor({timeout:15000})
    fixtureMode='normal';await button('Retry').click();await button('Fixture MCP').waitFor()
    fixtureMode='loading';await page.getByRole('combobox',{name:'Period'}).click();await page.getByRole('option',{name:'Last hour'}).click();await page.getByRole('progressbar',{name:'Loading activity'}).waitFor();await button('Fixture MCP').waitFor();fixtureMode='normal'
    await page.setViewportSize({width:1280,height:900});await page.goto(base+'/admin/gateway')
    await button('Activity: fixture').click();const scoped=page.getByRole('dialog').last()
    await scoped.getByRole('combobox',{name:'MCP'}).waitFor();assert.equal(await scoped.getByRole('combobox',{name:'MCP'}).getAttribute('aria-disabled'),'true')
    await button('Close',scoped).click()
    await button('Expand fixture').click()
    await button('Activity: fixture_search').click()
    const toolScoped=page.getByRole('dialog').last()
    await toolScoped.getByRole('combobox',{name:'Tool'}).waitFor()
    assert.equal(await toolScoped.getByRole('combobox',{name:'Tool'}).getAttribute('aria-disabled'),'true')
    await button('Close',toolScoped).click()
    assert.ok(seen.some(r=>r.path.endsWith('/calls')&&r.q.tool_id===tool))
    assert.ok(seen.some(r=>r.path.endsWith('/calls')&&r.q.source_id==='fixture'))
    assert.deepEqual(errors,[])
    await page.close()
  }
  console.log('Activity fixture browser smoke passed')
} finally { await browser.close();server.kill() }
